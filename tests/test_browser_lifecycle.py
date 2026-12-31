"""Boundaries between manual sign-in and automated read-only access."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

APP = Path(__file__).resolve().parents[1] / 'kryptex_sync'
sys.path.insert(0, str(APP))
spec = importlib.util.spec_from_file_location('kryptex_server_test', APP / 'server.py')
server = importlib.util.module_from_spec(spec)
# Test process lifecycle without installing browser/web-server libraries on Windows.
with patch.dict(sys.modules, {name: MagicMock() for name in (
    'aiohttp', 'selenium', 'selenium.webdriver', 'selenium.webdriver.chrome',
    'selenium.webdriver.chrome.service', 'selenium.webdriver.common',
    'selenium.webdriver.common.by')}):
    spec.loader.exec_module(server)


class ManualLoginBoundary(unittest.TestCase):
    def test_login_releases_driver_and_does_not_leak_ha_token(self):
        browser = server.AccountBrowser()
        old_driver = MagicMock()
        browser.driver = old_driver
        process = MagicMock()
        process.poll.return_value = None
        with patch.object(server.subprocess, 'Popen', return_value=process) as launch, \
             patch.object(server.time, 'sleep'), \
             patch.dict(server.os.environ, {'SUPERVISOR_TOKEN': 'test-only-value'}), \
             patch.object(server.webdriver, 'Chrome') as automated:
            browser.login()
        old_driver.quit.assert_called_once()
        automated.assert_not_called()
        self.assertIsNone(browser.driver)
        self.assertIs(browser.manual, process)
        arguments = launch.call_args.args[0]
        self.assertFalse(any('remote-debugging' in a or 'enable-automation' in a for a in arguments))
        self.assertNotIn('SUPERVISOR_TOKEN', launch.call_args.kwargs['env'])

    def test_automation_cannot_open_profile_while_manual_browser_runs(self):
        browser = server.AccountBrowser()
        browser.manual = MagicMock()
        browser.manual.poll.return_value = None
        with patch.object(server.webdriver, 'Chrome') as automated:
            with self.assertRaises(RuntimeError):
                browser.start()
        automated.assert_not_called()

    def test_timed_out_close_keeps_manual_process_guard(self):
        browser = server.AccountBrowser()
        process = MagicMock()
        process.poll.return_value = None
        process.wait.side_effect = subprocess.TimeoutExpired('chromium', 15)
        browser.manual = process
        with self.assertRaises(subprocess.TimeoutExpired):
            browser.stop_manual()
        self.assertIs(browser.manual, process)
        process.kill.assert_not_called()
        with self.assertRaises(RuntimeError):
            browser.start()

    def test_failed_manual_launch_has_no_automatic_login_fallback(self):
        browser = server.AccountBrowser()
        process = MagicMock()
        process.poll.return_value = 1
        with patch.object(server.subprocess, 'Popen', return_value=process), \
             patch.object(server.time, 'sleep'), \
             patch.object(server.webdriver, 'Chrome') as automated:
            with self.assertRaises(RuntimeError):
                browser.login()
        automated.assert_not_called()



class LoginReasonDiagnostics(unittest.TestCase):
    def browser_at(self, url, title='', body='', password=False):
        browser = server.AccountBrowser()
        drv = MagicMock()
        drv.current_url = url
        drv.title = title
        drv.find_element.return_value.text = body
        drv.find_elements.return_value = [object()] if password else []
        browser.driver = drv
        return browser, drv

    def reason(self, browser):
        with patch.object(server.time, 'sleep'), patch.object(server.Path, 'mkdir'):
            with self.assertRaises(server.LoginRequired) as ctx:
                browser.navigate('/site/hardware')
        return ctx.exception

    def test_each_reason_is_named_and_query_is_dropped(self):
        b, _ = self.browser_at('https://accounts.example.com/x?token=SECRET')
        e = self.reason(b)
        self.assertEqual(e.reason, 'poza_strona')
        self.assertNotIn('SECRET', e.path)
        b, _ = self.browser_at('https://www.kryptex.com/login?next=/site/hardware')
        e = self.reason(b)
        self.assertEqual((e.reason, e.path), ('strona_logowania', 'www.kryptex.com/login'))
        b, _ = self.browser_at('https://www.kryptex.com/site/hardware', password=True)
        self.assertEqual(self.reason(b).reason, 'pole_hasla')
        b, _ = self.browser_at('https://www.kryptex.com/site/hardware', title='Just a moment...')
        self.assertEqual(self.reason(b).reason, 'cloudflare')

    def test_screenshot_failure_does_not_hide_reason(self):
        b, drv = self.browser_at('https://www.kryptex.com/login')
        drv.save_screenshot.side_effect = OSError('disk')
        self.assertEqual(self.reason(b).reason, 'strona_logowania')


class SessionCookieDiagnostics(unittest.TestCase):
    def test_restore_pref_written_and_other_prefs_kept(self):
        import tempfile, json as j
        with tempfile.TemporaryDirectory() as d:
            root = server.Path(d)
            prefs = root/'browser'/'Default'/'Preferences'
            prefs.parent.mkdir(parents=True)
            prefs.write_text(j.dumps({'intl': {'accept_languages': 'pl'}, 'session': {'x': 1}}))
            with patch.object(server, 'ROOT', root):
                server.AccountBrowser.keep_session_cookies()
            data = j.loads(prefs.read_text())
            self.assertEqual(data['session']['restore_on_startup'], 1)
            self.assertEqual(data['session']['x'], 1)
            self.assertEqual(data['intl']['accept_languages'], 'pl')

    def test_restore_pref_created_when_profile_missing(self):
        import tempfile, json as j
        with tempfile.TemporaryDirectory() as d:
            with patch.object(server, 'ROOT', server.Path(d)):
                server.AccountBrowser.keep_session_cookies()
            data = j.loads((server.Path(d)/'browser'/'Default'/'Preferences').read_text())
            self.assertEqual(data['session']['restore_on_startup'], 1)

    def test_cookie_summary_never_contains_values(self):
        b = server.AccountBrowser()
        b.driver = MagicMock()
        b.driver.current_url = 'https://www.kryptex.com/login?next=x'
        b.driver.title = ''
        b.driver.get_cookies.return_value = [
            {'name': 'sessionid', 'value': 'SECRETVALUE', 'expiry': 1},
            {'name': 'csrftoken', 'value': 'OTHERSECRET'}]
        with patch.object(server.Path, 'mkdir'):
            with self.assertRaises(server.LoginRequired) as ctx:
                b.navigate('/site/hardware')
        self.assertEqual(ctx.exception.cookies, ['csrftoken:sesyjne', 'sessionid:trwale'])
        self.assertNotIn('SECRET', str(ctx.exception.cookies))


class PoolAddress(unittest.TestCase):
    def test_empty_address_is_reported_without_network(self):
        sync = object.__new__(server.Sync)
        sync.options = {'pool_address': ''}
        sync.public = MagicMock()
        with self.assertRaises(server.MissingPoolAddress):
            server.asyncio.run(sync.pool_read())
        sync.public.get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
