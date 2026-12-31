# Kryptex Sync for Home Assistant

Unofficial Home Assistant app (add-on) that shows Kryptex mining data as sensors. Not affiliated with Kryptex.

- **Estimated earnings** come from the public Kryptex Pool API. No login is needed.
- **Payout history** (optional) comes from the CSV export in your own Kryptex account, after you sign in by hand in the app window.
- The app never starts a withdrawal and never asks for your password in its settings.

The interface and sensor names are in Polish. Amounts are in PLN, using the NBP exchange rate. Only the PRL (Pearl) coin is supported.

## Install

1. In Home Assistant open the app (add-on) store, then **Repositories**, and add the address of this repository.
2. Install **Kryptex Sync**.
3. In **Configuration** set `pool_address`, then start the app.

| Option | Meaning |
|---|---|
| `pool_address` | Your Kryptex pool account. Without it the status is `brak_adresu_puli`. |
| `profitability_minutes` | How often to read the pool (15–240). |
| `payouts_hours` | How often to read payouts (1–24). |
| `monthly_fixed_cost_pln` | Fixed monthly electricity charges, used for the balance. |
| `cost_entity` | Optional `input_text` with your 30-day electricity cost (see below). |

## Sensors

`sensor.kryptex_prognoza_dzienna`, `sensor.kryptex_prognoza_30_dni`, `sensor.kryptex_saldo_po_pradzie_30_dni`, `sensor.kryptex_wyplaty_usdc`, `sensor.kryptex_ostatni_odczyt`, `sensor.kryptex_ostatni_odczyt_wyplat`, `sensor.kryptex_synchronizacja`

Earnings are an **estimate**: 24-hour average hashrate × pool estimate × current coin price × USD/PLN. Exchange costs are not included.

The balance sensor needs `cost_entity`, holding JSON for the last 30 complete days. `checked` is a Unix time no older than 3 hours, and `to` is 1–3 days ago:

```json
{"ok": true, "cost": 1000.0, "from": "07.10.2026", "to": "05.11.2026", "hours": 721, "checked": 1793995800}
```

## Security

- Your Kryptex session is stored in the app's private data. **Home Assistant backups contain it**, so treat them as confidential.
- Chromium runs inside the container with its sandbox turned off. Do not use it for other sites.
- The interface is available only through Home Assistant ingress. No LAN port is opened.

## Tests

```
python -m unittest discover -s tests
```

On Windows first run `pip install tzdata`. The test data is made up.

The code was written with the help of AI tools. MIT licence, see [LICENSE](LICENSE).
