"""Local, read-only Kryptex synchronization.

0.2.0: profitability from the public Kryptex Pool API (no login, no browser).
The browser is used only for the payout history export, and only when the
user's own sign-in is still valid. Never sends credentials itself, reads
password fields, or initiates a withdrawal.
"""
import asyncio
import json
import os
import subprocess
from pathlib import Path
import time
from datetime import datetime, timezone

from aiohttp import web, ClientSession, ClientTimeout
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By

from model import parse_profit, parse_payouts, summarize_payouts, fresh, build_states, pool_profit

ROOT = Path('/data')
BASE = 'https://www.kryptex.com'
HA = 'http://supervisor/core/api'
TOKEN = os.environ.get('SUPERVISOR_TOKEN', '')
POOL = 'https://pool.kryptex.com'
NBP = 'https://api.nbp.pl/api/exchangerates/rates/a/usd/?format=json'


def utcnow():
    return datetime.now(timezone.utc)


def atomic_json(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    temp.chmod(0o600)
    temp.replace(path)


class MissingPoolAddress(Exception):
    """The user has not set pool_address in the app options yet."""


class LoginRequired(Exception):
    """reason: poza_strona | strona_logowania | pole_hasla | cloudflare"""
    def __init__(self, reason, path='', cookies=None):
        super().__init__(reason)
        self.reason = reason
        self.path = path
        self.cookies = cookies or []


class AccountBrowser:
    def __init__(self):
        self.driver = None
        self.manual = None

    @staticmethod
    def browser_env():
        return {k:v for k,v in os.environ.items() if k != 'SUPERVISOR_TOKEN'}

    def close_driver(self):
        if self.driver:
            self.driver.quit()
            self.driver = None

    def stop_manual(self):
        if self.manual:
            if self.manual.poll() is None:
                self.manual.terminate()
                # Do not open the profile concurrently or force-kill a browser
                # that has not finished persisting the user's signed-in session.
                self.manual.wait(timeout=15)
            self.manual = None

    def close(self):
        self.stop_manual()
        self.close_driver()

    def start(self):
        if self.manual and self.manual.poll() is None:
            raise RuntimeError('Manual login is still open')
        if self.driver:
            return
        opts = webdriver.ChromeOptions()
        opts.binary_location = '/usr/bin/chromium'
        for arg in ['--user-data-dir=/data/browser', '--no-sandbox', '--disable-dev-shm-usage',
                    '--window-size=1280,760', '--no-first-run', '--lang=pl-PL',
                    '--disable-notifications', '--renderer-process-limit=2']:
            opts.add_argument(arg)
        opts.add_experimental_option('prefs', {'download.default_directory': '/data/downloads',
                    'download.prompt_for_download': False, 'credentials_enable_service': False,
                    'profile.password_manager_enabled': False, 'intl.accept_languages': 'pl,pl-PL',
                    'session.restore_on_startup': 1})
        # Browser and its renderer processes must not inherit HA's API token.
        env = self.browser_env()
        self.driver = webdriver.Chrome(service=Service('/usr/bin/chromedriver', env=env), options=opts)
        self.driver.set_page_load_timeout(45)
        self.driver.set_script_timeout(15)

    @staticmethod
    def keep_session_cookies():
        # "Continue where you left off": Chromium then keeps session cookies on
        # disk, so the read-only browser sees the user's manual sign-in.
        prefs = ROOT/'browser'/'Default'/'Preferences'
        data = {}
        try:
            data = json.loads(prefs.read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            pass
        data.setdefault('session', {})['restore_on_startup'] = 1
        prefs.parent.mkdir(parents=True, exist_ok=True)
        prefs.write_text(json.dumps(data), encoding='utf-8')

    def login(self):
        self.close_driver()
        self.stop_manual()
        self.keep_session_cookies()
        # A normal interactive browser. No WebDriver, debugging port, injection,
        # CAPTCHA solver, or automation-signal overrides during manual sign-in.
        self.manual = subprocess.Popen([
            '/usr/bin/chromium', '--user-data-dir=/data/browser', '--no-sandbox',
            '--disable-dev-shm-usage', '--window-size=1280,760', '--no-first-run',
            '--lang=pl-PL', '--disable-notifications', '--renderer-process-limit=2',
            BASE + '/site/hardware'], env=self.browser_env(),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        if self.manual.poll() is not None:
            raise RuntimeError('Manual browser did not start')

    def current_path(self):
        # Host + path only: query strings and fragments may carry tokens.
        url = self.driver.current_url.split('#')[0].split('?')[0]
        return url.split('://', 1)[-1][:120]

    def cookie_summary(self):
        # Names and lifetime only; cookie values are never read out.
        return sorted({(c.get('name', '')[:40], 'trwale' if 'expiry' in c else 'sesyjne')
                       for c in self.driver.get_cookies()})

    def diagnose(self, reason):
        # Screenshot stays in /data (ingress-only /diag.png); only host+path reaches the log.
        path = ''
        cookies = []
        try:
            cookies = [n+':'+k for n, k in self.cookie_summary()]
        except Exception:
            pass
        try:
            path = self.current_path()
            (ROOT/'diag').mkdir(exist_ok=True)
            self.driver.save_screenshot(str(ROOT/'diag'/'login-required.png'))
        except Exception:
            pass
        return LoginRequired(reason, path, cookies)

    def navigate(self, path):
        self.start()
        self.driver.get(BASE + path)
        if not self.driver.current_url.startswith(BASE+'/'):
            raise self.diagnose('poza_strona')
        if '/login' in self.driver.current_url:
            raise self.diagnose('strona_logowania')
        for _ in range(20):
            text = self.driver.find_element(By.TAG_NAME, 'body').text
            if self.driver.find_elements(By.CSS_SELECTOR, 'input[type=password]'):
                raise self.diagnose('pole_hasla')
            if 'Just a moment' in self.driver.title or 'Verify you are human' in text:
                raise self.diagnose('cloudflare')
            if path == '/site/hardware':
                try:
                    parse_profit(text)
                    return text
                except ValueError:
                    pass
            elif self.driver.find_elements(By.CSS_SELECTOR, 'a[href="/billing/payouts/csv"]'):
                return text
            time.sleep(1)
        raise ValueError('Expected account content not found')

    def profit(self):
        return parse_profit(self.navigate('/site/hardware'))

    def payouts(self):
        self.navigate('/billing/payouts')
        folder = ROOT / 'downloads'
        for f in folder.iterdir():
            if f.is_file() and f.suffix in ('.csv', '.crdownload'):
                f.unlink()
        self.driver.find_element(By.CSS_SELECTOR, 'a[href="/billing/payouts/csv"]').click()
        for _ in range(60):
            files = list(folder.glob('*.csv'))
            if files and not list(folder.glob('*.crdownload')):
                p = max(files, key=lambda f: f.stat().st_mtime)
                rows = parse_payouts(p.read_text(encoding='utf-8-sig'))
                p.unlink()
                return summarize_payouts(rows)
            time.sleep(1)
        raise TimeoutError('CSV did not arrive within 60 seconds')

    def park(self):
        if self.driver:
            self.driver.get('about:blank')


class Sync:
    def __init__(self):
        self.options = json.loads((ROOT/'options.json').read_text())
        self.cache = {}
        try:
            self.cache = json.loads((ROOT/'cache.json').read_text())
        except (FileNotFoundError, ValueError):
            pass
        self.status = 'uruchamianie'
        self.payouts_status = 'nie_sprawdzano'
        self.public = None
        self.force_payouts = False
        self.browser = AccountBrowser()
        self.lock = asyncio.Lock()
        self.interactive = False
        self.next_run = time.monotonic() + 3
        self.session = None
        self.tasks = []
        self.csrf = os.urandom(24).hex()
        self.login_reason = None
        self.login_reason_at = None
        self.login_path = None
        self.login_cookies = []

    async def pool_read(self):
        # Separate session: the HA token must never be sent to outside hosts.
        coin = 'prl'
        address = str(self.options.get('pool_address', '')).strip()
        if not address:
            raise MissingPoolAddress()
        if not address.isalnum() or len(address) > 120:
            raise ValueError('Invalid pool address')
        async def get(url):
            async with self.public.get(url) as r:
                if r.status != 200:
                    raise RuntimeError('HTTP %d' % r.status)
                return await r.json(content_type=None)
        workers = await get(POOL+'/'+coin+'/api/v3/miner/workers/'+address)
        info = await get(POOL+'/'+coin+'/api/v1/pool/info')
        price = await get(POOL+'/api/v1/coin/'+coin+'/price/chart?time_range=day')
        try:
            nbp = await get(NBP)
            self.cache['nbp'] = nbp
        except Exception:
            # NBP publishes on working days only; keep the last known rate.
            nbp = self.cache.get('nbp')
            if not nbp:
                raise
        return pool_profit(workers, info, price, nbp)

    async def refresh(self):
        if self.lock.locked():
            return
        async with self.lock:
            self.status = 'odczyt'
            try:
                p = await self.pool_read()
                self.cache.update(profit=p, profit_at=utcnow().isoformat())
                atomic_json(ROOT/'cache.json', self.cache)
                self.status = 'aktualne'
            except MissingPoolAddress:
                self.status = 'brak_adresu_puli'
            except Exception as exc:
                self.status = 'blad_puli_'+type(exc).__name__
                print('Pool read failed: '+type(exc).__name__, flush=True)
            interval = int(self.options.get('payouts_hours', 6))*3600
            if self.interactive:
                self.payouts_status = 'logowanie_w_przegladarce'
            elif not self.force_payouts and fresh(self.cache.get('payouts_at'), utcnow(), interval):
                self.payouts_status = 'aktualne'
            else:
                self.force_payouts = False
                try:
                    pay = await asyncio.to_thread(self.browser.payouts)
                    # A sudden empty/truncated export must not erase known history.
                    if pay['completed_count'] < self.cache.get('payouts', {}).get('completed_count', 0):
                        raise ValueError('Payout history unexpectedly shrank')
                    self.cache.update(payouts=pay, payouts_at=utcnow().isoformat())
                    atomic_json(ROOT/'cache.json', self.cache)
                    self.payouts_status = 'aktualne'
                    await asyncio.to_thread(self.browser.park)
                except LoginRequired as exc:
                    self.payouts_status = 'wymaga_logowania'
                    self.login_reason = exc.reason
                    self.login_path = exc.path
                    self.login_reason_at = utcnow().isoformat()
                    self.login_cookies = exc.cookies
                    print('Payouts: login required: '+exc.reason+' at '+exc.path, flush=True)
                    await asyncio.to_thread(self.browser.close_driver)
                except Exception as exc:
                    # No raw exception text: driver errors may contain account URLs.
                    self.payouts_status = 'blad_odczytu_'+type(exc).__name__
                    print('Payouts read failed: '+type(exc).__name__, flush=True)
                    await asyncio.to_thread(self.browser.close_driver)
            self.next_run = time.monotonic() + int(self.options.get('profitability_minutes',30))*60
        await self.publish()

    async def publish(self):
        if not TOKEN or not self.session:
            return
        try:
            cost = ''
            cost_entity = str(self.options.get('cost_entity') or '')
            if cost_entity.startswith('input_text.'):
                async with self.session.get(HA+'/states/'+cost_entity) as r:
                    cost = (await r.json()).get('state','') if r.status == 200 else ''
            values = build_states(self.cache, cost, float(self.options.get('monthly_fixed_cost_pln',0)),
                                  utcnow(), self.status, self.payouts_status)
            for entity, payload in values.items():
                # Explicit allowlist: only this app's sensor states. No HA service calls.
                assert entity.startswith('sensor.kryptex_')
                async with self.session.post(HA+'/states/'+entity, json=payload) as r:
                    if r.status not in (200,201):
                        raise RuntimeError('HA state write failed')
        except Exception as exc:
            print('HA publish failed: '+type(exc).__name__, flush=True)

    async def ticker(self):
        while True:
            if time.monotonic() >= self.next_run:
                await self.refresh()
            else:
                await self.publish()
            await asyncio.sleep(60)

    async def begin(self, app):
        self.session = ClientSession(headers={'Authorization':'Bearer '+TOKEN},
                                     timeout=ClientTimeout(total=15))
        self.public = ClientSession(timeout=ClientTimeout(total=20),
                                    headers={'User-Agent': 'ha-kryptex-sync/0.3'})
        self.tasks.append(asyncio.create_task(self.ticker()))

    async def end(self, app):
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.session.close()
        await self.public.close()
        await asyncio.to_thread(self.browser.close)

    async def index(self, request):
        html = Path('/opt/kryptex/index.html').read_text(encoding='utf-8').replace('__CSRF__', self.csrf)
        return web.Response(text=html, content_type='text/html')

    async def get_status(self, request):
        return web.json_response({'status':self.status, 'payouts_status':self.payouts_status,
                                  'interactive':self.interactive,
                                  'profit_at':self.cache.get('profit_at'),
                                  'payouts_at':self.cache.get('payouts_at'),
                                  'profit':self.cache.get('profit', {}),
                                  'payouts':self.cache.get('payouts', {}),
                                  'login_reason':self.login_reason,
                                  'login_reason_at':self.login_reason_at,
                                  'login_path':self.login_path,
                                  'login_cookies':self.login_cookies})

    async def diag_image(self, request):
        f = ROOT/'diag'/'login-required.png'
        if not f.is_file():
            raise web.HTTPNotFound()
        return web.Response(body=f.read_bytes(), content_type='image/png')

    async def command(self, request):
        if request.headers.get('X-Kryptex-CSRF') != self.csrf:
            raise web.HTTPForbidden()
        if self.lock.locked():
            return web.json_response({'ok':False, 'message':'Odczyt trwa — zaczekaj chwilę.'}, status=409)
        action = request.match_info['action']
        if action == 'login':
            self.interactive = True
            async with self.lock:
                try:
                    await asyncio.to_thread(self.browser.login)
                    self.status = 'logowanie_w_przegladarce'
                except Exception as exc:
                    self.status = 'blad_przegladarki_'+type(exc).__name__
        elif action in ('done','refresh'):
            async with self.lock:
                try:
                    await asyncio.to_thread(self.browser.stop_manual)
                except Exception:
                    return web.json_response({'ok':False, 'message':'Przeglądarka jeszcze się zamyka. Poczekaj chwilę i spróbuj ponownie.'}, status=409)
            self.interactive = False
            self.force_payouts = True
            self.next_run = 0
            task = asyncio.create_task(self.refresh())
            self.tasks.append(task)
            self.tasks = [t for t in self.tasks if not t.done()]
        else:
            raise web.HTTPNotFound()
        return web.json_response({'ok':True})


if __name__ == '__main__':
    sync = Sync()
    app = web.Application(client_max_size=4096)
    app.add_routes([web.get('/',sync.index),web.get('/status',sync.get_status),web.get('/diag.png',sync.diag_image),
                    web.post('/action/{action}',sync.command)])
    app.on_startup.append(sync.begin)
    app.on_cleanup.append(sync.end)
    web.run_app(app, host='127.0.0.1', port=8098, access_log=None)
