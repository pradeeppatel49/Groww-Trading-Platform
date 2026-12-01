# Groww account dashboard

A local Flask dashboard that uses Groww's Python SDK and TOTP authentication to display your account profile and available margin. It is read-only and does not place or manage orders.

## Requirements

- Python 3.9 or newer
- An active Groww Trading API subscription and TOTP credentials from the Groww Cloud API Keys page

## Configure credentials

Keep the existing `keys.txt` in this project folder and format it as:

```text
API_KEY=your_groww_totp_token
TOTP_SECRET=your_totp_secret
```

Do not add quotes around the values. `keys.txt` is excluded by `.gitignore`; never commit it or share its contents. If these credentials have been shared or exposed, revoke them in Groww and generate new ones.

## Install and run

From this project folder in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python app.py
```

If PowerShell prevents environment activation, run the environment's Python directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) and select **Connect to Groww**. The app binds to the local computer only. It creates a fresh TOTP for each connection and keeps the access token in memory only for that request.

The dashboard displays profile permissions, active segments, available margin details, and live snapshots for NIFTY 50, SENSEX and NIFTY BANK. **Index companies** opens a Groww-powered market page with a NIFTY 50/SENSEX selector. Companies appear in four-column square cards with monogram icons, industry, LTP, day change, OHLC and previous close; the first 12 are shown initially, with the rest behind **Show more companies**. The constituent roster is a snapshot in `data/index_constituents.json`; refresh it from the linked exchange sources when the indices rebalance. Groww market-data permissions are required for live prices. **View transactions** opens a read-only page for the current day's CASH (stocks) and FNO orders, including their status and fill details. **Lifetime history** lets you import Groww trade-history CSVs, which are stored locally in the ignored `instance/` folder. Groww's order-list API only provides current-day orders, so the lifetime page includes only records present in the CSV files you import.

The CSV importer accepts a UTF-8 CSV with headers for trade date/time, trading symbol, segment, side (BUY/SELL), quantity and price. For example:

```csv
trade_date_time,trading_symbol,segment,transaction_type,quantity,price,exchange,product,trade_status,groww_trade_id,exchange_trade_id,groww_order_id
2026-11-29T10:15:00,NIFTY26DEC25000CE,FNO,BUY,25,120.50,NSE,MIS,EXECUTED,,EXCHANGE_TRADE_ID,ORDER_ID
```

Re-imported rows with a trade identifier are skipped as duplicates. CSV files are parsed locally, are limited to 5 MB each, and are not sent to Groww.

## Development

Run the app with `python app.py`. The `keys.txt` file is never required to install dependencies or load the initial page.
