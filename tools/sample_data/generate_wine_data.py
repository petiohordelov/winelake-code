#!/usr/bin/env python3
"""Synthetic nightly exports for the vinolake demo: a small winery.

Everything here is invented: names, villages, phone numbers, amounts. It is
written to look like a real ERP export so the data lake has something to do:

  * one zip of CSV files per night, cp1251 (Cyrillic), header row unquoted,
    values quoted, CRLF -- the format the pipeline already reads;
  * every night is a FULL dump of every table, not only what changed;
  * amounts in BGN before 2026-01-01 and in EUR from then on (1.95583);
  * growers are people: their names, phones and IBANs are personal data;
  * credit notes are stored NEGATIVE and point to the invoice they correct.

Three nights are written to sample_data/incoming/dt=<date>/export.zip:

  dt=2026-03-02  the full history up to 2026-03-01
  dt=2026-03-03  one more day of sales, plus three changes a lake must notice:
                 a grower's phone corrected, an invoice total corrected, and
                 one delivery deleted in the ERP (gone from the dump)
  dt=2026-03-04  deliberately broken: INVOICE_LINES cut to half its rows, so
                 the checks must stop it before it reaches curated

Usage: python generate_wine_data.py
"""

from __future__ import annotations

import random
import shutil
import zipfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "sample_data"
ENC = "cp1251"
EUR_FROM = date(2026, 1, 1)
RATE = 1.95583
START = date(2024, 1, 1)
DAY1, DAY2, DAY3 = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)


# --- formatting ----------------------------------------------------------------

def bg(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def ts(d: date, h: int = 9, m: int = 0) -> str:
    return f"{bg(d)} {h:02d}:{m:02d}:00"


def money(bgn: float, d: date) -> str:
    """An amount in whatever was legal tender on the document's date."""
    return f"{(bgn if d < EUR_FROM else bgn / RATE):.2f}"


def price(bgn: float, d: date) -> str:
    return f"{(bgn if d < EUR_FROM else bgn / RATE):.4f}"


class Table:
    def __init__(self, name: str, header: str):
        self.name, self.cols, self.rows = name, header.split(","), []

    def add(self, **kw) -> None:
        self.rows.append([str(kw.get(c, "")) for c in self.cols])

    def render(self, rows=None) -> bytes:
        rows = self.rows if rows is None else rows
        lines = [",".join(self.cols)] + ['"' + '","'.join(r) + '"' for r in rows]
        return ("\r\n".join(lines) + "\r\n").encode(ENC, errors="replace")


# --- master data (the same every night) ------------------------------------------

VARIETIES = [  # id, name, colour, base price per kg in BGN
    (1, "Мавруд", "червено", 1.10), (2, "Мерло", "червено", 0.95),
    (3, "Каберне совиньон", "червено", 1.00), (4, "Рубин", "червено", 1.05),
    (5, "Мискет червен", "бяло", 0.85), (6, "Шардоне", "бяло", 1.00),
]
STATIONS = [  # id, name, village
    (1, "Приемен пункт Брестник", "Брестник"), (2, "Приемен пункт Перущица", "Перущица"),
    (3, "Приемен пункт Асеновград", "Асеновград"), (4, "Приемен пункт Сунгурларе", "Сунгурларе"),
]
FIRST = ["Иван", "Георги", "Петър", "Димитър", "Стоян", "Мария", "Елена", "Николай", "Тодор", "Анна",
         "Христо", "Васил", "Росица", "Костадин", "Милена"]
LAST = ["Петров", "Георгиев", "Иванов", "Димитров", "Стоянов", "Николов", "Тодоров", "Христов",
        "Василев", "Костадинов"]
USERS = [  # id, login, full name, plain-text password (fake)
    (101, "admin", "Администратор", "admin123"), (102, "mpetrova", "Мария Петрова", "vino2024"),
    (103, "ggeorgiev", "Георги Георгиев", "loze777"),
]
CUSTOMERS = [  # id, name, city, country
    (1, "Винарна Старият град ООД", "Пловдив", "BG"), (2, "Ресторант Лозата ЕООД", "София", "BG"),
    (3, "Супермаркети Витоша АД", "София", "BG"), (4, "Хотел Морска звезда ООД", "Варна", "BG"),
    (5, "Weinhaus Becker GmbH", "Мюнхен", "DE"), (6, "Vinotheque Laurent SARL", "Лион", "FR"),
    (7, "Bulgarian Wines Ltd", "Лондон", "GB"), (8, "Вино и сирене ЕТ", "Бургас", "BG"),
]
PRODUCTS = [  # id, name, variety_id, bottle litres, base price per bottle in BGN
    (1, "Мавруд резерва 0.75", 1, 0.75, 24.0), (2, "Мерло 0.75", 2, 0.75, 14.0),
    (3, "Каберне совиньон 0.75", 3, 0.75, 15.0), (4, "Рубин 0.75", 4, 0.75, 16.0),
    (5, "Мискет 0.75", 5, 0.75, 11.0), (6, "Шардоне 0.75", 6, 0.75, 15.0),
    (7, "Купаж червено 1.5", 2, 1.5, 22.0),
]


def build(last_day: date) -> dict[str, Table]:
    """Every table as the ERP holds it on the evening of last_day."""
    rng = random.Random(20260302)          # the same stream every night
    t = {}

    t["VARIETIES"] = Table("VARIETIES", "ID,name,colour")
    for i, n, c, _ in VARIETIES:
        t["VARIETIES"].add(ID=i, name=n, colour=c)

    t["STATIONS"] = Table("STATIONS", "ID,name,village")
    for i, n, v in STATIONS:
        t["STATIONS"].add(ID=i, name=n, village=v)

    t["GROWERS"] = Table("GROWERS", "ID,name,phone,iban,station_id,created_at")
    growers = []
    for i in range(1, 41):
        st = rng.choice(STATIONS)[0]
        growers.append((i, st))
        t["GROWERS"].add(ID=i, name=f"{rng.choice(FIRST)} {rng.choice(LAST)}",
                         phone=f"08{rng.randint(7, 9)}{rng.randint(1000000, 9999999)}",
                         iban=f"BG{rng.randint(10, 99)}UNCR7000{rng.randint(1000000000, 9999999999)}",
                         station_id=st, created_at=bg(START - timedelta(days=rng.randint(30, 900))))

    # ERP users: the password column is plain text in the ERP, as in many old
    # systems. The lake must never store it: the registry marks it
    # strip_from_raw, so archive removes it before raw (and refuses to run if
    # no column is marked). Fixed values, no RNG: every other table stays the same.
    t["USERS"] = Table("USERS", "ID,login,full_name,password,modified_at")
    for i, lg, fn, pw in USERS:
        t["USERS"].add(ID=i, login=lg, full_name=fn, password=pw, modified_at=ts(START, 8))

    t["CUSTOMERS"] = Table("CUSTOMERS", "ID,name,city,country")
    for i, n, c, k in CUSTOMERS:
        t["CUSTOMERS"].add(ID=i, name=n, city=c, country=k)

    t["PRODUCTS"] = Table("PRODUCTS", "ID,name,variety_id,bottle_litres")
    for i, n, v, b, _ in PRODUCTS:
        t["PRODUCTS"].add(ID=i, name=n, variety_id=v, bottle_litres=f"{b:.2f}")

    # --- the harvests: deliveries, monthly settlements, wine batches -------------
    t["DELIVERIES"] = Table("DELIVERIES", "ID,delivery_date,grower_id,station_id,variety_id,kg,sugar_brix,acidity,created_at")
    t["SETTLEMENTS"] = Table("SETTLEMENTS", "ID,grower_id,period_from,period_to,kg,price_per_kg,amount,created_at")
    t["WINE_BATCHES"] = Table("WINE_BATCHES", "ID,batch_no,variety_id,start_date,litres")
    t["BATCH_INPUTS"] = Table("BATCH_INPUTS", "ID,batch_id,delivery_id,kg")
    did = sid = bid = iid = 0
    for year in (2024, 2025):
        harvest = [d for d in (date(year, 8, 20) + timedelta(n) for n in range(60)) if d <= last_day]
        month_kg: dict[tuple[int, int, int], float] = {}
        by_variety_day: dict[tuple[int, date], list[tuple[int, float]]] = {}
        for d in harvest:
            for g, st in growers:
                if rng.random() > 0.18:            # each grower delivers on about a fifth of the days
                    continue
                v = rng.choice(VARIETIES)
                kg = round(rng.uniform(300, 2500), 0)
                did += 1
                t["DELIVERIES"].add(ID=did, delivery_date=bg(d), grower_id=g, station_id=st, variety_id=v[0],
                                    kg=f"{kg:.0f}", sugar_brix=f"{rng.uniform(19.0, 25.5):.1f}",
                                    acidity=f"{rng.uniform(5.0, 7.5):.1f}", created_at=ts(d, rng.randint(8, 18)))
                key = (g, d.month, v[0])
                month_kg[key] = month_kg.get(key, 0) + kg
                by_variety_day.setdefault((v[0], d), []).append((did, kg))
        # one settlement per grower, month and variety, raised on the 10th of the next month
        for (g, m, v), kg in sorted(month_kg.items()):
            first = date(year, m, 1)
            last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            raised = last + timedelta(days=10)
            if raised > last_day:
                continue
            p = VARIETIES[v - 1][3] * (1.0 + 0.04 * (year - 2024))
            sid += 1
            t["SETTLEMENTS"].add(ID=sid, grower_id=g, period_from=bg(first), period_to=bg(last), kg=f"{kg:.0f}",
                                 price_per_kg=price(p, first), amount=money(kg * p, first), created_at=bg(raised))
        # a wine batch per variety and week of the harvest, from that week's deliveries
        weeks: dict[tuple[int, int], list[tuple[int, float]]] = {}
        for (v, d), items in by_variety_day.items():
            weeks.setdefault((v, d.isocalendar()[1]), []).extend(items)
        for (v, w), items in sorted(weeks.items()):
            bid += 1
            kg = sum(k for _, k in items)
            start = date.fromisocalendar(year, w, 5)
            t["WINE_BATCHES"].add(ID=bid, batch_no=f"W-{year}-{bid:03d}", variety_id=v, start_date=bg(start),
                                  litres=f"{kg * 0.68:.0f}")
            for dlv, k in items:
                iid += 1
                t["BATCH_INPUTS"].add(ID=iid, batch_id=bid, delivery_id=dlv, kg=f"{k:.0f}")

    # --- sales: invoices, credit notes, debit notes -------------------------------
    t["INVOICES"] = Table("INVOICES", "ID,issue_date,customer_id,document_type,corrects_invoice_id,vat_percent,total_net,total_gross,created_at")
    t["INVOICE_LINES"] = Table("INVOICE_LINES", "ID,invoice_id,product_id,bottles,unit_price,amount_net")
    inv = line = 0
    d = START
    while d <= last_day:
        if d.weekday() < 5 and rng.random() < 0.55:          # about three invoices a week
            c = rng.choice(CUSTOMERS)
            vat = 0 if c[3] != "BG" else 20                     # EU and export sales without VAT
            inv += 1
            sale_no, lines = inv, []
            for p in rng.sample(PRODUCTS, rng.randint(1, 4)):
                bottles = rng.choice([6, 12, 24, 36, 60, 120])
                unit = p[4] * (1.0 + 0.03 * (d.year - 2024))
                lines.append((p[0], bottles, unit))
            net = sum(b * u for _, b, u in lines)
            t["INVOICES"].add(ID=sale_no, issue_date=bg(d), customer_id=c[0], document_type=0, corrects_invoice_id=0,
                              vat_percent=vat, total_net=money(net, d), total_gross=money(net * (1 + vat / 100), d),
                              created_at=ts(d, 10))
            for p, b, u in lines:
                line += 1
                t["INVOICE_LINES"].add(ID=line, invoice_id=sale_no, product_id=p, bottles=b,
                                       unit_price=price(u, d), amount_net=money(b * u, d))
            # now and then a correction a few days later, pointing to the sale
            if rng.random() < 0.07:
                cd = d + timedelta(days=rng.randint(2, 9))
                if cd <= last_day:
                    p, b, u = lines[0]
                    if inv % 3:                                  # credit note: a return, stored NEGATIVE
                        kind, back = 1, -min(b, rng.choice([6, 12]))
                        amount = back * u
                    else:                                        # debit note: a small extra charge
                        kind, back, amount = 2, 0, 15.0
                    inv += 1
                    t["INVOICES"].add(ID=inv, issue_date=bg(cd), customer_id=c[0], document_type=kind,
                                      corrects_invoice_id=sale_no, vat_percent=vat, total_net=money(amount, cd),
                                      total_gross=money(amount * (1 + vat / 100), cd), created_at=ts(cd, 11))
                    line += 1
                    t["INVOICE_LINES"].add(ID=line, invoice_id=inv, product_id=p, bottles=back,
                                           unit_price=price(u if kind == 1 else amount, cd),
                                           amount_net=money(amount, cd))
        d += timedelta(days=1)
    return t


def write(tables: dict[str, Table], night: date, cut: str | None = None) -> Path:
    dest = OUT / "incoming" / f"dt={night.isoformat()}"
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "export.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, tb in sorted(tables.items()):
            rows = tb.rows[: len(tb.rows) // 2] if name == cut else None
            z.writestr(f"{name}.csv", tb.render(rows))
    return path


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)

    day1 = build(DAY1 - timedelta(days=1))
    write(day1, DAY1)

    day2 = build(DAY2 - timedelta(days=1))
    notes = []
    g = day2["GROWERS"]                        # (a) a grower's phone corrected
    g.rows[6][g.cols.index("phone")] = "0888123456"
    notes.append(f"changed  GROWERS.ID={g.rows[6][0]}  phone corrected")
    inv = day2["INVOICES"]                     # (b) an invoice total corrected
    row = next(r for r in inv.rows if r[inv.cols.index("issue_date")].endswith(".02.2026")
               and r[inv.cols.index("document_type")] == "0")
    old = float(row[inv.cols.index("total_gross")])
    row[inv.cols.index("total_gross")] = f"{old - 12.50:.2f}"
    notes.append(f"changed  INVOICES.ID={row[0]}  total_gross {old:.2f} -> {old - 12.50:.2f}")
    dl = day2["DELIVERIES"]                    # (c) a delivery deleted in the ERP
    gone = dl.rows.pop(100)
    bi = day2["BATCH_INPUTS"]
    bi.rows = [r for r in bi.rows if r[bi.cols.index("delivery_id")] != gone[0]]
    notes.append(f"deleted  DELIVERIES.ID={gone[0]}  (and its BATCH_INPUTS row)")
    write(day2, DAY2)

    write(day2, DAY3, cut="INVOICE_LINES")     # broken on purpose
    notes.append("dt=2026-03-04: INVOICE_LINES cut to half (the checks must stop it)")

    for name, tb in sorted(day2.items()):
        print(f"{name:<15} {len(tb.rows):>6} rows")
    print("\n".join(notes))


if __name__ == "__main__":
    main()
