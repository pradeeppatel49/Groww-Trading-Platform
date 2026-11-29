from pathlib import Path

import pyotp
from flask import Flask, render_template
from growwapi import GrowwAPI
from growwapi.groww.exceptions import BaseGrowwException
from requests import RequestException


app = Flask(__name__)
KEYS_FILE = Path(__file__).resolve().parent / "keys.txt"


class CredentialsError(ValueError):
    pass


def load_credentials() -> tuple[str, str]:
    if not KEYS_FILE.is_file():
        raise CredentialsError("Create keys.txt using the format shown in README.md.")

    values = {}
    try:
        lines = KEYS_FILE.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise CredentialsError("keys.txt must be a UTF-8 text file.") from exc

    for line_number, line in enumerate(lines, start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise CredentialsError(
                f"Invalid format on line {line_number} of keys.txt; use KEY=value."
            )
        key, value = (part.strip() for part in line.split("=", 1))
        key = key.upper()
        if key not in {"API_KEY", "TOTP_SECRET"}:
            raise CredentialsError(
                f"Unknown setting on line {line_number} of keys.txt."
            )
        if not value or key in values:
            raise CredentialsError(f"Missing or duplicate {key} in keys.txt.")
        values[key] = value

    missing = {"API_KEY", "TOTP_SECRET"} - values.keys()
    if missing:
        raise CredentialsError(
            "keys.txt must contain both API_KEY and TOTP_SECRET."
        )
    return values["API_KEY"], values["TOTP_SECRET"]


def get_index_data(groww: GrowwAPI) -> dict:
    instruments = (
        ("NIFTY 50", "NSE_NIFTY"),
        ("SENSEX", "BSE_SENSEX"),
        ("NIFTY BANK", "NSE_BANKNIFTY"),
    )
    symbols = tuple(symbol for _, symbol in instruments)
    try:
        ltp = groww.get_ltp(
            segment=groww.SEGMENT_CASH,
            exchange_trading_symbols=symbols,
        )
    except (BaseGrowwException, RequestException, ValueError) as exc:
        app.logger.warning(
            "Index LTP data unavailable (%s): %s",
            type(exc).__name__,
            getattr(exc, "msg", str(exc)),
        )
        ltp = {}

    try:
        ohlc = groww.get_ohlc(
            segment=groww.SEGMENT_CASH,
            exchange_trading_symbols=symbols,
        )
    except (BaseGrowwException, RequestException, ValueError) as exc:
        app.logger.warning(
            "Index OHLC data unavailable (%s): %s",
            type(exc).__name__,
            getattr(exc, "msg", str(exc)),
        )
        ohlc = {}

    index_data = {}
    for name, symbol in instruments:
        last_price = ltp.get(symbol)
        snapshot = ohlc.get(symbol, {})
        previous_close = snapshot.get("close")
        change = None
        change_percent = None
        if last_price is not None and previous_close not in (None, 0):
            change = float(last_price) - float(previous_close)
            change_percent = (change / float(previous_close)) * 100
        index_data[name] = {
            "last_price": last_price,
            "open": snapshot.get("open"),
            "high": snapshot.get("high"),
            "low": snapshot.get("low"),
            "previous_close": previous_close,
            "change": change,
            "change_percent": change_percent,
        }
    return index_data


def get_account_data() -> tuple[dict, dict, dict]:
    api_key, totp_secret = load_credentials()
    totp = pyotp.TOTP(totp_secret).now()
    access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp)
    groww = GrowwAPI(access_token)
    profile = groww.get_user_profile()
    funds = groww.get_available_margin_details()
    indices = get_index_data(groww)
    return profile, funds, indices


@app.after_request
def prevent_account_data_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/connect")
def connect():
    try:
        profile, funds, indices = get_account_data()
    except CredentialsError as exc:
        return render_template("index.html", error=str(exc)), 400
    except (BaseGrowwException, RequestException, ValueError) as exc:
        app.logger.warning(
            "Groww connection failed (%s): %s",
            type(exc).__name__,
            getattr(exc, "msg", str(exc)),
        )
        return render_template(
            "index.html",
            error=(
                "Could not retrieve account details. Check the credentials and "
                "Groww API access, then try again."
            ),
        ), 502

    return render_template(
        "index.html",
        profile=profile,
        funds=funds,
        indices=indices,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
