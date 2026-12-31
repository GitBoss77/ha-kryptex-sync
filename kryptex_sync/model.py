"""Validated data only. No account authentication or browser secrets here.

Profitability comes from the public Kryptex Pool API (no login); payouts
still come from the account CSV export when a session exists."""
import csv
import io
import json
import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

WARSAW = ZoneInfo('Europe/Warsaw')


def money(value):
    try:
        n = Decimal(re.sub(r'\s', '', str(value)).replace(',', '.'))
    except InvalidOperation as exc:
        raise ValueError('Invalid monetary value') from exc
    if not n.is_finite() or n < 0 or n > 100000000:
        raise ValueError('Monetary value outside range')
    return n


def parse_profit(text):
    # Read the first summary only; never add individual worker forecasts twice.
    m = re.search(r'(\d[\d\s.,]*)\s*zł/mies\.?\s*[·•]\s*(\d[\d\s.,]*)\s*zł/d', text)
    if not m:
        raise ValueError('Profitability summary not found')
    monthly, daily = money(m[1]), money(m[2])
    if daily and not Decimal(27) <= monthly / daily <= Decimal(32):
        raise ValueError('Inconsistent daily and monthly forecasts')
    if not daily and monthly:
        raise ValueError('Inconsistent zero forecast')
    return {'daily_pln': float(daily), 'site_monthly_pln': float(monthly),
            'forecast_30d_pln': float((daily * 30).quantize(Decimal('.01')))}


def _num(value, low, high, what):
    try:
        n = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid '+what) from exc
    if n != n or not low <= n <= high:
        raise ValueError(what+' outside range')
    return n


def pool_profit(workers, pool_info, price_chart, nbp):
    """Estimate from the public pool API.

    estimated_profit_day = coin per H/s per day after the pool fee (checked
    against emission x hashrate share on 11.12.2026). Uses the 24 h average
    hashrate of every worker the pool lists, so a rig that dropped out a few
    hours ago still counts with what it actually mined.
    """
    rows = workers.get('results') if isinstance(workers, dict) else None
    if not isinstance(rows, list) or len(rows) > 500:
        raise ValueError('Unexpected workers response')
    hashrate = 0.0
    names_off = []
    for r in rows:
        hashrate += _num(r.get('avg_hashrate_24h', 0), 0, 1e18, 'hashrate')
        if r.get('status') != 'online':
            names_off.append(str(r.get('worker', '?'))[:40])
    epd = _num(pool_info.get('estimated_profit_day'), 0, 1e-6, 'pool estimate')
    if not isinstance(price_chart, list) or not price_chart:
        raise ValueError('Empty price chart')
    price = _num(price_chart[-1].get('price'), 0.0001, 100000, 'coin price')
    price_at = _num(price_chart[-1].get('timestamp'), 1.6e12, 4e12, 'price time')
    usd_pln = _num(nbp['rates'][-1]['mid'], 2, 10, 'USD/PLN')
    coin_day = hashrate * epd
    daily = coin_day * price * usd_pln
    return {'daily_pln': round(daily, 2), 'forecast_30d_pln': round(daily * 30, 2),
            'source': 'pool.kryptex.com (publiczne API, szacunek)',
            'hashrate_ths_24h': round(hashrate / 1e12), 'workers_total': len(rows),
            'workers_online': len(rows) - len(names_off), 'workers_offline': names_off,
            'coin': 'PRL', 'coin_per_day': round(coin_day, 2), 'coin_price_usd': round(price, 4),
            'coin_price_at': datetime.fromtimestamp(price_at / 1000, timezone.utc).isoformat(),
            'usd_pln': usd_pln, 'usd_pln_date': str(nbp['rates'][-1].get('effectiveDate', ''))[:10]}


def parse_payouts(text):
    if len(text) > 8_000_000:
        raise ValueError('CSV too large')
    reader = csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
    if not {'date', 'currency', 'amount', 'fee', 'amount_btc', 'status'} <= set(reader.fieldnames or []):
        raise ValueError('Unexpected CSV schema')
    rows = []
    for row in reader:
        if row['status'] not in ('Completed', 'Canceled', 'Cancelled', 'Pending', 'Processing', 'Rejected', 'Failed'):
            raise ValueError('Unknown payout status')
        when = datetime.fromisoformat(row['date'].replace('Z', '+00:00'))
        if when.tzinfo is None:
            raise ValueError('Missing time zone')
        currency = row['currency'].strip().upper()
        if not re.fullmatch(r'[A-Z0-9]{2,12}', currency):
            raise ValueError('Invalid currency')
        rows.append({'date': when.astimezone(timezone.utc).isoformat(), 'currency': currency,
                     'amount': str(money(row['amount'])), 'fee': str(money(row['fee'])),
                     'status': row['status']})
    # The export has no transaction ID. Do not deduplicate legitimate identical payouts.
    return sorted(rows, key=lambda r: r['date'], reverse=True)


def summarize_payouts(rows):
    total, fees, months, count = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal), 0
    completed = []
    for row in rows:
        if row['status'] != 'Completed':
            continue
        c, a = row['currency'], money(row['amount'])
        total[c] += a
        fees[c] += money(row['fee'])
        month = datetime.fromisoformat(row['date']).astimezone(WARSAW).strftime('%Y-%m')
        months[(month, c)] += a
        count += 1
        completed.append(row)
    return {'completed_count': count, 'received': {k: float(v) for k, v in total.items()},
            'fees_already_deducted': {k: float(v) for k, v in fees.items()},
            'months': [{'month': m, 'currency': c, 'received': float(v)}
                       for (m, c), v in sorted(months.items(), reverse=True)],
            'recent': completed[:20]}


def fresh(timestamp, now, seconds):
    try:
        age = (now - datetime.fromisoformat(timestamp)).total_seconds()
        return 0 <= age <= seconds
    except (ValueError, TypeError):
        return False


def cost_summary(raw, now):
    try:
        d = json.loads(raw)
        checked = datetime.fromtimestamp(d['checked'], timezone.utc)
        start = datetime.strptime(d['from'], '%d.%m.%Y').date()
        end = datetime.strptime(d['to'], '%d.%m.%Y').date()
        # The operator publishes meter readings with a delay. Use the last
        # complete 30-day window, with its explicit dates, at most 3 days behind.
        lag = (now.astimezone(WARSAW).date()-end).days
        if d.get('ok') is not True or (end-start).days != 29 or not 1 <= lag <= 3:
            return None
        if not 0 <= (now-checked).total_seconds() <= 10800:
            return None
        if d.get('hours') not in (719,720,721):
            return None
        return {**d, 'cost': float(money(d['cost']))}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, OverflowError):
        return None


def build_states(cache, cost_raw, fixed, now, status, payouts_status=None):
    out = {}
    def add(key, state, name, unit=None, **attrs):
        a = {'friendly_name': name, 'icon': 'mdi:pickaxe', **attrs}
        if unit:
            a['unit_of_measurement'] = unit
        out['sensor.kryptex_'+key] = {'state': state if state is not None else 'unavailable', 'attributes': a}
    p, pt = cache.get('profit', {}), cache.get('profit_at')
    valid = fresh(pt, now, 7200)
    for k, field, name in [('prognoza_dzienna','daily_pln','Kryptex — prognoza dzienna'),
                            ('prognoza_30_dni','forecast_30d_pln','Kryptex — prognoza 30 dni')]:
        add(k, p.get(field) if valid else None, name, 'PLN', source_updated_at=pt,
            data_kind='forecast', last_known=p.get(field),
            **{a: p.get(a) for a in ('source', 'hashrate_ths_24h', 'workers_total', 'workers_online',
                                     'workers_offline', 'coin', 'coin_per_day', 'coin_price_usd',
                                     'usd_pln', 'usd_pln_date') if a in p})
    cost = cost_summary(cost_raw, now)
    balance = round(p['forecast_30d_pln'] - cost['cost'] - fixed, 2) if valid and cost else None
    add('saldo_po_pradzie_30_dni', balance, 'Kryptex — prognoza salda po prądzie', 'PLN',
        source_updated_at=pt, electricity=cost, monthly_fixed_pln=fixed,
        data_kind='forecast_minus_past_30_complete_days_house_electricity')
    add('ostatni_odczyt', pt, 'Kryptex — ostatni odczyt rentowności', device_class='timestamp')
    pay, pat = cache.get('payouts', {}), cache.get('payouts_at')
    pv = fresh(pat, now, 172800)
    add('wyplaty_usdc', pay.get('received', {}).get('USDC', 0) if pv else None,
        'Kryptex — otrzymane wypłaty USDC', 'USDC', source_updated_at=pat,
        completed_count=pay.get('completed_count'), months=pay.get('months', []),
        recent=pay.get('recent', []), received_by_currency=pay.get('received', {}),
        fees_already_deducted=pay.get('fees_already_deducted', {}))
    add('ostatni_odczyt_wyplat', pat, 'Kryptex — ostatni odczyt wypłat', device_class='timestamp')
    add('synchronizacja', status, 'Kryptex — synchronizacja',
        profitability_fresh=valid, payouts_fresh=pv, electricity_fresh=bool(cost),
        profitability_source=p.get('source', 'konto kryptex.com'), payouts_status=payouts_status,
        update_interval_minutes=30)
    return out
