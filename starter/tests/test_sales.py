import pytest

from kbqa.cleaning import clean_rows, parse_date


def row(**changes):
    return dict(dict(order_id="a", date="07-06-2026", store_id=" s ", product_id="p",
                     qty="2", amount=" ¥38.00 ", payment="卡"), **changes)


def clean(*rows):
    return clean_rows(rows, {"S", "T"}, {"P", "Q"})


@pytest.mark.parametrize("field,value", [
    ("order_id","b"), ("date","25-07-2026"), ("store_id","T"), ("product_id","Q"),
    ("qty","3"), ("amount","-38"), ("payment","现金"),
])
def test_distinct_lines(field, value):
    other = row(**{field: value})
    first, report = clean(row(), other, row(date="2026/6/7", amount="38", store_id="S"))
    assert len(first) == 2 and report.removed["6_duplicate_row"] == 1
    assert first[0][1:6] == ("2026-06-07", "S", "P", 2, 3800)
    assert set(first) == set(clean(other, row())[0])


def test_rejection_order():
    kept, report = clean(row(date="2025-02-29", amount=None), row(amount=None, qty="0"),
                         row(qty="-1", store_id="?"), row(store_id="?", product_id="?"),
                         row(product_id="?"), row(), row())
    assert list(report.removed.values()) == [1]*6
    assert report.raw_rows == len(kept) + sum(report.removed.values())
    assert parse_date("25-07-2026").isoformat() == "2026-07-25"


@pytest.mark.parametrize("change", [
    dict(qty="1.5"), dict(qty="Infinity"), dict(qty="0"), dict(qty=None),
    dict(amount="NaN"), dict(amount="Infinity"), dict(amount="1¥2"),
    dict(amount="1 2"), dict(amount="1e1000"), dict(amount="0"),
])
def test_invalid_line(change):
    assert clean(row(**change))[0] == []


def test_sqlite_numeric_values():
    assert clean(row(amount=2.5, qty=2))[0][0][4:6] == (2, 250)


def get(shop, route="summary", start="2024-02-28", end="2024-03-01", **filters):
    res = shop.get("/api/metrics/"+route, params=dict(start=start, end=end, **filters))
    assert res.status_code == 200, res.text
    return res.json()


def test_totals(shop):
    assert get(shop) == dict(start="2024-02-28", end="2024-03-01", store_id=None,
                             product_id=None, net_revenue=3.01, refund_amount=1,
                             orders=2, qty=3, aov=1.51)


def test_daily(shop):
    assert get(shop, "daily")["days"] == [
        dict(date="2024-02-28", net_revenue=4.01, orders=2, aov=2.01),
        dict(date="2024-02-29", net_revenue=0, orders=0, aov=None),
        dict(date="2024-03-01", net_revenue=-1, orders=0, aov=None),
    ]


def test_refund_only(shop):
    r = get(shop, start="2024-03-01")
    assert [r[k] for k in ("net_revenue","refund_amount","orders","qty","aov")] == [-1,1,0,-1,None]


def test_filters(shop):
    filters = dict(store_id=" a ", product_id="x")
    r = get(shop, **filters)
    assert (r["net_revenue"], r["orders"], r["aov"], r["qty"]) == (0,1,0,0)
    assert [d["net_revenue"] for d in get(shop, "daily", **filters)["days"]] == [1,0,-1]
    empty = get(shop, store_id="' OR 1=1 --")
    assert empty["aov"] is None
    assert all(empty[k] == 0 for k in ("net_revenue","refund_amount","orders","qty"))


def test_max_day(shop):
    assert get(shop, "daily", "9999-12-31", "9999-12-31")["days"][0]["aov"] is None


@pytest.mark.parametrize("route", ["summary","daily"])
@pytest.mark.parametrize("params", [
    {}, dict(start="2024-01-01"), dict(start="20240101", end="2024-02-01"),
    dict(start="2024-03-01", end="2024-02-29"), dict(start="2025-02-29", end="2025-03-01"),
])
def test_bad_dates(shop, route, params):
    r = shop.get("/api/metrics/"+route, params=params)
    assert r.status_code in (400,422) and r.json()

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
        result = tools.query_metrics("2024-01-01","2024-01-01")
        assert (result["orders"], result["aov"]) == (1,3.05)
    finally:
        tools.close()
