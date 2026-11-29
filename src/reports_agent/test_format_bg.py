import csv
import datetime as dt
import io
from decimal import Decimal

import pytest

import format_bg
from format_bg import NBSP


def spaces(text: str) -> str:
    """Non-breaking spaces as plain ones, so the expected values read easily."""
    return text.replace(NBSP, " ")


def test_format_bg_number():
    assert spaces(format_bg.number("1234567.891")) == "1 234 567,89"
    assert spaces(format_bg.number(Decimal("1234.5"))) == "1 234,5"  # no trailing zeros by default
    assert spaces(format_bg.number(1234.5, 2)) == "1 234,50"
    assert format_bg.number(999) == "999"
    assert spaces(format_bg.number(1000)) == "1 000"
    assert spaces(format_bg.number("-1234.565", 2)) == "-1 234,57"  # half up, not banker's
    assert format_bg.number("-0.001", 2) == "0,00"
    assert format_bg.number(0.1 + 0.2) == "0,3"  # no float tail
    assert NBSP in format_bg.number(1234567)  # the groups never wrap
    with pytest.raises(ValueError):
        format_bg.number("много")
    with pytest.raises(ValueError):
        format_bg.number("NaN")


def test_format_bg_money():
    assert spaces(format_bg.money("1234567.891")) == "1 234 567,89 €"
    assert spaces(format_bg.money(5)) == "5,00 €"
    assert spaces(format_bg.money("1234567.5", decimals=0)) == "1 234 568 €"
    assert spaces(format_bg.money(2500, "BGN")) == "2 500,00 лв."


def test_amounts_default_to_eur():
    # Nobody has to remember to ask for euro: it is what you get.
    assert format_bg.money(10).endswith("€")
    assert spaces(format_bg.render("{{eur:10}} и {{eur0:10.6}}")) == "10,00 € и 11 €"
    # Leva only by name.
    assert spaces(format_bg.render("{{lv:10}}")) == "10,00 лв."
    assert "лв" not in format_bg.render("{{eur:10}} {{num:10}} {{pct:10}}")


def test_format_bg_date():
    assert spaces(format_bg.date("2026-11-15")) == "15.11.2026 г."
    assert spaces(format_bg.date(dt.date(2026, 1, 5))) == "05.01.2026 г."
    assert spaces(format_bg.date(dt.datetime(2026, 1, 5, 23, 59))) == "05.01.2026 г."
    assert spaces(format_bg.date("2026-11-15 10:30:00")) == "15.11.2026 г."
    with pytest.raises(ValueError):
        format_bg.date("15.11.2026")


def test_format_bg_month():
    assert spaces(format_bg.month("2026-11")) == "ноември 2026 г."
    assert spaces(format_bg.month("2026-01-01")) == "януари 2026 г."
    assert spaces(format_bg.month(dt.date(2025, 8, 31))) == "август 2025 г."
    with pytest.raises(ValueError):
        format_bg.month("2026-13")


def test_percent():
    assert spaces(format_bg.percent("12.345")) == "12,3 %"
    assert spaces(format_bg.percent(-4)) == "-4,0 %"


def test_render_replaces_every_placeholder():
    html = "<td class=\"num\">{{ eur:1234.5 }}</td><td>{{num0:1234.5}}</td><p>{{month:2026-10}}, {{date:2026-10-31}}</p>"
    assert spaces(format_bg.render(html)) == (
        "<td class=\"num\">1 234,50 €</td><td>1 235</td><p>октомври 2026 г., 31.10.2026 г.</p>"
    )
    assert format_bg.render("без скоби") == "без скоби"


@pytest.mark.parametrize("text", ["{{eur:}}", "{{eur:abc}}", "{{usd:5}}", "{{date:31.10.2026}}", "{{eur:5", "5}}"])
def test_render_refuses_what_it_cannot_format(text):
    # The report must not go out with a raw placeholder in it.
    with pytest.raises(ValueError):
        format_bg.render(text)


def test_csv_opens_in_bg_excel():
    data = format_bg.csv_bytes(
        ["Клиент", "Приход без ДДС, €", "Дата", "Платено"],
        [
            ["ЛИДЛ БЪЛГАРИЯ ЕООД", Decimal("1234567.89"), "2026-10-31", True],
            ["Фирма; с \"кавички\"", 12.5, dt.date(2026, 1, 5), False],
            ["=HYPERLINK(\"x\")", -3, None, None],
        ],
    )
    # UTF-8 with a BOM: without it Excel shows the Cyrillic as mojibake.
    assert data.startswith(b"\xef\xbb\xbf")
    text = data[3:].decode("utf-8")
    assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", "")
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=";"))
    assert rows[0] == ["Клиент", "Приход без ДДС, €", "Дата", "Платено"]
    # Decimal comma, no thousands separator, dd.mm.yyyy: Excel reads them as number and date.
    assert rows[1] == ["ЛИДЛ БЪЛГАРИЯ ЕООД", "1234567,89", "31.10.2026", "да"]
    assert rows[2] == ["Фирма; с \"кавички\"", "12,5", "05.01.2026", "не"]
    # Text that would run as a formula is defused; a negative number stays a number.
    assert rows[3] == ["'=HYPERLINK(\"x\")", "-3", "", ""]
