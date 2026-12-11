"""第四轮独立 POS、知识库及真实 HTTP 入口回归。"""

import pytest

from review2_support import fresh_client, make_kb, make_pos_db

STORES = [
    ("S41", "星河面馆", "粉面", "东区"),
    ("S42", "云雾茶社", "茶饮", "西区"),
    ("S43", "炭火食堂", "烧烤", "南区"),
    ("S44", "海港粥铺", "粥品", "北区"),
    ("S45", "果木烘焙", "烘焙", "中区"),
]
PRODUCTS = [
    ("P41", "香菇鸡丝面", "粉面", 1.0),
    ("P42", "松露牛肉面", "粉面", 200.0),
    ("P43", "香菇鸡丝粥", "粥品", 3.0),
    ("P44", "桂花乌龙", "茶饮", 20.0),
    ("P45", "乌龙桂花饮", "茶饮", 10.0),
    ("P46", "炭烤鸡腿", "烧烤", 20.0),
]
# 每月基础行；月份系数 1..5 对应 1..5 月。
BASE = [
    ("a", "S41", "P41", 100, 100),
    ("b", "S41", "P42", 2, 400),
    ("c", "S42", "P41", 50, 50),
    ("d", "S42", "P42", 1, 200),
    ("e", "S43", "P43", 30, 90),
    ("f", "S43", "P44", 4, 80),
    ("g", "S44", "P45", 10, 100),
    ("h", "S44", "P46", 6, 120),
]
SALES = []
for month in range(1, 6):
    k = month
    for oid, store, product, qty, amount in BASE:
        SALES.append(
            (
                f"new-{oid}-{month}",
                f"2026-{month:02d}-0{(ord(oid) - ord('a')) % 8 + 1}",
                store,
                product,
                qty,
                f"{amount * k:.2f}",
                "微信",
            )
        )
# 退款与边界行。
SALES += [
    ("refund-a", "2026-04-15", "S42", "P42", 1, "-200.00", "微信"),
    ("refund-b", "2026-05-15", "S44", "P45", 1, "-20.00", "微信"),
    # 匿名行：应各算一单。
    ("", "2026-05-03", "S45", "P44", 2, "40.00", "现金"),
    ("", "2026-05-04", "S45", "P44", 3, "60.00", "现金"),
    # 会计格式与全角字段。
    ("acct-a", "2026-05-05", "S41", "P41", 1, "(1.00)", "现金"),
    ("acct-b", "2026-05-06", "S41", "P41", 1, "1.00-", "现金"),
    ("acct-c", "２０２６-０５-０７", "Ｓ４１", "P41", "２", "２．００", "现金"),
    # 脏外键/非正数量，应剔除。
    ("bad-store", "2026-05-08", "S99", "P41", 1, "99.00", "现金"),
    ("bad-product", "2026-05-08", "S41", "P99", 1, "99.00", "现金"),
    ("bad-qty", "2026-05-08", "S41", "P41", 0, "99.00", "现金"),
]

KB = {
    "KB-401_鸡丝面赔付.md": "---\ndoc_id: KB-401\ntitle: 香菇鸡丝面赔付标准\ntype: 规范\nstatus: 现行\neffective_from: 2026-01-01\n---\n香菇鸡丝面短装时每箱赔付 11 元。\n",
    "KB-402_松露面赔付.md": "---\ndoc_id: KB-402\ntitle: 松露牛肉面赔付标准\ntype: 规范\nstatus: 现行\neffective_from: 2026-01-01\n---\n松露牛肉面短装时每箱赔付 88 元。\n",
    "KB-403_鸡丝粥赔付.md": "---\ndoc_id: KB-403\ntitle: 香菇鸡丝粥赔付标准\ntype: 规范\nstatus: 现行\neffective_from: 2026-01-01\n---\n香菇鸡丝粥短装时每箱赔付 22 元。\n",
    "KB-404_桂花乌龙.md": "---\ndoc_id: KB-404\ntitle: 桂花乌龙说明\ntype: 规范\nstatus: 现行\neffective_from: 2026-01-01\n---\n桂花乌龙保质期为 12 天。\n",
    "KB-405_乌龙桂花饮.md": "---\ndoc_id: KB-405\ntitle: 乌龙桂花饮说明\ntype: 规范\nstatus: 现行\neffective_from: 2026-01-01\n---\n乌龙桂花饮保质期为 30 天。\n",
    "KB-406_别名.md": "---\ndoc_id: KB-406\ntitle: 别名词典\ntype: 参考表\n---\n| 数据库写法 | 别名 |\n|---|---|\n| 香菇鸡丝面 | 鸡丝面 |\n| 松露牛肉面 | 松露面 |\n| 香菇鸡丝粥 | 鸡丝粥 |\n| 桂花乌龙 | 桂花茶 |\n| 乌龙桂花饮 | 乌龙饮 |\n| 星河面馆 | 星河 |\n| 云雾茶社 | 云雾 |\n",
    "KB-407_营业时间.html": "<html><body><table><tr><th>门店编号</th><th>门店</th><th>营业时间</th></tr><tr><td>S41</td><td>星河面馆</td><td>08:00-20:00</td></tr><tr><td>S42</td><td>云雾茶社</td><td>09:00-21:00</td></tr><tr><td>S43</td><td>炭火食堂</td><td>11:00-23:00</td></tr><tr><td>S44</td><td>海港粥铺</td><td>06:00-14:00</td></tr><tr><td>S45</td><td>果木烘焙</td><td>07:00-19:00</td></tr></table></body></html>",
    "KB-408_盘点.md": "---\ndoc_id: KB-408\ntitle: 门店盘点时间\ntype: 规范\nstatus: 现行\neffective_from: 2026-01-01\n---\n| 门店 | 盘点时间 |\n|---|---|\n| 星河面馆 | 20:30 |\n| 云雾茶社 | 21:30 |\n| 炭火食堂 | 23:30 |\n| 海港粥铺 | 14:30 |\n| 果木烘焙 | 19:30 |\n",
    "KB-409_星河专属.md": "---\ndoc_id: KB-409\ntitle: 星河面馆盘点补充\ntype: 规范\nstatus: 现行\nstores: [S41]\neffective_from: 2026-01-01\n---\n星河面馆每周一盘点半成品。\n",
    "KB-410_无门店.md": "---\ndoc_id: KB-410\ntitle: 无门店适用说明\ntype: 规范\nstatus: 现行\nstores: []\neffective_from: 2026-01-01\n---\n本规定不适用于任何门店，中央厨房每日测温。\n",
    "KB-411_历史.md": "---\ndoc_id: KB-411\ntitle: 历史盘点规则\ntype: 规范\nstatus: 历史\neffective_from: 2025-01-01\n---\n历史门店盘点时间为 18:00。\n",
    "KB-412_旧赔付.md": "---\ndoc_id: KB-412\ntitle: 香菇鸡丝面旧赔付\ntype: 规范\nstatus: 已废止\neffective_from: 2025-01-01\nsuperseded_by: KB-401\n---\n香菇鸡丝面短装时每箱赔付 5 元。\n",
    "KB-413_断链.md": "---\ndoc_id: KB-413\ntitle: 断链包装规则\ntype: 规范\nstatus: 现行\neffective_from: 2026-01-01\nsuperseded_by: KB-999\n---\n热汤必须使用双层防漏碗。\n",
}


@pytest.fixture(scope="module")
def http(tmp_path_factory):
    root = tmp_path_factory.mktemp("fourth")
    make_pos_db(root / "data/pos.db", STORES, PRODUCTS, SALES)
    make_kb(root / "kb", KB, attachment=False)
    with fresh_client(root / "data", root / "kb", root / "var", "2026-06-15") as client:
        yield client


def ask(http, q, session=None):
    r = http.post("/api/chat", json={"question": q, "session_id": session})
    r.raise_for_status()
    return r.json()


@pytest.mark.parametrize(
    "label,metric,winner,value",
    [
        ("销量", "qty", "P41", 150),
        ("退款金额", "refund_amount", "P42", 200),
        ("订单数", "orders", "P41", 2),
        ("客单价", "aov", "P42", 1100),
    ],
)
def test_product_rank(http, label, metric, winner, value):
    b = ask(http, "4月哪个商品" + label + "最高")
    ev = b["data_evidence"][0]
    row = ev["result"]["products"][0]
    assert (ev["params"].get("metric"), row["product_id"], row[metric]) == (
        metric,
        winner,
        value,
    ), b
    assert label in b["answer"] and str(value) in b["answer"]


@pytest.mark.parametrize("name", ["品类", "门店品类"])
def test_category_reverse(tmp_path, name):
    sales = SALES + [("reverse", "2026-04-09", "S45", "P44", 500, "5.00", "现金")]
    make_pos_db(tmp_path / "data/pos.db", STORES, PRODUCTS, sales)
    make_kb(tmp_path / "kb", KB, attachment=False)
    with fresh_client(
        tmp_path / "data", tmp_path / "kb", tmp_path / "var", "2026-06-15"
    ) as client:
        b = ask(client, "4月哪个" + name + "销量最高")
    e = b["data_evidence"][0]
    assert (
        e["tool"] == "by_store_category"
        and e["result"]["categories"][0]["category"] == "烘焙"
    ), b
    assert "500 件" in b["answer"]


@pytest.mark.parametrize(
    "q,tokens",
    [
        (
            "星河面馆和云雾茶社3月和4月的净营业额对比",
            ["1500.00", "2000.00", "750.00", "800.00"],
        ),
        (
            "香菇鸡丝面和松露牛肉面3月和4月的销量对比",
            ["松露牛肉面", "3 件", "2 件", "150 件"],
        ),
        ("星河面馆和云雾茶社4月合计净营业额", ["合计", "2800.00"]),
        ("星河面馆3月、4月、5月净营业额趋势", ["1500.00", "2000.00", "2500.00"]),
        ("星河面馆和云雾茶社4月销量谁高", ["星河面馆", "更高", "102 件", "50 件"]),
        ("星河面馆最近13个月的净营业额", ["2025-05-01", "2026-05-31"]),
    ],
)
def test_combined_numbers(http, q, tokens):
    b = ask(http, q)
    assert all(t in b["answer"] for t in tokens), b


@pytest.mark.parametrize(
    "period",
    [
        "2026年2月30日",
        "2026年4月31日",
        "2026年5月32日",
        "5月0日",
        "2026年13月",
        "2026年0月",
        "4月和6月31日",
        "2026-02-29",
        "5月1日至32日",
    ],
)
def test_invalid_period(http, period):
    b = ask(http, "星河面馆" + period + "净营业额")
    assert b["answer_type"] == "clarify" and not b["data_evidence"], b


@pytest.mark.parametrize(
    "q,missing,available",
    [
        ("5月和6月净营业额对比", "6 月", "2500.00"),
        ("今年和去年净营业额对比", "2025", "7500.00"),
    ],
)
def test_unknown_baseline(http, q, missing, available):
    b = ask(http, "星河面馆" + q)
    assert all(t in b["answer"] for t in (missing, available, "无法比较")), b
    assert "%" not in b["answer"] and all(
        e["tool"] != "compare_periods" for e in b["data_evidence"]
    )


@pytest.mark.parametrize("expr", ["最近30天", "过去7天"])
def test_rolling_days(http, expr):
    b = ask(http, "星河面馆" + expr + "净营业额")
    assert b["answer_type"] == "refusal" and not b["data_evidence"], b


def test_missing_payment(http):
    b = ask(http, "星河面馆5月松露牛肉面的现金支付占比")
    ev = b["data_evidence"][0]
    assert (
        ev["params"].get("product_id") == "P42" and ev["result"]["total_orders"] == 1
    ), b
    assert "现金 0 单" in b["answer"] and "0.00%" in b["answer"]


@pytest.mark.parametrize(
    "question,tool,metric",
    [
        ("支付方式", "payment_mix", None),
        ("每天销量", "daily_metrics", "qty"),
        ("每日退款金额", "daily_metrics", "refund_amount"),
    ],
)
def test_detail_scopes(http, question, tool, metric):
    b = ask(http, "星河面馆和云雾茶社4月" + question)
    ev = b["data_evidence"]
    assert [(e["tool"], e["params"]["store_id"]) for e in ev] == [
        (tool, "S41"),
        (tool, "S42"),
    ], b
    if metric:
        assert question[2:] in b["answer"]
        day = next(d for d in ev[1]["result"]["days"] if d["date"].endswith("-15"))
        assert day[metric] == (-1 if metric == "qty" else 200)


@pytest.mark.parametrize(
    "q,store,item",
    [
        ("全部产品呢", "S41", None),
        ("所有产品呢", "S41", None),
        ("取消商品限制呢", "S41", None),
        ("不区分商品呢", "S41", None),
        ("取消门店限制呢", None, "P41"),
        ("不看门店呢", None, "P41"),
        ("不分门店呢", None, "P41"),
    ],
)
def test_remove_one_filter(http, q, store, item):
    ask(http, "星河面馆4月香菇鸡丝面的销量", q)
    b = ask(http, q, q)
    params = b["data_evidence"][0]["params"]
    assert (params.get("store_id"), params.get("product_id"), params["start"]) == (
        store,
        item,
        "2026-04-01",
    ), b


@pytest.mark.parametrize(
    "period,expected",
    [
        ("2024年2月29日", [("2024-02-29", "2024-02-29")]),
        ("最近30天", [("2026-05-17", "2026-06-15")]),
        ("过去七天", [("2026-06-09", "2026-06-15")]),
        ("2025年12月到2026年2月", [("2025-12-01", "2026-02-28")]),
        (
            "2025年12月和2026年2月",
            [("2025-12-01", "2025-12-31"), ("2026-02-01", "2026-02-28")],
        ),
        ("2026年4月1日至4月9日", [("2026-04-01", "2026-04-09")]),
        ("2026-03-01至2026-04-06", [("2026-03-01", "2026-04-06")]),
    ],
)
def test_calendar_windows(period, expected):
    from datetime import date
    from kbqa.timeparse import parse_time

    spec = parse_time(period, date(2026, 6, 15))
    assert not spec.unresolved and spec.windows == expected


@pytest.mark.parametrize(
    "expr", ["三十二日", "十三月", "最近零天", "过去三周", "2026-04-31至2026-05-05"]
)
def test_unsupported_calendar_qualifier(http, expr):
    response = ask(http, "星河面馆" + expr + "净营业额")
    assert response["answer_type"] == "clarify" and not response["data_evidence"], (
        response
    )


def test_within_period_zero_can_be_compared(http):
    response = ask(http, "S45的4月和5月净营业额对比")
    delta = response["data_evidence"][0]["result"]["delta"]["net_revenue"]
    assert (
        delta == {"direction": "涨", "delta": 100, "pct": None}
        and "基期为零" in response["answer"]
    )


def test_tied_products_all_named(http):
    response = ask(http, "4月哪个商品订单数最多")
    assert response["data_evidence"][0]["result"]["winners"] == [
        "香菇鸡丝面",
        "松露牛肉面",
    ]


def test_invalid_day_followup(http):
    ask(http, "星河面馆4月销量", "invalid-day")
    response = ask(http, "那31号呢", "invalid-day")
    assert response["answer_type"] == "clarify" and not response["data_evidence"], (
        response
    )


def test_joint_orders_count_distinct_once(tmp_path):
    # 三条明细共享一个正订单，另有一条退款。合计与品类客单价要从明细重算。
    stores = [(sid, name, "面食", district) for sid, name, _, district in STORES[:2]]
    sales = [
        ("same", "2026-04-01", "S41", "P41", 1, "50", "现金"),
        ("same", "2026-04-02", "S42", "P42", 2, "80", "微信"),
        ("same", "2026-05-01", "S42", "P41", 1, "40", "现金"),
        ("refund", "2026-05-01", "S41", "P42", 1, "-20", "微信"),
    ]
    make_pos_db(tmp_path / "data/pos.db", stores, PRODUCTS, sales)
    make_kb(tmp_path / "kb", KB, attachment=False)
    with fresh_client(
        tmp_path / "data", tmp_path / "kb", tmp_path / "var", "2026-06-15"
    ) as client:
        b = ask(client, "S41和S42的P41和P42在4月和5月合计客单价")
        row = b["data_evidence"][0]["result"]
        assert (row["orders"], row["aov"], row["qty"]) == (1, 150, 3), b
        b = ask(client, "4月哪个门店品类客单价最高")
        row = b["data_evidence"][0]["result"]["categories"][0]
        assert (row["orders"], row["aov"]) == (1, 130), b


@pytest.mark.parametrize(
    "q",
    [
        "S41和S42的4月合计订单数",
        "4月哪个品类销量最高",
        "4月哪个商品退款金额最高",
        "S41和S42的4月每日销量",
        "S41和S42的4月P42支付方式",
        "S41的5月比4月净营业额高多少",
    ],
)
def test_fourth_tools_replay(http, q):
    from kbqa.server import service

    b = ask(http, q)
    assert b["data_evidence"], b
    for ev in b["data_evidence"]:
        assert service().run_tool(ev["tool"], ev["params"]) == ev["result"], ev


def test_tool_rejects_invalid_or_uncovered_comparison(http):
    from kbqa.server import service

    ask(http, "星河面馆4月销量")
    for end_b in ("2026-06-30", "2026-06-31"):
        result = service().run_tool(
            "compare_periods",
            {
                "start_a": "2026-05-01",
                "end_a": "2026-05-31",
                "start_b": "2026-06-01",
                "end_b": end_b,
            },
        )
        assert "error" in result and "delta" not in result
