import json
import sys
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'kryptex_sync'))
from model import money, parse_profit, parse_payouts, summarize_payouts, cost_summary, build_states, fresh, pool_profit

NOW = datetime(2026,11,6,20,10,tzinfo=timezone.utc)


class ModelTests(unittest.TestCase):
    def test_pl_profit(self):
        self.assertEqual(parse_profit('Rentowność\n3 100,00 zł/mies. · 100,00 zł/d')['forecast_30d_pln'],3000.00)

    def test_site_profit(self):
        self.assertEqual(parse_profit('3100.00 zł/mies. · 100.00 zł/d')['daily_pln'],100.00)

    def test_zero(self):
        self.assertEqual(parse_profit('0.00 zł/mies. · 0.00 zł/d')['daily_pln'],0)

    def test_invalid_profit(self):
        for text in ['Just a moment', '100 zł/mies. · 1000 zł/d', '15 zł/mies. · 0 zł/d', 'Saldo 500 zł']:
            with self.subTest(text=text), self.assertRaises(ValueError): parse_profit(text)

    def test_money_range(self):
        for n in ['NaN','Infinity','-1','100000001','one']:
            with self.subTest(n=n), self.assertRaises(ValueError): money(n)

    def test_sample_csv(self):
        rows=parse_payouts('date,currency,amount,fee,amount_btc,status\n'
            '2026-09-10T10:00:00Z,USDC,100,0.5,0.001,Completed\n'
            '2026-10-10T10:00:00Z,USDC,200,0.5,0.002,Completed\n'
            '2026-10-11T10:00:00Z,USDC,50,0.5,0.0005,Canceled')
        d=summarize_payouts(rows)
        self.assertEqual(len(rows),3)
        self.assertEqual(d['completed_count'],2)
        self.assertEqual(d['received']['USDC'],300)
        self.assertEqual(d['fees_already_deducted']['USDC'],1)
        self.assertEqual([r['received'] for r in d['months']],[200,100])

    def test_csv_login_response(self):
        with self.assertRaises(ValueError): parse_payouts('<html>Log in</html>')

    def test_empty_valid_csv(self):
        self.assertEqual(summarize_payouts(parse_payouts('date,currency,amount,fee,amount_btc,status\n'))['completed_count'],0)

    def test_no_naive_date(self):
        with self.assertRaises(ValueError): parse_payouts('date,currency,amount,fee,amount_btc,status\n2026-11-06,USDC,5,0.5,0.1,Completed')

    def test_currencies_and_timezone(self):
        rows=parse_payouts('date,currency,amount,fee,amount_btc,status\n2026-10-31T23:30:00Z,USDC,5,0.5,0.1,Completed\n2026-11-02T12:00:00Z,BTC,0.1,0.0001,0.1,Completed')
        d=summarize_payouts(rows)
        self.assertEqual(d['received'],{'USDC':5,'BTC':0.1})
        self.assertTrue(all(m['month']=='2026-11' for m in d['months']))

    def cost(self):
        return {'ok':True,'cost':1000.00,'kwh':1500.0,'from':'07.10.2026','to':'05.11.2026','checked':NOW.timestamp(),'hours':721}

    def cache(self):
        return {'profit':parse_profit('3100.00 zł/mies. · 100.00 zł/d'),'profit_at':NOW.isoformat()}

    def test_cost_dst_30_days(self):
        self.assertEqual(cost_summary(json.dumps(self.cost()),NOW)['cost'],1000.00)

    def test_operator_publish_delay(self):
        later=NOW+timedelta(days=1)
        d=self.cost();d['checked']=later.timestamp()
        self.assertEqual(cost_summary(json.dumps(d),later)['cost'],1000.00)

    def test_old_operator_window(self):
        later=NOW+timedelta(days=3)
        d=self.cost();d['checked']=later.timestamp()
        self.assertIsNone(cost_summary(json.dumps(d),later))

    def test_incomplete_cost(self):
        for k,v in [('ok',False),('hours',24),('to','04.11.2026'),('checked',NOW.timestamp()-10801),('from','05.11.2026')]:
            d=self.cost();d[k]=v
            with self.subTest(k=k): self.assertIsNone(cost_summary(json.dumps(d),NOW))

    def test_forecast_after_whole_house_cost(self):
        d=build_states(self.cache(),json.dumps(self.cost()),50,NOW,'aktualne')
        self.assertEqual(d['sensor.kryptex_saldo_po_pradzie_30_dni']['state'],1950.00)

    def test_stale_never_zero(self):
        c=self.cache();c['profit_at']=(NOW-timedelta(hours=3)).isoformat()
        d=build_states(c,json.dumps(self.cost()),50,NOW,'blad')
        self.assertEqual(d['sensor.kryptex_prognoza_dzienna']['state'],'unavailable')
        self.assertEqual(d['sensor.kryptex_saldo_po_pradzie_30_dni']['state'],'unavailable')
        self.assertEqual(d['sensor.kryptex_prognoza_dzienna']['attributes']['last_known'],100.00)

    def test_missing_cost_no_balance(self):
        d=build_states(self.cache(),'unavailable',50,NOW,'aktualne')
        self.assertEqual(d['sensor.kryptex_saldo_po_pradzie_30_dni']['state'],'unavailable')

    def test_missing_payouts_no_zero(self):
        d=build_states({},'{}',50,NOW,'wymaga_logowania')
        self.assertEqual(d['sensor.kryptex_wyplaty_usdc']['state'],'unavailable')

    def test_clock_skew(self):
        self.assertFalse(fresh((NOW+timedelta(hours=1)).isoformat(),NOW,7200))



class PoolTests(unittest.TestCase):
    D = Path(__file__).resolve().parent

    def load(self):
        return [json.loads((self.D/n).read_text(encoding='utf-8')) for n in ('w.json','info.json','price.json','nbp.json')]

    def test_pool_sample(self):
        p = pool_profit(*self.load())
        self.assertEqual(p['workers_total'], 3)
        self.assertEqual(p['workers_online'], 3)
        self.assertEqual(p['hashrate_ths_24h'], 300)
        self.assertAlmostEqual(p['daily_pln'], 12.0, delta=0.05)
        self.assertAlmostEqual(p['forecast_30d_pln'], p['daily_pln']*30, delta=0.2)

    def test_offline_listed(self):
        w, i, pr, n = self.load()
        w['results'][0]['status'] = 'offline'
        p = pool_profit(w, i, pr, n)
        self.assertEqual(p['workers_online'], 2)
        self.assertEqual(p['workers_offline'], [w['results'][0]['worker']])

    def test_bad_inputs(self):
        w, i, pr, n = self.load()
        for bad in [({'detail':'x'}, i, pr, n), (w, {'estimated_profit_day': 5}, pr, n),
                    (w, i, [], n), (w, i, pr, {'rates':[{'mid': 400}]}),
                    (w, {'estimated_profit_day': 'nan'}, pr, n)]:
            with self.subTest(), self.assertRaises((ValueError, KeyError, TypeError)):
                pool_profit(*bad)

    def test_states_from_pool(self):
        p = pool_profit(*self.load())
        st = build_states({'profit': p, 'profit_at': NOW.isoformat()}, '', 50, NOW, 'aktualne', 'wymaga_logowania')
        d = st['sensor.kryptex_prognoza_dzienna']
        self.assertEqual(d['state'], p['daily_pln'])
        self.assertEqual(d['attributes']['workers_total'], 3)
        s = st['sensor.kryptex_synchronizacja']['attributes']
        self.assertEqual(s['payouts_status'], 'wymaga_logowania')
        self.assertTrue(s['profitability_fresh'])


if __name__=='__main__':
    unittest.main()
