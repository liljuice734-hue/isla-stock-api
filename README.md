# Isla Stock & Orders API

A web service that keeps stock and orders for other apps, such as a shop website or a till. Built by IslaTech.

**Demo project.** The goods, people and orders are invented. No real business has used it yet. [Isla Shop](https://github.com/liljuice734-hue/isla-shop) is a website that uses it.

## What it does

- Products, prices, stock, and a list of what to reorder
- Orders from placed to delivered. Cancelling returns the stock
- A record of every stock change: why, who, and what was left
- Sign-in with viewer, staff and admin roles, and keys for other apps
- Documentation you can try in the browser at `/docs`

What it is careful about:

- **No overselling.** In the tests, 40 orders arrive together for the last 5 items. Exactly 5 are accepted
- **No double orders.** An app that lost its connection can send an order again with the same `Idempotency-Key` and gets the first order back
- **No half orders.** If one product is short, nothing is taken
- **No lost money to rounding.** Money is kept in whole ngwee

## Try the demo (Windows PowerShell, from this folder)

Needs Python 3.12.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_demo.py
```

Open http://127.0.0.1:8070. The sign-in details are printed in the window. Demo data is made again on every start.

## Use it from an app

```python
import httpx

order = {"customer": "Natasha Zulu", "phone": "097 000 0060", "lines": [{"sku": "MUG-CLY", "quantity": 2}]}
answer = httpx.post("http://127.0.0.1:8070/v1/orders", json=order,
                    headers={"Authorization": f"Bearer {app_key}", "Idempotency-Key": "basket-0001"})
print(answer.json()["code"], answer.json()["total"])
```

## Settings for real use

```powershell
$env:DATABASE_URL = "postgresql://user:password@server/stock"   # leave out for a file, stock.db
.\.venv\Scripts\python.exe add_admin.py you@example.com
.\.venv\Scripts\python.exe run_server.py
```

`HOST` and `PORT` are read too. It listens on this computer only unless you change `HOST`. Put it behind HTTPS before you do.

## Test it

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

Set `TEST_DATABASE_URL` to an **empty** PostgreSQL database to test with that. The tests erase what is in it.

## Known limits

- It takes no payments. Staff write down that an order was paid
- One currency and one stock room
- The wrong-password count is kept in memory, so it is per server and is lost on restart
- App keys have no limit on requests
- New versions that change tables need a migration, which is not set up yet
- Report days are UTC days, which start at 02:00 in Zambia
- The `/docs` page loads its viewer from the internet

Copyright IslaTech. All rights reserved.
