"""复核运算范围及引用。数据来自复查方，期望直接根据账本与制度原文给出。"""

from datetime import date
import pytest
from kbqa.timeparse import parse_time
from review3_support import client


def ask(client, q, session=None):
    r = client.post("/api/chat", json={"question": q, "session_id": session})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(
    "q,want",
    [
        ("所有门店10月的销量", ["26 件", "17 件", "14 件"]),
        ("所有门店10月牛肉拌面的销量", ["14 件", "0 件"]),
        ("所有门店9月的退款金额", ["退款金额", "0.00 元"]),
        ("哪家门店10月退款金额最高", ["S33", "18.00 元"]),
        ("哪家店销量最高", ["S32", "130 件"]),
        (
            "各家店9月和10月的销量",
            ["9 月", "10 月", "S31", "S32", "S33", "S34", "26 件", "15 件", "14 件"],
        ),
        (
            "每家店9月和10月的净营业额",
            ["9 月", "10 月", "522.00", "696.00", "846.00", "1128.00"],
        ),
        ("蜀香小馆10月比9月增长了多少", ["174.00", "33.33%"]),
        ("蜀香小馆9月到11月一共卖了多少", ["42 件"]),
        ("蜀香小馆9月与11月净营业额哪个高", ["11 月", "高", "348.00"]),
        ("蜀香小馆9月和10月一共的净营业额", ["1218.00"]),
    ],
)
def test_ops(client, q, want):
    body = ask(client, q)
    assert body["data_evidence"] and all(w in body["answer"] for w in want), body


@pytest.mark.parametrize(
    "word,net",
    [(w, "2088.00") for w in ("前三个月", "近三个月", "最近三个月", "过去三个月")]
    + [("前两个月", "1566.00"), ("第三季度", "1044.00"), ("三季度", "1044.00")],
)
def test_time_scope(client, word, net):
    b = ask(client, f"蜀香小馆{word}的净营业额")
    assert net in b["answer"], b


@pytest.mark.parametrize(
    "word,expected",
    [
        (
            "第三季度和10月",
            [("2026-07-01", "2026-09-30"), ("2026-10-01", "2026-10-31")],
        ),
        ("9月和第三季度", [("2026-07-01", "2026-09-30"), ("2026-09-01", "2026-09-30")]),
        ("近三个月", [("2025-10-01", "2025-12-31")]),
    ],
)
def test_calendar(word, expected):
    assert parse_time(word, date(2026, 1, 18)).windows == expected


@pytest.mark.parametrize(
    "q,ids,words",
    [
        ("蜀香小馆几点盘点", ["KB-309"], ["22:30"]),
        ("蜀香小馆和潮汕牛肉档几点盘点", ["KB-309"], ["22:30", "21:30"]),
        ("四家店分别几点盘点", ["KB-309"], ["22:30", "23:00", "23:30", "21:30"]),
        ("蜀香小馆和北方面坊的营业时间", ["KB-308"], ["蜀香小馆", "北方面坊"]),
        (
            "桂花酸梅汤和山楂乌梅饮的保质期分别是多久",
            ["KB-305", "KB-306"],
            ["9 天", "21 天"],
        ),
        ("牛肉拌面和牛肉粿条的赔付分别是多少", ["KB-303", "KB-304"], ["150", "3,600"]),
    ],
)
def test_docs(client, q, ids, words):
    b = ask(client, q)
    assert set(ids) == {c["doc_id"] for c in b["citations"]}, b
    assert all(w in b["answer"] for w in words), b
    if "盘点" in q:
        assert all(any(w in c["quote"] for c in b["citations"]) for w in words), b


@pytest.mark.parametrize(
    "q",
    [
        "江南点心铺的小笼包保质期是多久",
        "小笼包的保质期是多久",
        "鲜肉小笼能放多久",
        "江南点心铺的保质期是多久",
    ],
)
def test_missing_fact(client, q):
    b = ask(client, q)
    assert b["answer_type"] in ("refusal", "clarify") and not b["citations"], b


def test_ambiguous_beef(client):
    b = ask(client, "牛肉的赔付是多少")
    assert b["answer_type"] == "clarify" and all(
        x in b["answer"] for x in ("牛肉拌面", "牛肉粿条")
    ), b


@pytest.mark.parametrize(
    "follow,store,product,net",
    [
        ("全部商品呢", "S32", None, 1128),
        ("只看所有商品呢", "S32", None, 1128),
        ("不限定门店呢", None, "P32", 960),
        ("所有门店呢", None, "P32", 960),
    ],
)
def test_clear_filter(client, follow, store, product, net):
    first = "江南点心铺10月鲜肉小笼的净营业额"
    ask(client, first, follow)
    b = ask(client, follow, follow)
    ev = b["data_evidence"][0]
    assert (
        ev["params"].get("store_id") == store
        and ev["params"].get("product_id") == product
    ), b
    assert ev["result"].get("net_revenue") == net, b


def test_change_rank_metric(client):
    for q, needle in [
        ("9月哪家门店净营业额最高", "净营业额"),
        ("那销量呢", "26 件"),
        ("10月呢", "26 件"),
        ("那退款金额呢", "18.00 元"),
    ]:
        b = ask(client, q, "rank")
        assert needle in b["answer"], b


def test_follow_up_replaces_fact_and_persists_it(client):
    for q, doc in [
        ("桂花酸梅汤的保质期是多久", "KB-305"),
        ("那乌梅饮呢", "KB-306"),
        ("那牛肉拌面的赔付呢", "KB-304"),
        ("那粿条呢", "KB-303"),
        ("那小笼包呢", "KB-302"),
    ]:
        b = ask(client, q, "switch-fact")
        assert {c["doc_id"] for c in b["citations"]} == {doc}, b


def test_cleared_scope_survives_next_follow_up(client):
    for q in ("蜀香小馆9月红油抄手的销量", "所有门店呢", "只看所有商品呢", "那10月呢"):
        b = ask(client, q, "clear-twice")
    (ev,) = b["data_evidence"]
    assert ev["tool"] == "query_metrics" and ev["result"]["qty"] == 71, b


def test_order_and_ties_use_requested_metric(client):
    for q, field, ids, values in [
        ("所有门店10月的销量", "qty", ["S32", "S34", "S31", "S33"], [26, 17, 14, 14]),
        (
            "各门店10月的退款金额",
            "refund_amount",
            ["S33", "S31", "S32", "S34"],
            [18, 0, 0, 0],
        ),
    ]:
        b = ask(client, q)
        rows = b["data_evidence"][0]["result"]["stores"]
        assert [r["store_id"] for r in rows] == ids and [
            r[field] for r in rows
        ] == values, b
        assert [b["answer"].rfind(i) for i in ids] == sorted(
            b["answer"].rfind(i) for i in ids
        ), b


def test_missing_second_product_is_named(client):
    b = ask(client, "桂花酸梅汤和红油抄手的保质期分别是多久")
    assert {c["doc_id"] for c in b["citations"]} == {"KB-305"}, b
    assert "9 天" in b["answer"] and "红油抄手：未找到" in b["answer"], b


@pytest.mark.parametrize(
    "q", ["蜀香小馆第五季度和10月的销量", "蜀香小馆最近几个月的销量"]
)
def test_unresolved_period_asks_for_clarification(client, q):
    b = ask(client, q)
    assert b["answer_type"] == "clarify" and not b["data_evidence"], b


def test_reversed_comparison_uses_spoken_baseline(client):
    b = ask(client, "蜀香小馆9月比10月减少了多少")
    assert "-25.00%" in b["answer"] and "174.00" in b["answer"], b


def test_recorded_tools_are_replayable(client):
    from kbqa.server import service

    for q in ("哪家门店10月退款金额最高", "蜀香小馆9月和11月一共的净营业额"):
        b = ask(client, q)
        for event in b["data_evidence"]:
            assert service().run_tool(event["tool"], event["params"]) == event["result"]
        if "一共" in q:
            assert "1392.00" in b["answer"], b
