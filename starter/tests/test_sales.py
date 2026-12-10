"""分别测清洗、聚合和 HTTP，防止上游误删与下游重复计数相互抵消。"""

import pytest
from kbqa.cleaning import clean_rows, parse_date


def row(**changes):
    return dict(
        {
            "order_id": "a",
            "date": "07-06-2026",
            "store_id": " s ",
            "product_id": "p",
            "qty": "2",
            "amount": " ¥38.00 ",
            "payment": "卡",
        },
        **changes,
    )


def clean(*rows):
    return clean_rows(rows, {"S", "T"}, {"P", "Q"})


@pytest.mark.parametrize(
    "field,value",
    [
        ("order_id", "b"),
        ("date", "25-07-2026"),
        ("store_id", "T"),
        ("product_id", "Q"),
        ("qty", "3"),
        ("amount", "-38"),
        ("payment", "现金"),
    ],
)
def test_distinct_lines(field, value):
    other = row(**{field: value})
    first, report = clean(row(), other, row(date="2026/6/7", amount="38", store_id="S"))
    assert len(first) == 2 and report.removed["6_duplicate_row"] == 1
    assert first[0][1:6] == ("2026-06-07", "S", "P", 2, 3800)
    assert set(first) == set(clean(other, row())[0])


def test_rejection_order():
    kept, report = clean(
        row(date="2025-02-29", amount=None),
        row(amount=None, qty="0"),
        row(qty="-1", store_id="?"),
        row(store_id="?", product_id="?"),
        row(product_id="?"),
        row(),
        row(),
    )
    assert {k: v for k, v in report.removed.items() if v} == {
        "1_unparseable_date": 1,
        "2_empty_amount": 1,
        "3_qty_le_zero": 1,
        "4_store_not_in_stores": 1,
        "5_product_not_in_products": 1,
        "6_duplicate_row": 1,
    }
    assert report.raw_rows == len(kept) + sum(report.removed.values())
    assert parse_date("25-07-2026").isoformat() == "2026-07-25"


@pytest.mark.parametrize(
    "change",
    [
        {"qty": "1.5"},
        {"qty": "Infinity"},
        {"qty": "0"},
        {"qty": None},
        {"amount": "NaN"},
        {"amount": "Infinity"},
        {"amount": "1¥2"},
        {"amount": "1 2"},
        {"amount": "1e1000"},
        {"amount": "0"},
    ],
)
def test_invalid_line(change):
    assert clean(row(**change))[0] == []


def test_sqlite_numeric_values():
    assert clean(row(amount=2.5, qty=2))[0][0][4:6] == (2, 250)


def get(shop, route="summary", start="2024-02-28", end="2024-03-01", **filters):
    res = shop.get(
        "/api/metrics/" + route, params=dict(start=start, end=end, **filters)
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_totals(shop):
    assert get(shop) == {
        "start": "2024-02-28",
        "end": "2024-03-01",
        "store_id": None,
        "product_id": None,
        "net_revenue": 3.01,
        "refund_amount": 1,
        "orders": 2,
        "qty": 3,
        "aov": 1.51,
    }


def test_daily(shop):
    assert get(shop, "daily")["days"] == [
        {"date": "2024-02-28", "net_revenue": 4.01, "orders": 2, "aov": 2.01},
        {"date": "2024-02-29", "net_revenue": 0, "orders": 0, "aov": None},
        {"date": "2024-03-01", "net_revenue": -1, "orders": 0, "aov": None},
    ]


def test_refund_only(shop):
    r = get(shop, start="2024-03-01")
    assert [r[k] for k in ("net_revenue", "refund_amount", "orders", "qty", "aov")] == [
        -1,
        1,
        0,
        -1,
        None,
    ]


def test_filters(shop):
    filters = {"store_id": " a ", "product_id": "x"}
    r = get(shop, **filters)
    assert (r["net_revenue"], r["orders"], r["aov"], r["qty"]) == (0, 1, 0, 0)
    assert [d["net_revenue"] for d in get(shop, "daily", **filters)["days"]] == [
        1,
        0,
        -1,
    ]
    empty = get(shop, store_id="' OR 1=1 --")
    assert empty["aov"] is None
    assert all(empty[k] == 0 for k in ("net_revenue", "refund_amount", "orders", "qty"))


def test_max_day(shop):
    assert get(shop, "daily", "9999-12-31", "9999-12-31")["days"][0]["aov"] is None


@pytest.mark.parametrize("route", ["summary", "daily"])
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"start": "2024-01-01"},
        {"start": "20240101", "end": "2024-02-01"},
        {"start": "2024-03-01", "end": "2024-02-29"},
        {"start": "2025-02-29", "end": "2025-03-01"},
    ],
)
def test_bad_dates(shop, route, params):
    r = shop.get("/api/metrics/" + route, params=params)
    assert r.status_code in (400, 422) and r.json()


def test_order_denominator(tmp_path):
    # Bypass cleaning so a dropped second line cannot conceal COUNT(*).
    import sqlite3

    from kbqa.tools import DataTools

    path = tmp_path / "isolated.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE sales_clean(date,order_id,amount_cents,qty,is_refund);
        INSERT INTO sales_clean VALUES ('2024-01-01','a',100,1,0),('2024-01-01','a',205,1,0);
    """)
    db.close()
    tools = DataTools(path)
    try:
        result = tools.query_metrics("2024-01-01", "2024-01-01")
        assert (result["orders"], result["aov"]) == (1, 3.05)
    finally:
        tools.close()


@pytest.mark.parametrize(
    "raw", ["2023-02-29", "31-04-2024", "2026/13/1", "", None, "2026-09-01 00:00"]
)
def test_bad_pos_dates(raw):
    assert parse_date(raw) is None


@pytest.mark.parametrize("raw", ["2024-02-29", "2024/2/29", "29-02-2024"])
def test_leap_formats(raw):
    assert parse_date(raw).isoformat() == "2024-02-29"


def test_same_order_refund():
    rows, report = clean(row(), row(date="2026-07-01", amount="￥-38.00"))
    assert (report.kept_sales_rows, report.kept_refund_rows) == (1, 1)
    assert rows[-1][1] == "2026-07-01" and (rows[-1][5], rows[-1][7]) == (-3800, 1)


@pytest.mark.parametrize("route", ["summary", "daily"])
@pytest.mark.parametrize("key,value", [("store_id", ""), ("product_id", "  ")])
def test_blank_filter(shop, route, key, value):
    r = shop.get(
        "/api/metrics/" + route,
        params={"start": "2024-02-28", "end": "2024-03-01", key: value},
    )
    assert r.status_code in (400, 422) and r.json()


def test_day_and_summary_agree(shop):
    for day in get(shop, "daily")["days"]:
        summary = get(shop, start=day["date"], end=day["date"])
        assert all(day[key] == summary[key] for key in ("orders", "net_revenue", "aov"))


def test_empty_period_padding(shop):
    days = get(shop, "daily", "2025-12-31", "2026-01-01")["days"]
    assert days == [
        {"date": d, "net_revenue": 0, "orders": 0, "aov": None}
        for d in ("2025-12-31", "2026-01-01")
    ]
