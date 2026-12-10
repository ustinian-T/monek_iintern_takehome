"""复查用例 2：清洗与指标口径（KB-001）。

每条用例都先用 KB-001 的文字推导出期望值，再去比服务的输出。
标了「已知缺陷」的用例当前是红的。
"""

from __future__ import annotations

import sqlite3

import pytest

from review_support import MINI_PRODUCTS, MINI_STORES, make_pos_db, service_client

from kbqa.cleaning import build_clean_db, parse_amount, parse_date, parse_qty


# ---------------------------------------------------------------------------
# §2 规范化
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-06-01", (2026, 6, 1)),
        ("2026/6/1", (2026, 6, 1)),
        ("2026-6-1", (2026, 6, 1)),
        ("25-07-2026", (2026, 7, 25)),   # 日在前
        ("07-06-2026", (2026, 6, 7)),    # 日在前，KB-001 §2.2 的例子
        (" 2026-06-01 ", (2026, 6, 1)),
    ],
)
def test_date_accepts_three_formats(raw, expected):
    assert parse_date(raw) == __import__("datetime").date(*expected)


@pytest.mark.parametrize(
    "raw", ["2026-13-01", "2026-02-30", "20260601", "2026.06.01", "25/07/2026", "", None, "abc"]
)
def test_date_rejects_everything_else(raw):
    assert parse_date(raw) is None


@pytest.mark.parametrize(
    "raw,cents",
    [
        ("38.00", 3800),
        ("¥38.00", 3800),
        ("￥38.00", 3800),
        ("¥ 38.00", 3800),
        (" ¥38.00 ", 3800),
        ("38", 3800),
        ("38.0", 3800),
        ("-38.00", -3800),
        ("¥-38.00", -3800),
    ],
)
def test_amount_normalisation(raw, cents):
    assert parse_amount(raw) == (cents, "ok")


def test_amount_empty_is_dropped_not_filled():
    """KB-001 §3.2：空金额直接剔除，不回填。"""
    for raw in ("", "   ", None):
        assert parse_amount(raw) == (None, "empty")


def test_amount_negative_with_currency_in_front():
    """已知缺陷：退款行写成 -¥38.00 时被当成无法解析的金额剔除。
    KB-001 §2.3 要求「带符号的行是可恢复的，必须保留」。"""
    assert parse_amount("-¥38.00") == (-3800, "ok")


def test_amount_with_thousands_separator():
    """已知缺陷：带千分位的金额被整行剔除。"""
    assert parse_amount("1,234.00") == (123400, "ok")


def test_fullwidth_digits_are_normalised():
    """已知缺陷：全角数字（３８.００）被整行剔除。
    分词器已经做 NFKC 归一，清洗层没有做。"""
    assert parse_amount("３８.００") == (3800, "ok")
    assert parse_qty("２") == 2


@pytest.mark.parametrize("raw,expected", [("1", 1), ("2.0", 2), (" 3 ", 3), ("3.", 3), ("-1", -1), ("0", 0)])
def test_qty_integer_parsing(raw, expected):
    assert parse_qty(raw) == expected


@pytest.mark.parametrize("raw", ["2.5", "abc", "", None, "1e2"])
def test_qty_rejects_non_integers(raw):
    assert parse_qty(raw) is None


# ---------------------------------------------------------------------------
# §3 剔除
# ---------------------------------------------------------------------------


def _clean(tmp_path, sales, stores=MINI_STORES, products=MINI_PRODUCTS):
    db = make_pos_db(tmp_path / "pos.db", stores, products, sales)
    report = build_clean_db(db, tmp_path / "clean.db")
    con = sqlite3.connect(tmp_path / "clean.db")
    rows = con.execute(
        "SELECT order_id, date, store_id, product_id, qty, amount_cents, payment, is_refund"
        " FROM sales_clean ORDER BY order_id, date, product_id"
    ).fetchall()
    con.close()
    return report, rows


def test_removal_reasons_are_counted_in_order(tmp_path):
    """同时违反多条规则时只记第一条，剔除加保留等于原始行数。"""
    sales = [
        ("o1", "2026-06-01", "S01", "P01", 1, "10.00", "卡"),   # 保留
        ("o2", "2026-13-01", "S99", "P99", 0, "", "卡"),          # 日期先挂
        ("o3", "2026-06-01", "S99", "P99", 0, "", "卡"),          # 金额为空
        ("o4", "2026-06-01", "S99", "P99", 0, "10.00", "卡"),     # 数量为 0
        ("o5", "2026-06-01", "S99", "P01", 1, "10.00", "卡"),     # 脏门店
        ("o6", "2026-06-01", "S01", "P99", 1, "10.00", "卡"),     # 脏商品
        ("o1", "2026-06-01", "S01", "P01", 1, "10.00", "卡"),     # 重复行
    ]
    report, rows = _clean(tmp_path, sales)
    assert report.raw_rows == 7
    assert report.kept_rows == 1
    assert report.removed["1_unparseable_date"] == 1
    assert report.removed["2_empty_amount"] == 1
    assert report.removed["3_qty_le_zero"] == 1
    assert report.removed["4_store_not_in_stores"] == 1
    assert report.removed["5_product_not_in_products"] == 1
    assert report.removed["6_duplicate_row"] == 1
    assert report.kept_rows + sum(report.removed.values()) == report.raw_rows


@pytest.mark.parametrize(
    "changed",
    [
        {"order_id": "o2"},
        {"date": "2026-06-02"},
        {"store_id": "S02"},
        {"product_id": "P02"},
        {"qty": 2},
        {"amount": "11.00"},
        {"payment": "现金"},
    ],
)
def test_duplicate_needs_all_seven_columns_equal(tmp_path, changed):
    """KB-001 §3.6：只有七个字段规范化后完全一致才算重复行。"""
    base = {"order_id": "o1", "date": "2026-06-01", "store_id": "S01",
            "product_id": "P01", "qty": 1, "amount": "10.00", "payment": "卡"}
    other = dict(base)
    other.update(changed)
    report, rows = _clean(tmp_path, [tuple(base.values()), tuple(other.values())])
    assert report.kept_rows == 2, changed
    assert report.removed["6_duplicate_row"] == 0, changed


def test_equivalent_formats_count_as_duplicate(tmp_path):
    """同一笔写成 ¥38.00 / 38.0 / s01 / 2026/6/1 仍然是重复行。"""
    sales = [
        ("o1", "2026-06-01", "S01", "P01", 1, "38.00", "卡"),
        ("o1", "2026/6/1", " s01 ", "p01", "1.0", "¥38.0", "卡"),
    ]
    report, rows = _clean(tmp_path, sales)
    assert report.kept_rows == 1
    assert report.removed["6_duplicate_row"] == 1


def test_multi_line_order_is_kept_but_counted_once(tmp_path):
    """KB-001 §3.6 与 §4：同一订单的不同商品必须保留，订单数仍算 1 单。"""
    sales = [
        ("o1", "2026-06-01", "S01", "P01", 1, "10.00", "卡"),
        ("o1", "2026-06-01", "S01", "P02", 2, "20.00", "卡"),
    ]
    report, rows = _clean(tmp_path, sales)
    assert report.kept_rows == 2
    with service_client(tmp_path, tmp_path, tmp_path / "var") as http:
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-01"}
        ).json()
    assert body["orders"] == 1
    assert body["qty"] == 3
    assert body["net_revenue"] == pytest.approx(30.0)
    assert body["aov"] == pytest.approx(30.0)


def test_refund_belongs_to_its_own_date(tmp_path):
    """KB-001 §4：退款行按退款当天归属，不回溯到原单日期。"""
    sales = [
        ("o1", "2026-06-01", "S01", "P01", 1, "100.00", "卡"),
        ("o1", "2026-07-15", "S01", "P01", 1, "-40.00", "卡"),
    ]
    report, rows = _clean(tmp_path, sales)
    with service_client(tmp_path, tmp_path, tmp_path / "var") as http:
        june = http.get(
            "/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-30"}
        ).json()
        july = http.get(
            "/api/metrics/summary", params={"start": "2026-07-01", "end": "2026-07-31"}
        ).json()
    assert june["net_revenue"] == pytest.approx(100.0)
    assert june["refund_amount"] == 0
    assert july["net_revenue"] == pytest.approx(-40.0)
    assert july["refund_amount"] == pytest.approx(40.0)
    assert july["orders"] == 0
    assert july["aov"] is None


def test_aov_rounds_half_up(tmp_path):
    """KB-001 §4：四舍五入保留 2 位，不是银行家舍入。"""
    # 2 单，净额 2.005 元 → 1.0025 → 1.00；这里构造 5.005/2 = 2.5025 → 2.50
    sales = [
        ("o1", "2026-06-01", "S01", "P01", 1, "5.01", "卡"),
        ("o2", "2026-06-01", "S01", "P01", 1, "5.00", "卡"),
    ]
    report, rows = _clean(tmp_path, sales)
    with service_client(tmp_path, tmp_path, tmp_path / "var") as http:
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-01"}
        ).json()
    # 10.01 / 2 = 5.005 → 5.01（HALF_UP）；银行家舍入会得到 5.00
    assert body["aov"] == pytest.approx(5.01)


def test_zero_amount_rows_do_not_count_as_orders(tmp_path):
    """KB-001 §4：销售行是 amount > 0。零金额行既不算订单也不算销量。"""
    sales = [
        ("o1", "2026-06-01", "S01", "P01", 1, "10.00", "卡"),
        ("o2", "2026-06-01", "S01", "P01", 5, "0.00", "卡"),
    ]
    report, rows = _clean(tmp_path, sales)
    with service_client(tmp_path, tmp_path, tmp_path / "var") as http:
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-01"}
        ).json()
        health = http.get("/api/health").json()
    assert body["orders"] == 1
    assert body["qty"] == 1
    assert body["net_revenue"] == pytest.approx(10.0)
    # 契约：valid_sales_rows 是销售行 + 退款行，零金额行不算
    assert health["valid_sales_rows"] == 1


def test_qty_nets_refunds(tmp_path):
    sales = [
        ("o1", "2026-06-01", "S01", "P01", 5, "50.00", "卡"),
        ("o1", "2026-06-01", "S01", "P01", 2, "-20.00", "卡"),
    ]
    report, rows = _clean(tmp_path, sales)
    with service_client(tmp_path, tmp_path, tmp_path / "var") as http:
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-01"}
        ).json()
    assert body["qty"] == 3
    assert body["net_revenue"] == pytest.approx(30.0)
    assert body["refund_amount"] == pytest.approx(20.0)
    assert body["orders"] == 1


def test_sum_overflow_keeps_exact_value(tmp_path):
    """单行合法、合计超过 64 位时不能返回错误或截断。"""
    sales = [
        ("b%d" % i, "2026-06-01", "S01", "P01", 1, "90000000000000000.00", "卡")
        for i in range(4)
    ]
    report, rows = _clean(tmp_path, sales)
    assert report.kept_rows == 4
    with service_client(tmp_path, tmp_path, tmp_path / "var") as http:
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-01"}
        ).json()
    assert body["net_revenue"] == pytest.approx(3.6e17)
    assert body["orders"] == 4


# ---------------------------------------------------------------------------
# 维表
# ---------------------------------------------------------------------------


def test_duplicate_dimension_key_does_not_break_rebuild(tmp_path):
    """已知缺陷：维表出现完全重复的主键时，重建直接 IntegrityError，
    服务起不来。作业包说明数据「有重复」，维表同样可能重复。"""
    stores = [("S01", "甲", "店", "东"), ("S01", "甲（重复）", "店", "东")]
    sales = [("o1", "2026-06-01", "S01", "P01", 1, "10.00", "卡")]
    db = make_pos_db(tmp_path / "pos.db", stores, MINI_PRODUCTS, sales)
    report = build_clean_db(db, tmp_path / "clean.db")
    assert report.kept_rows == 1


def test_dimension_ids_are_normalised_in_clean_db(tmp_path):
    """已知缺陷：维表里的 ' s01 ' 原样写进清洗库，
    之后按编号关联门店名、做分店汇总都会对不上。"""
    stores = [(" s01 ", "甲", "店", "东")]
    sales = [("o1", "2026-06-01", "S01", "P01", 1, "10.00", "卡")]
    db = make_pos_db(tmp_path / "pos.db", stores, MINI_PRODUCTS, sales)
    build_clean_db(db, tmp_path / "clean.db")
    con = sqlite3.connect(tmp_path / "clean.db")
    ids = [row[0] for row in con.execute("SELECT store_id FROM stores")]
    con.close()
    assert ids == ["S01"]
