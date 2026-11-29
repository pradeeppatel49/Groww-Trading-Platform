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


def get_account_data() -> tuple[dict, dict]:
    api_key, totp_secret = load_credentials()
    totp = pyotp.TOTP(totp_secret).now()
    access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp)
    groww = GrowwAPI(access_token)
    profile = groww.get_user_profile()
    funds = groww.get_available_margin_details()
    return profile, funds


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
        profile, funds = get_account_data()
    except CredentialsError as exc:
        return render_template("index.html", error=str(exc)), 400
    except (BaseGrowwException, RequestException, ValueError) as exc:
        app.logger.warning("Groww connection failed (%s)", type(exc).__name__)
        return render_template(
            "index.html",
            error=(
                "Could not retrieve account details. Check the credentials and "
                "Groww API access, then try again."
            ),
        ), 502

    return render_template("index.html", profile=profile, funds=funds)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
