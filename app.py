import csv
import hashlib
import io
import json
import re
import secrets
import sqlite3
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyotp
from flask import Flask, redirect, render_template, request, url_for
from growwapi import GrowwAPI
from growwapi.groww.exceptions import BaseGrowwException
from requests import RequestException


app = Flask(__name__)
KEYS_FILE = Path(__file__).resolve().parent / "keys.txt"
DATABASE_PATH = Path(__file__).resolve().parent / "instance" / "transactions.sqlite3"
CSRF_TOKEN = secrets.token_urlsafe(32)
ORDER_PAGE_SIZE = 25
HISTORY_PAGE_SIZE = 100
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
QUOTE_BATCH_SIZE = 50
CONSTITUENTS_PATH = Path(__file__).resolve().parent / "data" / "index_constituents.json"
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 64 * 1024

CSV_COLUMN_ALIASES = {
    "trade_date_time": {
        "trade_date_time",
        "trade_datetime",
        "trade_date",
        "trade_time",
        "execution_time",
        "timestamp",
        "date_time",
        "date",
        "trade_date_and_time",
    },
    "trading_symbol": {
        "trading_symbol",
        "symbol",
        "instrument",
        "instrument_name",
        "scrip",
        "stock_name",
        "contract",
    },
    "segment": {"segment", "product_segment", "market_segment"},
    "transaction_type": {
        "transaction_type",
        "buy_sell",
        "transaction",
        "side",
        "action",
        "trade_type",
    },
    "quantity": {"quantity", "qty", "traded_quantity", "trade_quantity"},
    "price": {
        "price",
        "trade_price",
        "execution_price",
        "average_price",
        "avg_price",
        "average_trade_price",
    },
    "exchange": {"exchange", "exchange_name"},
    "product": {"product", "product_type"},
    "trade_status": {"trade_status", "status"},
    "groww_trade_id": {"groww_trade_id", "trade_id", "groww_tradeid"},
    "exchange_trade_id": {"exchange_trade_id", "exchange_tradeid"},
    "groww_order_id": {"groww_order_id", "order_id", "groww_orderid"},
}
REQUIRED_CSV_COLUMNS = {
    "trade_date_time",
    "trading_symbol",
    "segment",
    "transaction_type",
    "quantity",
    "price",
}


class HistoryImportError(ValueError):
    pass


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


def load_constituents() -> dict:
    data = json.loads(CONSTITUENTS_PATH.read_text(encoding="utf-8"))
    companies = data.get("companies")
    sensex_symbols = data.get("sensex_symbols")
    symbols = {company["symbol"] for company in companies}
    sensex_symbol_set = set(sensex_symbols)
    if (
        len(companies) != 50
        or len(symbols) != 50
        or len(sensex_symbols) != 30
        or not sensex_symbol_set.issubset(symbols)
    ):
        raise ValueError("The local index constituent list is incomplete or invalid.")

    return {
        "roster_as_of": data["roster_as_of"],
        "nifty50_source": data["nifty50_source"],
        "sensex_source": data["sensex_source"],
        "nifty50": [
            {**company, "exchange": "NSE"} for company in companies
        ],
        "sensex": [
            {**company, "exchange": "BSE"}
            for company in companies
            if company["symbol"] in sensex_symbol_set
        ],
    }


def fetch_batched_market_data(groww: GrowwAPI, method_name: str, symbols: list[str]):
    method = getattr(groww, method_name)
    market_data = {}
    errors = []
    for offset in range(0, len(symbols), QUOTE_BATCH_SIZE):
        batch = tuple(symbols[offset : offset + QUOTE_BATCH_SIZE])
        try:
            response = method(
                segment=groww.SEGMENT_CASH,
                exchange_trading_symbols=batch,
            )
        except (BaseGrowwException, RequestException, ValueError) as exc:
            message = getattr(exc, "msg", str(exc))
            app.logger.warning(
                "Constituent %s unavailable (%s): %s",
                method_name,
                type(exc).__name__,
                message,
            )
            errors.append(message)
            continue
        if not isinstance(response, dict):
            raise ValueError(f"Groww returned invalid {method_name} market data.")
        market_data.update(response)
    return market_data, errors


def get_constituent_market_data(
    groww: GrowwAPI, constituents: dict, selected_index: str
) -> dict:
    if selected_index not in {"nifty50", "sensex"}:
        raise ValueError("Select either NIFTY 50 or SENSEX.")

    companies = constituents[selected_index]
    symbols = [
        f"{company['exchange']}_{company['symbol']}" for company in companies
    ]
    ltp, ltp_errors = fetch_batched_market_data(groww, "get_ltp", symbols)
    ohlc, ohlc_errors = fetch_batched_market_data(groww, "get_ohlc", symbols)

    for company in companies:
        quote_symbol = f"{company['exchange']}_{company['symbol']}"
        last_price = ltp.get(quote_symbol)
        day_data = ohlc.get(quote_symbol, {})
        previous_close = day_data.get("close")
        change = None
        change_percent = None
        if last_price is not None and previous_close not in (None, 0):
            change = float(last_price) - float(previous_close)
            change_percent = change / float(previous_close) * 100
        company.update(
            {
                "last_price": last_price,
                "open": day_data.get("open"),
                "high": day_data.get("high"),
                "low": day_data.get("low"),
                "previous_close": previous_close,
                "change": change,
                "change_percent": change_percent,
            }
        )

    errors = ltp_errors + ohlc_errors
    return {
        **constituents,
        "selected_index": selected_index,
        "market_data_error": (
            "Groww did not return market data. Confirm your API subscription "
            "includes live market-data access."
            if errors
            else (
                "Groww returned no price quotes for these constituents."
                if not ltp
                else None
            )
        ),
    }


def create_groww_client() -> GrowwAPI:
    api_key, totp_secret = load_credentials()
    totp = pyotp.TOTP(totp_secret).now()
    access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp)
    return GrowwAPI(access_token)


def get_account_data() -> tuple[dict, dict, dict]:
    groww = create_groww_client()
    profile = groww.get_user_profile()
    funds = groww.get_available_margin_details()
    indices = get_index_data(groww)
    return profile, funds, indices


def get_transaction_history(groww: GrowwAPI) -> list[dict]:
    orders = []
    page = 0
    while True:
        response = groww.get_order_list(page=page, page_size=ORDER_PAGE_SIZE)
        order_page = response.get("order_list")
        if not isinstance(order_page, list):
            raise ValueError("Groww returned an invalid order history response.")
        orders.extend(order_page)
        if len(order_page) < ORDER_PAGE_SIZE:
            return orders
        page += 1


def initialize_history_database() -> None:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    try:
        with connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS lifetime_trades (
                    trade_key TEXT PRIMARY KEY,
                    trade_date_time TEXT NOT NULL,
                    trading_symbol TEXT NOT NULL,
                    segment TEXT NOT NULL,
                    transaction_type TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    price TEXT NOT NULL,
                    exchange TEXT,
                    product TEXT,
                    trade_status TEXT,
                    groww_trade_id TEXT,
                    exchange_trade_id TEXT,
                    groww_order_id TEXT,
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
    finally:
        connection.close()


def normalize_csv_header(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def normalize_segment(value: str, row_number: int) -> str:
    segment = normalize_csv_header(value).upper()
    if segment in {"FNO", "FO", "NFO", "F_O", "DERIVATIVES"}:
        return "FNO"
    if segment in {"CASH", "EQ", "EQUITY", "STOCK", "STOCKS"}:
        return "CASH"
    raise HistoryImportError(
        f"Row {row_number}: segment must identify stocks/CASH or F&O/FNO."
    )


def normalize_trade_date(value: str, row_number: int) -> str:
    value = value.strip()
    if not value:
        raise HistoryImportError(f"Row {row_number}: trade date is missing.")
    iso_value = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(iso_value).isoformat(sep=" ")
    except ValueError:
        pass
    for date_format in (
        "%d-%m-%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
        "%d-%b-%Y %H:%M:%S",
        "%d %b %Y %H:%M:%S",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d-%b-%Y",
        "%d %b %Y",
    ):
        try:
            return datetime.strptime(value, date_format).isoformat(sep=" ")
        except ValueError:
            continue
    return value


def parse_lifetime_csv(file_bytes: bytes) -> list[dict]:
    try:
        text = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HistoryImportError("Upload a UTF-8 CSV file.") from exc

    if not text.strip():
        raise HistoryImportError("The uploaded CSV file is empty.")

    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    reader = csv.DictReader(io.StringIO(text, newline=""), dialect=dialect)
    if not reader.fieldnames:
        raise HistoryImportError("The CSV file must include a header row.")

    columns = {}
    for header in reader.fieldnames:
        normalized = normalize_csv_header(header or "")
        for field, aliases in CSV_COLUMN_ALIASES.items():
            if normalized in aliases and field not in columns:
                columns[field] = header

    missing = REQUIRED_CSV_COLUMNS - columns.keys()
    if missing:
        raise HistoryImportError(
            "CSV is missing required columns: " + ", ".join(sorted(missing)) + "."
        )

    parsed_rows = []
    for row_number, row in enumerate(reader, start=2):
        if None in row or not all(
            value is None or isinstance(value, str) for value in row.values()
        ):
            raise HistoryImportError(
                f"Row {row_number}: CSV row does not match the header columns."
            )
        if not any((value or "").strip() for value in row.values()):
            continue

        values = {
            field: (row.get(header) or "").strip() if header else ""
            for field, header in columns.items()
        }
        try:
            quantity = Decimal(values["quantity"].replace(",", ""))
            price = Decimal(
                values["price"].replace(",", "").replace("₹", "").strip()
            )
        except InvalidOperation as exc:
            raise HistoryImportError(
                f"Row {row_number}: quantity and price must be numeric."
            ) from exc
        if (
            not quantity.is_finite()
            or not price.is_finite()
            or quantity <= 0
            or price < 0
        ):
            raise HistoryImportError(
                f"Row {row_number}: quantity must be positive and price must be a valid non-negative number."
            )

        side = values["transaction_type"].upper()
        if side not in {"BUY", "SELL"}:
            raise HistoryImportError(f"Row {row_number}: side must be BUY or SELL.")

        trade = {
            "trade_date_time": normalize_trade_date(
                values["trade_date_time"], row_number
            ),
            "trading_symbol": values["trading_symbol"],
            "segment": normalize_segment(values["segment"], row_number),
            "transaction_type": side,
            "quantity": format(quantity.normalize(), "f"),
            "price": format(price.normalize(), "f"),
            "exchange": values.get("exchange", ""),
            "product": values.get("product", ""),
            "trade_status": values.get("trade_status", ""),
            "groww_trade_id": values.get("groww_trade_id", ""),
            "exchange_trade_id": values.get("exchange_trade_id", ""),
            "groww_order_id": values.get("groww_order_id", ""),
        }
        if not trade["trading_symbol"]:
            raise HistoryImportError(f"Row {row_number}: trading symbol is missing.")
        if trade["exchange_trade_id"]:
            identity = (
                "exchange_trade_id",
                trade["exchange"],
                trade["segment"],
                trade["exchange_trade_id"],
            )
        elif trade["groww_trade_id"]:
            identity = (
                "groww_trade_id",
                trade["segment"],
                trade["groww_trade_id"],
            )
        else:
            identity = tuple(trade.items())
        trade["trade_key"] = hashlib.sha256(
            json.dumps(identity, separators=(",", ":"), ensure_ascii=True).encode(
                "utf-8"
            )
        ).hexdigest()
        parsed_rows.append(trade)

    if not parsed_rows:
        raise HistoryImportError("The CSV file does not contain any trade rows.")
    return parsed_rows


def save_lifetime_trades(trades: list[dict]) -> tuple[int, int]:
    initialize_history_database()
    columns = (
        "trade_key",
        "trade_date_time",
        "trading_symbol",
        "segment",
        "transaction_type",
        "quantity",
        "price",
        "exchange",
        "product",
        "trade_status",
        "groww_trade_id",
        "exchange_trade_id",
        "groww_order_id",
    )
    statement = (
        f"INSERT OR IGNORE INTO lifetime_trades ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})"
    )
    inserted = 0
    connection = sqlite3.connect(DATABASE_PATH)
    try:
        with connection:
            for trade in trades:
                cursor = connection.execute(
                    statement, [trade[column] for column in columns]
                )
                inserted += cursor.rowcount
    finally:
        connection.close()
    return inserted, len(trades) - inserted


def get_lifetime_trades(page: int) -> tuple[list[dict], int]:
    initialize_history_database()
    offset = (page - 1) * HISTORY_PAGE_SIZE
    connection = sqlite3.connect(DATABASE_PATH)
    try:
        connection.row_factory = sqlite3.Row
        total = connection.execute(
            "SELECT COUNT(*) FROM lifetime_trades"
        ).fetchone()[0]
        rows = connection.execute(
            """
            SELECT trade_date_time, trading_symbol, segment, transaction_type,
                   quantity, price, exchange, product, trade_status,
                   groww_trade_id, exchange_trade_id, groww_order_id
            FROM lifetime_trades
            ORDER BY trade_date_time DESC, imported_at DESC
            LIMIT ? OFFSET ?
            """,
            (HISTORY_PAGE_SIZE, offset),
        ).fetchall()
    finally:
        connection.close()
    return [dict(row) for row in rows], total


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


@app.get("/transactions")
def transactions():
    try:
        groww = create_groww_client()
        orders = get_transaction_history(groww)
    except CredentialsError as exc:
        return render_template("transactions.html", error=str(exc)), 400
    except (BaseGrowwException, RequestException, ValueError) as exc:
        app.logger.warning(
            "Groww transaction history failed (%s): %s",
            type(exc).__name__,
            getattr(exc, "msg", str(exc)),
        )
        return render_template(
            "transactions.html",
            error=(
                "Could not retrieve transaction history. Check Groww API access "
                "and try again."
            ),
        ), 502

    return render_template("transactions.html", orders=orders)


@app.get("/market")
def market():
    selected_index = request.args.get("index", "nifty50")
    if selected_index not in {"nifty50", "sensex"}:
        return render_template(
            "market.html",
            market_error="Select either NIFTY 50 or SENSEX.",
            roster={},
            selected_index="nifty50",
        ), 400

    try:
        constituents = load_constituents()
    except (OSError, KeyError, TypeError, ValueError) as exc:
        app.logger.error("Could not load index constituents: %s", exc)
        return render_template(
            "market.html",
            market_error="Could not load the index company lists.",
            roster={},
            selected_index=selected_index,
        ), 500

    try:
        groww = create_groww_client()
        roster = get_constituent_market_data(
            groww,
            constituents,
            selected_index,
        )
        market_error = roster.pop("market_data_error")
    except CredentialsError as exc:
        roster = constituents
        roster["selected_index"] = selected_index
        market_error = str(exc)
    except (BaseGrowwException, RequestException, ValueError) as exc:
        app.logger.warning(
            "Could not load constituent market data (%s): %s",
            type(exc).__name__,
            getattr(exc, "msg", str(exc)),
        )
        roster = constituents
        roster["selected_index"] = selected_index
        market_error = (
            "Could not connect to Groww for quotes. Check the credentials and "
            "market-data API access."
        )

    return render_template(
        "market.html",
        roster=roster,
        market_error=market_error,
        selected_index=selected_index,
    )


def render_lifetime_history(*, message=None, error=None, status=200):
    page = max(request.args.get("page", 1, type=int), 1)
    trades, total = get_lifetime_trades(page)
    total_pages = max((total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE, 1)
    if page > total_pages:
        return redirect(url_for("lifetime_transactions", page=total_pages))
    return (
        render_template(
            "lifetime_transactions.html",
            trades=trades,
            total=total,
            page=page,
            total_pages=total_pages,
            message=message,
            error=error,
            csrf_token=CSRF_TOKEN,
        ),
        status,
    )


@app.route("/lifetime-transactions", methods=["GET", "POST"])
def lifetime_transactions():
    if request.method == "GET":
        imported = request.args.get("imported", type=int)
        duplicates = request.args.get("duplicates", type=int)
        message = None
        if imported is not None and duplicates is not None:
            message = (
                f"Imported {imported} new trade(s); "
                f"skipped {duplicates} duplicate trade(s)."
            )
        return render_lifetime_history(message=message)

    submitted_token = request.form.get("csrf_token", "")
    if not secrets.compare_digest(submitted_token, CSRF_TOKEN):
        return render_lifetime_history(
            error="The form expired. Reload this page and try again.", status=400
        )

    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return render_lifetime_history(
            error="Choose a CSV file to import.", status=400
        )
    if Path(upload.filename).suffix.lower() != ".csv":
        return render_lifetime_history(
            error="Upload a file with the .csv extension.", status=400
        )
    file_bytes = upload.stream.read(MAX_UPLOAD_BYTES + 1)
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        return render_lifetime_history(
            error="CSV files must be 5 MB or smaller.", status=413
        )

    try:
        trades = parse_lifetime_csv(file_bytes)
        imported, duplicates = save_lifetime_trades(trades)
    except HistoryImportError as exc:
        return render_lifetime_history(error=str(exc), status=400)

    return redirect(
        url_for(
            "lifetime_transactions",
            imported=imported,
            duplicates=duplicates,
        )
    )


@app.errorhandler(413)
def request_entity_too_large(_error):
    if request.endpoint == "lifetime_transactions":
        return render_lifetime_history(
            error="CSV files must be 5 MB or smaller.", status=413
        )
    return "Request is too large.", 413


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
