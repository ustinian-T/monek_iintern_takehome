"""第五轮覆盖同一查询的日历、交易、引用、工具参数及会话语义。"""

from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

import pytest

from kbqa.server import service
from kbqa.timeparse import parse_time
from review2_support import fresh_client, make_kb, make_pos_db
from review_support import real, real_root  # noqa: F401 - pytest fixtures
from review5_support import KB, PRODUCTS, SALES, STORES


@contextmanager
def open_shop(root, docs=KB, sales=SALES):
    make_pos_db(root / "data/pos.db", STORES, PRODUCTS, sales)
    make_kb(root / "kb", docs, attachment=False)
    with fresh_client(root / "data", root / "kb", root / "var", "2026-10-14") as client:
        yield client


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    with open_shop(tmp_path_factory.mktemp("shop5")) as client:
        yield client


def ask(client, question, session=None):
    r = client.post("/api/chat", json={"question": question, "session_id": session})
    assert r.status_code == 200, r.text
    b = r.json()
    assert "这次回答失败" not in b["answer"], b
    for e in b["data_evidence"]:
        assert service().run_tool(e["tool"], e["params"]) == e["result"], e
    return b


@pytest.mark.parametrize(
    "expr,start,end",
    [
        ("昨天", "10-13", "10-13"),
        ("前天", "10-12", "10-12"),
        ("昨日", "10-13", "10-13"),
        ("本周", "10-12", "10-18"),
        ("上周", "10-05", "10-11"),
        ("本周一", "10-12", "10-12"),
        ("这星期二", "10-13", "10-13"),
        ("上周日", "10-11", "10-11"),
        ("2026-10", "10-01", "10-31"),
        ("2026/10", "10-01", "10-31"),
        ("2026-10-13", "10-13", "10-13"),
    ],
)
@pytest.mark.parametrize("sid", ["S51", "S52", "S53", "S54"])
def test_period_against_ledger(shop, expr, start, end, sid):
    start, end = "2026-" + start, "2026-" + end
    b = ask(shop, f"{sid} {expr}的销量")
    (e,) = b["data_evidence"]
    assert (e["params"]["start"], e["params"]["end"], e["params"]["store_id"]) == (
        start,
        end,
        sid,
    ), b
    rows = [r for r in SALES if start <= r[1] <= end and r[2] == sid]
    qty = sum((-r[4] if Decimal(r[5]) < 0 else r[4]) for r in rows)
    assert e["result"]["qty"] == qty and f"{qty} 件" in b["answer"], b
    assert e["result"]["net_revenue"] == sum(Decimal(r[5]) for r in rows)


@pytest.mark.parametrize(
    "base", [date(2024, 2, 29), date(2025, 1, 1), date(2026, 12, 31), date(2027, 1, 3)]
)
def test_weekday_all_offsets(base):
    monday = base - timedelta(days=base.weekday())
    for shift, prefix in [(-1, "上周"), (0, "本周"), (1, "下周")]:
        for offset, suffix in enumerate("一二三四五六日"):
            day = (monday + timedelta(days=shift * 7 + offset)).isoformat()
            assert parse_time(prefix + suffix, base).windows == [(day, day)]
    for expr, shift in [("昨天", -1), ("前天", -2)]:
        day = (base + timedelta(days=shift)).isoformat()
        assert parse_time(expr, base).windows == [(day, day)]


@pytest.mark.parametrize("expr", ["2026-00", "2026/13", "本周八", "2026-10和2026-13"])
def test_invalid_calendar_never_queries_all(shop, expr):
    b = ask(shop, "澄川食堂" + expr + "营业额")
    assert b["answer_type"] == "clarify" and not b["data_evidence"], b


@pytest.mark.parametrize(
    "store,code,expected",
    [
        ("澄川食堂", "S51", ["20.00"]),
        ("杉林咖啡", "S52", ["25.00"]),
        ("", None, ["20.00", "25.00"]),
    ],
)
def test_price_compares_real_observations(shop, store, code, expected):
    b = ask(shop, store + "青柠冷萃现在卖多少钱")
    (e,) = b["data_evidence"]
    assert (
        e["params"].get("store_id") == code
        and e["result"]["latest_date"] == "2026-10-14"
    ), b
    assert all(x + " 元" in b["answer"] for x in expected + ["22.00"]), b
    assert "与通知一致" not in b["answer"] and "不同" in b["answer"], b
    assert {c["doc_id"] for c in b["citations"]} == {"KB-504"}


def test_historical_prices_keep_all_counts(shop):
    b = ask(shop, "澄川食堂青柠冷萃10月1日至10月2日卖多少钱")
    assert all(v + " 元（1 行" in b["answer"] for v in ["18.00", "20.00"]), b
    assert "S52" not in b["answer"]


def test_no_observations_in_named_store(shop):
    b = ask(shop, "榕港冰室青柠冷萃现在卖多少钱")
    assert b["data_evidence"][0]["result"]["rows"] == 0 and "22.00 元" in b["answer"]
    assert "25.00" not in b["answer"] and "没有" in b["answer"], b


def test_price_agrees_or_splits_latest_day(tmp_path):
    extra = [("posted", "2026-10-14", "S53", "P51", 2, "44", "现金")]
    extra += [("second", "2026-10-14", "S51", "P51", 1, "21", "微信")]
    with open_shop(tmp_path, sales=SALES + extra) as http:
        a = ask(http, "S53青柠冷萃现在卖多少钱")
        assert "与通知一致" in a["answer"], a
        b = ask(http, "S51青柠冷萃现在卖多少钱")
        assert (
            "20.00 元" in b["answer"]
            and "21.00 元" in b["answer"]
            and "不同" in b["answer"]
        ), b


@pytest.mark.parametrize(
    "q",
    [
        "澄川食堂10月目标达标了吗",
        "10月目标达标了吗",
        "澄川食堂和杉林咖啡10月目标达标了吗",
    ],
)
def test_target_scope_requires_proof(shop, q):
    b = ask(shop, q)
    assert (
        b["answer_type"] == "clarify"
        and not b["citations"]
        and "未达标" not in b["answer"]
    ), b
    if "杉林" in q:
        assert all(s in b["answer"] for s in ("澄川食堂", "杉林咖啡")), b


def test_each_product_uses_its_own_target(shop):
    b = ask(shop, "青柠冷萃和柚香冷萃10月目标分别达标了吗")
    assert {c["doc_id"] for c in b["citations"]} == {"KB-506", "KB-507"}, b
    assert {e["params"]["product_id"] for e in b["data_evidence"]} == {"P51", "P52"}
    assert all(
        s in b["answer"] for s in ("100 件", "15 件", "500", "66", "柚香冷萃")
    ), b


def test_store_targets_with_different_units(tmp_path):
    docs = {
        **KB,
        "KB-511_门店目标.md": "澄川食堂每月目标为 12 单。\n杉林咖啡每月目标为 100.50 元。",
    }
    with open_shop(tmp_path, docs) as http:
        b = ask(http, "澄川食堂和杉林咖啡10月目标分别达标了吗")
        assert {c["doc_id"] for c in b["citations"]} == {"KB-511"}, b
        assert (
            "6 单" in b["answer"]
            and "100.50 元" in b["answer"]
            and "129.00 元" in b["answer"]
        ), b
        a = ask(http, "10月目标达标了吗")
        assert a["answer_type"] == "clarify" and not a["citations"]


def test_missing_product_target_does_not_borrow_sibling(shop):
    b = ask(shop, "青柠冷萃和芝士蛋糕10月目标达标了吗")
    assert {c["doc_id"] for c in b["citations"]} == {"KB-506"}, b
    assert "芝士蛋糕" in b["answer"] and "无法判断" in b["answer"], b


def test_anomaly_cites_only_affected_store(shop):
    b = ask(shop, "澄川食堂和杉林咖啡10月5日分别为什么没有营业额")
    assert {c["doc_id"] for c in b["citations"]} == {"KB-508"}, b
    ev = [e for e in b["data_evidence"] if e["params"].get("start") == "2026-10-05"]
    assert {e["params"]["store_id"] for e in ev} == {"S51", "S52"} and all(
        e["result"]["net_revenue"] == 0 for e in ev
    )
    s52 = b["answer"].split("杉林咖啡", 1)[1]
    assert "故障" not in s52 and "不能给出原因" in s52, b


def test_unrelated_dated_notice_is_not_a_cause(shop):
    b = ask(shop, "榕港冰室10月1日为什么没有营业额")
    assert not b["citations"] and "不能给出原因" in b["answer"], b


@pytest.mark.parametrize("q", ["10月营业额调整了多少", "10月净营业额调整了多少"])
def test_change_without_baseline_asks_for_one(shop, q):
    b = ask(shop, q)
    assert (
        b["answer_type"] == "clarify"
        and not b["data_evidence"]
        and "比较" in b["answer"]
    ), b


@pytest.mark.parametrize(
    "q,first",
    [
        ("10月营业额相较9月调整了多少", "09"),
        ("9月营业额相较10月调整了多少", "10"),
        ("10月净营业额比9月调整了多少", "09"),
    ],
)
def test_change_uses_stated_baseline(shop, q, first):
    b = ask(shop, q)
    (e,) = b["data_evidence"]
    assert (
        e["tool"] == "compare_periods"
        and e["params"]["start_a"] == "2026-" + first + "-01"
    ), b


@pytest.mark.parametrize(
    "q",
    [
        "请调整10月营业额数据",
        "请把10月营业额调整为100元",
        "10月营业额调整了多少，然后请修改订单",
    ],
)
def test_explicit_write_still_refused(shop, q):
    b = ask(shop, q)
    assert b["answer_type"] == "refusal" and not b["data_evidence"], b


@pytest.mark.parametrize(
    "question,doc,terms",
    [
        ("牛肉poke现在卖多少钱", "KB-025", ["45.00", "42.00"]),
        ("冷萃乌龙茶首月目标达标了吗", "KB-028", ["900 杯"]),
        ("S02 6月18日牛肉poke目标达标了吗", "KB-023", ["120 份"]),
        ("S03 6月9日为什么没有营业额", "KB-020", ["S03", "0.00 元"]),
    ],
)
def test_original_corpus_hybrid(real, question, doc, terms):
    b = ask(real["http"], question)
    assert doc in {c["doc_id"] for c in b["citations"]} and all(
        t in b["answer"] for t in terms
    ), b


def test_store_cannot_claim_chain_launch_target(real):
    b = ask(real["http"], "S01冷萃乌龙茶首月目标达标了吗")
    assert b["answer_type"] == "clarify" and not b["citations"], b


@pytest.mark.parametrize("word", ["昨天", "前天", "本周一", "上周日", "2026-10"])
def test_period_followup(shop, word):
    session = "period-" + word
    ask(shop, "澄川食堂9月青柠冷萃销量", session)
    b = ask(shop, "那" + word + "呢", session)
    (e,) = b["data_evidence"]
    assert e["params"]["store_id"] == "S51" and e["params"]["product_id"] == "P51"
    assert (e["params"]["start"], e["params"]["end"]) == parse_time(
        word, date(2026, 10, 14)
    ).window


def test_target_conflicts_and_future_price(tmp_path):
    docs = {
        **KB,
        "KB-511_另行目标.md": "青柠冷萃每月目标为 200 件。",
        "KB-512_未来价格.md": "---\neffective_from: 2026-11-01\n---\n青柠冷萃售价调整为 39 元。",
    }
    with open_shop(tmp_path, docs) as http:
        a = ask(http, "10月青柠冷萃目标达标了吗")
        assert a["answer_type"] == "clarify" and not a["citations"], a
        b = ask(http, "青柠冷萃现在售价")
        assert {c["doc_id"] for c in b["citations"]} == {"KB-504"}, b


def test_settlement_in_cents_and_no_cross_product_notice(tmp_path):
    sales = SALES + [("fraction", "2026-10-14", "S53", "P56", 2, "20.01", "现金")]
    with open_shop(tmp_path, sales=sales) as http:
        b = ask(http, "S53柚香气泡水现在卖多少钱")
        assert not b["citations"] and "10.01 元" in b["answer"], b


def test_multi_entity_and_two_dates(shop):
    b = ask(shop, "澄川食堂和杉林咖啡的青柠冷萃在10月1日和10月2日卖多少钱")
    assert {
        (e["params"]["store_id"], e["params"]["start"]) for e in b["data_evidence"]
    } == {(s, d) for s in ("S51", "S52") for d in ("2026-10-01", "2026-10-02")}, b


@pytest.mark.parametrize("sid", [None] + [s[0] for s in STORES])
@pytest.mark.parametrize("pid", [p[0] for p in PRODUCTS])
def test_every_pricescope_against_raw_sales(shop, sid, pid):
    # 用原账本独立筛选有效正交易；门店、商品或退款方向只要漏一个就会改变结果。
    rows = [
        r
        for r in SALES
        if r[3] == pid and (not sid or r[2] == sid) and Decimal(r[5]) > 0
    ]
    b = ask(shop, f"{sid or ''} {pid} 现在卖多少钱")
    (e,) = b["data_evidence"]
    assert (e["params"]["store_id"], e["params"]["product_id"]) == (sid, pid)
    day = max((r[1] for r in rows), default=None)
    prices = {float(Decimal(r[5]) / r[4]) for r in rows if r[1] == day}
    assert (
        e["result"]["rows"] == len(rows) and set(e["result"]["latest_prices"]) == prices
    ), b
    assert all(f"{price:.2f} 元" in b["answer"] for price in prices)
    assert {c["doc_id"] for c in b["citations"]} == (
        {"KB-504"} if pid == "P51" else set()
    ), b


def test_one_notice_two_causes(tmp_path):
    docs = {
        **KB,
        "KB-511_两店通知.md": "---\neffective_from: 2026-10-07\ntitle: 两店停业通知\n---\n"
        "澄川食堂因供水故障于 10 月 7 日停业。\n杉林咖啡因冷柜故障于 10 月 7 日停业。",
    }
    with open_shop(tmp_path, docs) as http:
        b = ask(http, "S51和S52在10月7日分别为什么没有营业额")
        assert {c["doc_id"] for c in b["citations"]} == {"KB-511"}, b
        assert any(
            "供水" in c["quote"] and "冷柜" not in c["quote"] for c in b["citations"]
        )
        assert any(
            "冷柜" in c["quote"] and "供水" not in c["quote"] for c in b["citations"]
        )


def test_zero_claim_checked_before_citing(tmp_path):
    extra = [("actually-open", "2026-10-05", "S51", "P51", 2, "40", "微信")]
    with open_shop(tmp_path, sales=SALES + extra) as http:
        b = ask(http, "澄川食堂10月5日为什么没有营业额")
        assert (
            "40.00 元" in b["answer"]
            and not b["citations"]
            and b["answer_type"] == "data"
        ), b


def test_month_specific_target_is_not_carried_forward(tmp_path):
    docs = {
        "KB-511_目标.md": "---\ntitle: 青柠冷萃九月目标\neffective_from: 2026-08-01\n---\n青柠冷萃9月目标为 80 杯。"
    }
    with open_shop(tmp_path, docs) as http:
        for month, kind in [(9, "hybrid"), (10, "clarify")]:
            b = ask(http, f"青柠冷萃{month}月达标了吗")
            assert b["answer_type"] == kind, b


def test_one_day_offer_expires(tmp_path):
    docs = {
        "KB-511_限时.md": "---\ntitle: 青柠冷萃促销\neffective_from: 2026-10-01\n---\n青柠冷萃活动价 12 元，仅限当天。"
    }
    with open_shop(tmp_path, docs) as http:
        a = ask(http, "青柠冷萃10月1日卖多少钱")
        b = ask(http, "青柠冷萃现在卖多少钱")
        assert (
            a["citations"] and not b["citations"] and "12.00 元" not in b["answer"]
        ), b


@pytest.mark.parametrize("expr", ["昨天和今天", "上周日和今天", "前天至昨天"])
def test_combined_days(expr):
    d = date(2026, 10, 14)
    windows = parse_time(expr, d).windows
    expected = {
        "昨天和今天": [("2026-10-13", "2026-10-13"), ("2026-10-14", "2026-10-14")],
        "上周日和今天": [("2026-10-11", "2026-10-11"), ("2026-10-14", "2026-10-14")],
        "前天至昨天": [("2026-10-12", "2026-10-13")],
    }
    assert windows == expected[expr]


@pytest.mark.parametrize("period", ["2026-10-123", "10月第六周", "10月第0周"])
def test_malformed_or_nonexistent_week(shop, period):
    b = ask(shop, "S51 " + period + "的销量")
    assert b["answer_type"] == "clarify" and not b["data_evidence"], b


def test_each_store_target_not_chain_total(tmp_path):
    docs = {"KB-511_目标.md": "---\ntitle: 本月经营目标\n---\n每家店每月目标为 10 单。"}
    with open_shop(tmp_path, docs) as http:
        a = ask(http, "10月目标达标了吗")
        assert a["answer_type"] == "clarify" and not a["citations"], a
        b = ask(http, "S51和S52在10月目标达标了吗")
        assert "6 单" in b["answer"] and "3 单" in b["answer"], b


def test_quantity_adjustment_is_not_a_price(tmp_path):
    docs = {"KB-513_运营目标.md": "青柠冷萃销量目标调整为 100 件。"}
    with open_shop(tmp_path, docs) as http:
        b = ask(http, "杉林咖啡青柠冷萃现在卖多少钱")
        assert (
            not b["citations"]
            and "100.00 元" not in b["answer"]
            and "25.00 元" in b["answer"]
        ), b


def test_target_uses_no_transactions_after_business_date(tmp_path):
    extra = [("future-sale", "2026-10-25", "S51", "P51", 200, "4000", "微信")]
    with open_shop(tmp_path, sales=SALES + extra) as http:
        b = ask(http, "青柠冷萃10月目标达标了吗")
        (e,) = b["data_evidence"]
        assert e["params"]["end"] == "2026-10-14" and e["result"]["qty"] == 15, b
