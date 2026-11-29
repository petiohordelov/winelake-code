"""Bulgarian formats, in one place: 1 234 567,89 €, 15.11.2026 г.,
ноември 2026 г., 12,5 %. Used for the reports the agent writes (the
{{...}} placeholders, see knowledge/30-spravka.md) and for the CSV behind
„Изтегли данните“, so a number looks the same wherever it is shown.

Amounts are in euro unless leva are asked for by name: Bulgaria has been in
the euro area since 01.01.2026 and the app shows every amount in EUR
(docs/project plan, "Euro").
"""

import csv
import datetime as dt
import io
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

NBSP = " "  # keeps "1 234 €" and "15.11.2026 г." on one line

MONTHS = [
    "януари", "февруари", "март", "април", "май", "юни",
    "юли", "август", "септември", "октомври", "ноември", "декември",
]

_CURRENCIES = {"EUR": "€", "BGN": "лв."}


def _decimal(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise ValueError(f"{value!r} не е число")
    try:
        # str() first: Decimal(0.1) would carry the float's binary tail.
        return Decimal(str(value).strip().replace(NBSP, "").replace(" ", ""))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{value!r} не е число") from None


def _group(digits: str) -> str:
    out = []
    while len(digits) > 3:
        out.append(digits[-3:])
        digits = digits[:-3]
    out.append(digits)
    return NBSP.join(reversed(out))


def number(value, decimals: int | None = None) -> str:
    """1234567.891 -> "1 234 567,89". With decimals=None: at most two
    decimals, no trailing zeros. Otherwise exactly that many."""
    d = _decimal(value)
    if not d.is_finite():
        raise ValueError(f"{value!r} не е число")
    places = 2 if decimals is None else decimals
    d = d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    sign = "-" if d < 0 else ""
    whole, _, frac = f"{abs(d):f}".partition(".")
    if decimals is None:
        frac = frac.rstrip("0")
    if sign and not whole.strip("0") and not frac.strip("0"):
        sign = ""  # -0,00 is 0,00
    return sign + _group(whole) + ("," + frac if frac else "")


def money(value, currency: str = "EUR", decimals: int = 2) -> str:
    """1234.5 -> "1 234,50 €". Euro unless leva are asked for."""
    return number(value, decimals) + NBSP + _CURRENCIES[currency]


def percent(value, decimals: int = 1) -> str:
    return number(value, decimals) + NBSP + "%"


def _date(value) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise ValueError(f"{value!r} не е дата (очаква се ГГГГ-ММ-ДД)") from None


def date(value) -> str:
    """2026-11-15 -> "15.11.2026 г."."""
    d = _date(value)
    return f"{d.day:02d}.{d.month:02d}.{d.year}{NBSP}г."


def month(value) -> str:
    """2026-11 or 2026-11-01 -> "ноември 2026 г."."""
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}", text):
        text += "-01"
    d = _date(text if not isinstance(value, dt.date) else value)
    return f"{MONTHS[d.month - 1]} {d.year}{NBSP}г."


# --- {{...}} placeholders in the agent's reports ---------------------------

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z0-9]+)\s*:\s*([^{}]*?)\s*\}\}")

_KINDS = {
    "eur": lambda v: money(v),
    "eur0": lambda v: money(v, decimals=0),
    "lv": lambda v: money(v, "BGN"),
    "num": lambda v: number(v),
    "num0": lambda v: number(v, 0),
    "num2": lambda v: number(v, 2),
    "pct": lambda v: percent(v),
    "date": date,
    "month": month,
}


def render(text: str) -> str:
    """Replaces every {{kind:value}} in `text`. A placeholder that cannot be
    rendered raises ValueError naming it, so the model can correct it; a
    report never goes out with a raw placeholder in it."""

    def one(match: re.Match) -> str:
        kind, raw = match.group(1), match.group(2)
        if kind not in _KINDS:
            raise ValueError(
                f"Непознат вид „{kind}“ в {match.group(0)}. Позволени: {', '.join(_KINDS)}."
            )
        try:
            return _KINDS[kind](raw)
        except ValueError as error:
            raise ValueError(f"{match.group(0)}: {error}") from None

    out = _PLACEHOLDER.sub(one, text)
    if "{{" in out or "}}" in out:
        raise ValueError("Останали са незатворени скоби {{ }}. Вид: {{eur:1234.5}}.")
    return out


# --- CSV for „Изтегли данните“ ----------------------------------------------

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# A cell that starts like this is run as a formula by Excel.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "да" if value else "не"
    if isinstance(value, (int, float, Decimal)):
        d = _decimal(value)
        text = f"{d:f}"
        return text.replace(".", ",")  # no thousands separator: Excel reads it as a number
    if isinstance(value, (dt.date, dt.datetime)):
        d = _date(value)
        return f"{d.day:02d}.{d.month:02d}.{d.year}"
    text = str(value)
    if _ISO_DATE.fullmatch(text):
        return f"{text[8:10]}.{text[5:7]}.{text[0:4]}"
    if text.startswith(_FORMULA_START):
        return "'" + text
    return text


def csv_bytes(columns: list[str], rows: list[list]) -> bytes:
    """A CSV that a Bulgarian Excel opens right with a double click: UTF-8
    with a BOM (or Cyrillic turns to mojibake), `;` between cells (the list
    separator where the decimal sign is a comma), decimal comma, dd.mm.yyyy,
    CRLF."""
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([_csv_cell(c) for c in columns])
    for row in rows:
        writer.writerow([_csv_cell(v) for v in row])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")
