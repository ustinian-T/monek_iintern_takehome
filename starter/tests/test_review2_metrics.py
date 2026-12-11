"""第二轮复查用例 C：业务口径与清洗台账。

数字断言只落在 2026-09-01 ~ 2026-09-16 这段“稳定区间”上：
这段区间里没有会计写法金额、全角日期、全角门店编号这些待修的脏数据，
空订单号逐行计单会改变订单数和客单价，金额与销量保持不变。脏数据写法单独用一次性的小库来钉。
"""

from __future__ import annotations

import pytest

from review2_support import (  # noqa: F401  （fixture 必须显式导入）
    PRODUCTS,
    STORES,
    fresh_client,
    make_kb,
    make_pos_db,
    shop,
    shop_root,
)

STABLE = {"start": "2026-09-01", "end": "2026-09-16"}

MINI_KB = {
    "KB-501_口径手册.md": (
        "---\ndoc_id: KB-501\ntitle: 口径手册\ntype: 手册\nstatus: 现行\n"
        "effective_from: 2026-09-01\n---\n"
        "净营业额 = 销售行金额之和 + 退款行金额之和。\n"
        "有效订单数 = 销售行中不同 order_id 的个数。\n"
        "客单价 = 净营业额 ÷ 有效订单数，四舍五入保留 2 位小数。\n"
    )
}


def summary(env, **params):
    query = dict(STABLE)
    query.update(params)
    response = env["http"].get("/api/metrics/summary", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def daily(env, **params):
    query = dict(STABLE)
    query.update(params)
    response = env["http"].get("/api/metrics/daily", params=query)
    assert response.status_code == 200, response.text
    return response.json()["days"]


def build(tmp_path, sales, stores=None, products=None):
    """一次性的小 POS 库 + 最小知识库，返回 (http, 目录)。"""
    data = tmp_path / "data"
    make_pos_db(data / "pos.db", stores or STORES, products or PRODUCTS, sales)
    kb = make_kb(tmp_path / "kb", MINI_KB, attachment=False)
    var = tmp_path / "var"
    return fresh_client(data, kb, var), {"data": data, "kb": kb, "var": var}


# ---------------------------------------------------------------------------
# 稳定区间上的口径
# ---------------------------------------------------------------------------


def test_summary_numbers_on_the_stable_range(shop):
    body = summary(shop)
    assert body["net_revenue"] == 1546.02
    assert body["refund_amount"] == 26.0
    # 两行不同的匿名销售分别计单，同步更新 S11、P21 和跨日断言。
    assert body["orders"] == 10
    assert body["aov"] == 154.60
    assert body["qty"] == 19


@pytest.mark.parametrize(
    "store_id,net,refund,orders,aov,qty",
    [
        ("S11", 1424.0, 8.0, 6, 237.33, 9),
        ("S12", 62.0, 18.0, 2, 31.0, 3),
        ("S13", 60.02, 0.0, 3, 20.01, 7),
    ],
)
def test_summary_by_store(shop, store_id, net, refund, orders, aov, qty):
    body = summary(shop, store_id=store_id)
    assert (body["net_revenue"], body["refund_amount"]) == (net, refund)
    assert (body["orders"], body["aov"], body["qty"]) == (orders, aov, qty)


@pytest.mark.parametrize(
    "product_id,net,refund,orders,aov,qty",
    [
        ("P21", 1416.0, 0.0, 5, 283.2, 8),
        ("P22", 54.0, 18.0, 2, 27.0, 3),
        ("P23", 84.02, 0.0, 4, 21.01, 9),
        ("P24", -8.0, 8.0, 0, None, -1),
    ],
)
def test_summary_by_product(shop, product_id, net, refund, orders, aov, qty):
    body = summary(shop, product_id=product_id)
    assert (body["net_revenue"], body["refund_amount"]) == (net, refund)
    assert (body["orders"], body["aov"], body["qty"]) == (orders, aov, qty)


def test_product_with_only_refunds_has_no_aov(shop):
    """只有退款、没有销售的商品：订单数 0、客单价为空、销量为负。"""
    body = summary(shop, product_id="P24")
    assert body["orders"] == 0
    assert body["aov"] is None
    assert body["qty"] == -1
    assert body["net_revenue"] == -body["refund_amount"]


def test_store_without_sales_in_the_period_is_all_zero(shop):
    """S13 在 10 月整月没有销售：全 0、客单价为空，而不是报错或缺这一天。"""
    response = shop["http"].get(
        "/api/metrics/summary",
        params={"start": "2026-10-01", "end": "2026-10-31", "store_id": "S13"},
    )
    body = response.json()
    assert body["net_revenue"] == 0.0
    assert body["orders"] == 0
    assert body["aov"] is None


def test_refund_is_attributed_to_the_refund_date(shop):
    """退款行按退款当天归属，不挪回原单：09-10 那天是负数、订单数 0。"""
    days = {day["date"]: day for day in daily(shop, start="2026-09-10", end="2026-09-11")}
    assert days["2026-09-10"]["net_revenue"] == -18.0
    assert days["2026-09-10"]["orders"] == 0
    assert days["2026-09-10"]["aov"] is None
    assert days["2026-09-11"]["net_revenue"] == -8.0


def test_multi_product_order_counts_once(shop):
    """一张订单两个商品：两行都保留，订单数只算 1 单。"""
    days = {day["date"]: day for day in daily(shop, start="2026-09-01", end="2026-09-01")}
    assert days["2026-09-01"]["net_revenue"] == 70.0
    assert days["2026-09-01"]["orders"] == 1


def test_same_order_in_two_stores_counts_once(shop):
    """同一个订单号出现在两家店：按 order_id 去重，只算 1 单。"""
    body = summary(shop, start="2026-09-05", end="2026-09-05")
    assert body["net_revenue"] == 52.0
    assert body["orders"] == 1


def test_same_order_across_two_days_counts_once_in_the_summary(shop):
    """同一个订单号跨两天：区间内只算 1 单。"""
    body = summary(shop, start="2026-09-06", end="2026-09-07")
    assert body["orders"] == 1
    assert body["net_revenue"] == 24.0


def test_daily_orders_can_sum_to_more_than_the_summary(shop):
    """跨天订单会让 daily 的订单数之和大于 summary——这是定义使然，需要写进文档。

    09-06 与 09-07 各算 1 单（同一个 o-5），区间 summary 只算 1 单。
    """
    days = daily(shop, start="2026-09-05", end="2026-09-08")
    assert sum(day["orders"] for day in days) == 5
    assert summary(shop, start="2026-09-05", end="2026-09-08")["orders"] == 4
    assert round(sum(day["net_revenue"] for day in days), 2) == 154.0


def test_daily_covers_every_day_including_empty_ones(shop):
    days = daily(shop)
    assert len(days) == 16
    assert [day["date"] for day in days] == [
        "2026-09-%02d" % number for number in range(1, 17)
    ]
    empty = [day for day in days if day["date"] == "2026-09-04"][0]
    assert empty == {"date": "2026-09-04", "net_revenue": 0.0, "orders": 0, "aov": None}


def test_missing_order_ids_count_separately_after_dedup(shop):
    """同日两条不同的匿名销售各算一单，日表与汇总的客单价均为 39。"""
    period = dict(start="2026-09-08", end="2026-09-08")
    body = summary(shop, **period)
    assert body["net_revenue"] == 78.0
    assert body["orders"] == 2, body
    assert body["aov"] == 39.0
    assert daily(shop, **period) == [
        {"date": "2026-09-08", "net_revenue": 78.0, "orders": 2, "aov": 39.0}
    ]


def test_year_boundary_and_leap_day_are_covered(shop):
    days = shop["http"].get(
        "/api/metrics/daily", params={"start": "2028-02-27", "end": "2028-03-01"}
    ).json()["days"]
    assert [day["date"] for day in days] == [
        "2028-02-27",
        "2028-02-28",
        "2028-02-29",
        "2028-03-01",
    ]


def test_range_outside_the_data_is_all_zero(shop):
    response = shop["http"].get(
        "/api/metrics/summary", params={"start": "2026-12-28", "end": "2027-01-03"}
    )
    body = response.json()
    assert body["net_revenue"] == 0.0
    assert body["orders"] == 0
    assert body["aov"] is None


# ---------------------------------------------------------------------------
# 金额精度
# ---------------------------------------------------------------------------


def test_sub_cent_amounts_are_rounded_per_row(shop):
    """两条 0.005 各自四舍五入成 1 分，合计 2 分（逐行舍入 ≠ 先合计再舍入）。"""
    body = summary(shop, start="2026-09-15", end="2026-09-15")
    assert body["net_revenue"] == 0.02
    assert body["orders"] == 2
    assert body["aov"] == 0.01


def test_rounding_loss_is_reported(shop):
    """精度损失要在清洗台账里看得见：0.005 与 0.004 共 3 行被舍入。"""
    report = shop["http"].get("/api/health").json()["cleaning_report"]
    assert report["rounded_amounts"] == 3


def test_amount_rounded_to_zero_is_dropped_and_counted(shop):
    """0.004 舍入成 0.00 之后按零金额剔除，同时计入 rounded_amounts。"""
    report = shop["http"].get("/api/health").json()["cleaning_report"]
    assert report["removed"]["zero_amount"] == 1
    assert report["rounded_amounts"] == 3


def test_cleaning_report_is_self_consistent(shop):
    """台账自洽：原始行数 = 保留行数 + 各剔除原因之和（note 不算剔除原因）。"""
    report = shop["http"].get("/api/health").json()["cleaning_report"]
    removed = report["removed"]
    reasons = {
        key: value for key, value in removed.items() if not key.startswith("note_")
    }
    assert report["raw_rows"] == report["kept_rows"] + sum(reasons.values())
    assert report["kept_rows"] == report["kept_sales_rows"] + report["kept_refund_rows"]


# ---------------------------------------------------------------------------
# 脏数据写法（一次性小库，修与不修都不影响上面的期望值）
# ---------------------------------------------------------------------------


ACCOUNTING_SALES = [
    ("o-a1", "2026-09-01", "S11", "P21", 1, "26.00-", "微信"),
    ("o-a2", "2026-09-01", "S11", "P21", 1, "(26.00)", "微信"),
    ("o-a3", "2026-09-01", "S11", "P21", 1, "26.00元", "微信"),
    ("o-a4", "2026-09-01", "S11", "P21", 1, "- ¥26.00", "微信"),
]


def test_accounting_amount_notation_is_parsed(tmp_path):
    """尾置负号、括号负数、带“元”、负号与货币符号之间有空格，都应当能解析。

    现在这四种写法整行被剔除（计入 2_empty_amount 并在 note 里计数），
    而金额列是口径的源头，丢一行就是丢一笔钱。
    """
    client, _ = build(tmp_path, ACCOUNTING_SALES)
    with client as http:
        report = http.get("/api/health").json()["cleaning_report"]
        assert report["removed"]["note_unparseable_amount"] == 0, report["removed"]
        assert report["kept_rows"] == 4, report
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-09-01", "end": "2026-09-01"}
        ).json()
        # 26.00- 、(26.00) 、- ¥26.00 都是 -26，26.00元 是 +26
        assert body["net_revenue"] == -52.0
        assert body["refund_amount"] == 78.0


def test_unparseable_amount_is_not_reported_as_empty_amount(tmp_path):
    """金额写坏和金额为空是两种原因，台账里不能混在一起。

    用 “1¥2” 这种注定解析不了的写法，避免和会计写法是否修复互相干扰。
    """
    client, _ = build(
        tmp_path,
        [
            ("o-b1", "2026-09-01", "S11", "P21", 1, "", "微信"),
            ("o-b2", "2026-09-01", "S11", "P21", 1, "1¥2", "微信"),
        ],
    )
    with client as http:
        removed = http.get("/api/health").json()["cleaning_report"]["removed"]
        assert removed["note_unparseable_amount"] == 1
        assert removed["2_empty_amount"] == 2


def test_fullwidth_ids_are_normalised_like_amounts(tmp_path):
    """日期、金额、数量都做了全角归一，门店/商品编号没有，口径不一致。

    全角门店编号的行现在被当成脏外键剔除（4_store_not_in_stores），
    与“编号大小写、前后空格属于可恢复写法”的精神相悖。
    """
    client, _ = build(
        tmp_path,
        [
            ("o-c1", "2026-09-01", "Ｓ１１", "P21", 1, "26.00", "微信"),
            ("o-c2", "2026-09-01", "S11", "Ｐ２１", 1, "26.00", "微信"),
            ("o-c3", "2026-09-01", "S11", "P21", 1, "26.00", "微信"),
        ],
    )
    with client as http:
        report = http.get("/api/health").json()["cleaning_report"]
        assert report["removed"]["4_store_not_in_stores"] == 0, report["removed"]
        assert report["removed"]["5_product_not_in_products"] == 0, report["removed"]
        assert report["kept_rows"] == 3


def test_negative_qty_refund_row_is_dropped(tmp_path):
    """退款行把数量写成负数时整行被剔除，退款金额会少算。

    KB-001 §3.3 明确 qty<=0 剔除，而 §4 的“销量 = 销售行 qty − 退款行 qty”
    又暗示退款行数量为正——两种数据形状只有一种能算对。
    这里钉住现状（按 §3.3 剔除），提醒换库时确认退款行的数量写法。
    """
    client, _ = build(
        tmp_path,
        [
            ("o-d1", "2026-09-01", "S11", "P21", 2, "52.00", "微信"),
            ("o-d1", "2026-09-02", "S11", "P21", -1, "-26.00", "微信"),
            ("o-d2", "2026-09-01", "S11", "P21", 1, "26.00", "微信"),
            ("o-d2", "2026-09-02", "S11", "P21", 1, "-26.00", "微信"),
        ],
    )
    with client as http:
        report = http.get("/api/health").json()["cleaning_report"]
        assert report["removed"]["3_qty_le_zero"] == 1
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-09-01", "end": "2026-09-02"}
        ).json()
        assert body["refund_amount"] == 26.0


def test_dimension_conflict_keeps_the_first_row(tmp_path):
    """维表同编号内容冲突时保留首条，销售仍然归属到这家店。"""
    stores = [
        ("S11", "面线大王", "粉面", "城北"),
        ("S11", "面线大王旗舰店", "粉面", "城北"),
    ]
    client, _ = build(
        tmp_path,
        [("o-e1", "2026-09-01", "S11", "P21", 1, "26.00", "微信")],
        stores=stores,
    )
    with client as http:
        body = http.get(
            "/api/metrics/summary", params={"start": "2026-09-01", "end": "2026-09-01"}
        ).json()
        assert body["net_revenue"] == 26.0
        assert body["orders"] == 1


def test_dimension_row_with_empty_id_is_dropped(tmp_path):
    """维表里编号为空的行要跳过，引用它的销售行按脏外键剔除。"""
    stores = STORES + [("", "无名门店", "其他", "未知")]
    client, _ = build(
        tmp_path,
        [
            ("o-f1", "2026-09-01", "S11", "P21", 1, "26.00", "微信"),
            ("o-f2", "2026-09-01", "", "P21", 1, "26.00", "微信"),
        ],
        stores=stores,
    )
    with client as http:
        report = http.get("/api/health").json()["cleaning_report"]
        assert report["kept_rows"] == 1
        assert report["removed"]["4_store_not_in_stores"] == 1


def test_dimension_id_is_normalised_before_matching(tmp_path):
    """维表编号带空格、大小写不一致时，销售行仍然要能匹配上。"""
    stores = [(" s11 ", "面线大王", "粉面", "城北")]
    client, _ = build(
        tmp_path,
        [("o-g1", "2026-09-01", "S11", "P21", 1, "26.00", "微信")],
        stores=stores,
    )
    with client as http:
        report = http.get("/api/health").json()["cleaning_report"]
        assert report["kept_rows"] == 1, report["removed"]


# ---------------------------------------------------------------------------
# 区间上限
# ---------------------------------------------------------------------------


def test_daily_range_is_bounded(shop):
    """200 年的区间会返回 7 万多天、5MB 的响应体。

    官方评测客户端对单个响应体有 2MB 上限（eval/run_eval.py 的 MAX_BODY_BYTES），
    超过就按失败处理。接口应当对区间长度设上限（或直接 422），
    而不是把客户端撑爆。
    """
    response = shop["http"].get(
        "/api/metrics/daily", params={"start": "1900-01-01", "end": "2100-12-31"}
    )
    assert response.status_code == 422 or len(response.content) <= 2 * 1024 * 1024, (
        "响应体 %d 字节，超过评测客户端 2MB 上限" % len(response.content)
    )


def test_reasonable_range_is_not_rejected(shop):
    """回归保护：正常跨度（一整年）不能被上限误伤。"""
    response = shop["http"].get(
        "/api/metrics/daily", params={"start": "2026-01-01", "end": "2026-12-31"}
    )
    assert response.status_code == 200
    assert len(response.json()["days"]) == 365
