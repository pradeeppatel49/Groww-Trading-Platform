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

The dashboard displays profile permissions, active segments, available margin details, and live snapshots for NIFTY 50, SENSEX and NIFTY BANK. If connection fails, confirm the credential labels and values, your system clock, and that your Groww API subscription is active.

## Development

Run the app with `python app.py`. The `keys.txt` file is never required to install dependencies or load the initial page.
