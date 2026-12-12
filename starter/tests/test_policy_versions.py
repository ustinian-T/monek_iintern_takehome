"""第二轮。通过公开检索入口核对当时有效的条款，同时检查被淘汰的版本。"""

import shutil
from datetime import date

import pytest
from kbqa.retriever import build_retriever
from review_support import (
    REAL_DATA_DIR,
    REAL_KB_DIR,
    cached_client,
    make_kb,
    service_client,
)


def add_refund_version(kb):
    """只改临时副本。第三版故意沿用问句措辞，检验词面优势能否越过生效日。"""
    previous = next(kb.rglob("KB-013_*.md"))
    body = previous.read_text(encoding="utf-8")
    assert "status: 现行" in body
    previous.write_text(
        body.replace("status: 现行", "status: 已废止\nsuperseded_by: KB-071"),
        encoding="utf-8",
    )
    make_kb(
        previous.parent,
        {
            "KB-071_退款政策_v3.md": """---
doc_id: KB-071
title: 外卖订单退款政策 v3
status: 现行
effective_from: 2026-08-01
---
# 外卖订单退款政策
## 退款期限
外卖订单在送达后 12 小时内可以申请退款，超时不再受理。
"""
        },
    )


@pytest.fixture(scope="module")
def copies(tmp_path_factory):
    root = tmp_path_factory.mktemp("policy")
    original = shutil.copytree(REAL_KB_DIR, root / "original")
    extended = shutil.copytree(original, root / "extended")
    add_refund_version(extended)
    return {
        "original": (original, root / "var2"),
        "extended": (extended, root / "var3"),
    }


def retrieve(http, query, k=5):
    response = http.post("/api/retrieve", json={"query": query, "top_k": k})
    assert response.status_code == 200, response.text
    return response.json()["results"]


# 同时检查条款原文，避免只命中标题、积分兑换或零分补位。
TERMS = {
    "KB-012": "7 天内",
    "KB-013": "24 小时内",
    "KB-071": "12 小时内",
    "KB-010": "赠送 50 元",
    "KB-011": "赠送 60 元",
}
REFUNDS = {"KB-012", "KB-013", "KB-071"}
RECHARGE = {"KB-010", "KB-011"}
FEEDBACK = [
    ("original", "2026年5月的时候外卖订单的退款期限是多久", "KB-012"),
    ("original", "2026年6月的时候充500送多少", "KB-010"),
    ("extended", "今年7月的时候外卖订单多久内可以退款", "KB-013"),
]


def check_version(rows, expected):
    assert len(rows) == 5
    real = [r for r in rows if not r["padded"] and r["score"] > 0]
    chain = REFUNDS if expected in REFUNDS else RECHARGE
    assert {r["doc_id"] for r in real} & chain == {expected}, [
        r["chunk_id"] for r in rows
    ]
    assert any(
        r["doc_id"] == expected and TERMS[expected] in r["text"] for r in real
    ), rows


@pytest.mark.parametrize("library,query,expected", FEEDBACK)
def test_feedback_top_five(copies, library, query, expected):
    with cached_client(REAL_DATA_DIR, *copies[library]) as http:
        check_version(retrieve(http, query), expected)


@pytest.mark.parametrize(
    "when,expected",
    [
        ("2026年6月14日", "KB-012"),
        ("2026年6月15日", "KB-013"),
        ("2026年6月16日", "KB-013"),
        ("2026年6月", "KB-013"),  # 月中切换，单问整月沿用问答的月末口径。
        ("今年七月份", "KB-013"),
        ("7 月 31 日", "KB-013"),
        ("2026-08-01", "KB-071"),
        ("2026/08/02", "KB-071"),
        ("现在", "KB-071"),
        ("", "KB-071"),
    ],
)
def test_refund_switches(copies, when, expected):
    with cached_client(REAL_DATA_DIR, *copies["extended"]) as http:
        check_version(retrieve(http, when + "外卖订单多久内可以退款"), expected)


@pytest.mark.parametrize(
    "when,expected",
    [
        ("2026年6月30日", "KB-010"),
        ("2026 年 7 月 1 日", "KB-011"),
        ("七月二号", "KB-011"),
        ("2026-06", "KB-010"),
        ("今年六月", "KB-010"),
        ("现在", "KB-011"),
    ],
)
def test_recharge_switch(copies, when, expected):
    with cached_client(REAL_DATA_DIR, *copies["original"]) as http:
        check_version(retrieve(http, when + "充500送多少"), expected)


def test_rebuild_does_not_rewrite_july(tmp_path):
    # 同一路径先启动两版，再替换文件重启，防止只在空缓存下选对版本。
    kb = shutil.copytree(REAL_KB_DIR, tmp_path / "kb")
    paths = REAL_DATA_DIR, kb, tmp_path / "var"
    for current in ("KB-013", "KB-071"):
        if current == "KB-071":
            add_refund_version(kb)
        with service_client(*paths) as http:
            check_version(retrieve(http, "现在外卖订单多久内可以退款"), current)
            check_version(retrieve(http, FEEDBACK[2][1]), "KB-013")


@pytest.fixture(scope="module")
def deposits(tmp_path_factory):
    # 不同主题、乱序编号、跨年、闰日、未来版本，基准日也与随包数据不同。
    root = tmp_path_factory.mktemp("deposits")
    versions = [
        ("KB-842", "2027-11-17", "KB-805"),
        ("KB-805", "2028-02-29", "KB-833"),
        ("KB-833", "2028-04-09", "KB-812"),
        ("KB-812", "2028-05-01", None),
    ]
    files = {}
    for code, start, successor in versions:
        status = f"已废止\nsuperseded_by: {successor}" if successor else "现行"
        files[code + ".md"] = (
            f"---\ntitle: 周转箱押金规定\neffective_from: {start}\nstatus: {status}\n"
            "---\n退还周转箱时可以领回押金。\n"
        )
    kb = make_kb(root / "kb", files)
    return build_retriever(kb, root / "index.json", date(2028, 4, 20))


@pytest.mark.parametrize(
    "when,expected",
    [
        ("2027-11-16", None),
        ("2027-11-17", "KB-842"),
        ("去年十二月", "KB-842"),
        ("今年2月28日", "KB-842"),
        ("２０２８年２月２９日", "KB-805"),
        ("二月", "KB-805"),
        ("2028/03", "KB-805"),
        ("上个月", "KB-805"),
        ("2028年4月8日当时的规定", "KB-805"),
        ("2028年4月9日", "KB-833"),
        ("今年4月10日", "KB-833"),
        ("现在", "KB-833"),
        ("过去一个月", "KB-833"),
        ("充618元", "KB-833"),
        ("", "KB-833"),
    ],
)
def test_unrelated_chain(deposits, when, expected):
    result = deposits.search(when + "退还周转箱的押金", fill_from_index=True)
    # 全库仅四个片段。即使返回了所有编号，也只能有当时有效的一篇真命中。
    assert {h.doc_id for h in result.hits if not h.padded} == (
        {expected} if expected else set()
    )
    assert all((h.score == 0) == h.padded for h in result.hits)


def test_explicit_date_wins(deposits):
    # 规划器已确定时点，检索层不能按查询文本二次改写。
    result = deposits.search("今年4月周转箱押金", as_of=date(2027, 12, 10))
    assert [hit.doc_id for hit in result.ranked] == ["KB-842"]


def test_unlinked_future_policy_is_not_returned(tmp_path):
    # 独立制度也可能只有生效日而没有 superseded_by，不能因此提前入库。
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-901.md": (
                "---\ntitle: 独立退款制度\nstatus: 现行\n"
                "effective_from: 2026-01-01\n---\n独立退款制度七天内退款。"
            ),
            "KB-902.md": (
                "---\ntitle: 独立退款制度未来版\nstatus: 现行\n"
                "effective_from: 2027-01-01\n---\n独立退款制度二十四小时内退款。"
            ),
        },
    )
    retriever = build_retriever(kb, tmp_path / "index.json", date(2026, 9, 1))
    for query in ("2026年5月独立退款制度怎么退款", "现在独立退款制度怎么退款"):
        result = retriever.search(query, fill_from_index=True)
        assert {hit.doc_id for hit in result.ranked} == {"KB-901"}
        assert any(item["doc_id"] == "KB-902" for item in result.filtered)


def test_undated_older_rules_remain_searchable(deposits):
    result = deposits.search("以前的周转箱押金规定")
    assert {"KB-842", "KB-805"} <= {hit.doc_id for hit in result.ranked}


@pytest.mark.parametrize(
    "when", ["2028年2月30日", "2028年13月", "2月31日", "2月" * 1000]
)
def test_ambiguous_or_invalid_date_is_not_a_switch(deposits, when):
    # 检索接口没有澄清回合。无法确定唯一日期时，不能猜一个历史切换点。
    result = deposits.search(when + "周转箱押金")
    assert [hit.doc_id for hit in result.ranked] == ["KB-833"]


def test_date_is_still_evidence_for_unversioned_notices(tmp_path):
    # 日期有时就是检索线索。两篇同名临时通知应靠日期区分。
    kb = make_kb(
        tmp_path / "kb",
        {
            f"KB-{800 + day}.md": f"# 临时通知\n3月{day}日园区临时闭店，下午停止营业。"
            for day in (17, 18)
        },
    )
    retriever = build_retriever(kb, tmp_path / "index.json", date(2029, 4, 1))
    for day in (17, 18):
        result = retriever.search(f"3月{day}日园区临时闭店")
        assert result.ranked[0].doc_id == f"KB-{800 + day}"


@pytest.mark.parametrize(
    "query,expected",
    [
        ("2026年6月初外卖订单多久内可以退款", "KB-012"),
        ("2026年6月上旬外卖订单多久内可以退款", "KB-012"),
        ("2026年6月15日前外卖订单多久内可以退款", "KB-012"),
        ("今年7月之前充500送多少", "KB-010"),
        ("今年7月1日当天充500送多少", "KB-011"),
        ("今年8月之前外卖订单多久内可以退款", "KB-013"),
        ("2026年5月的外卖退单期限多久", "KB-012"),
        ("2026年7月1日的时候外卖多久能退", "KB-013"),
    ],
)
def test_switch_wording(copies, query, expected):
    with cached_client(REAL_DATA_DIR, *copies["extended"]) as http:
        check_version(retrieve(http, query), expected)


def test_explicit_as_of_with_historical_language(deposits):
    # 指定的时点优先于“当时的规定”触发的泛历史模式。
    result = deposits.search("周转箱押金当时的规定", as_of=date(2028, 3, 2))
    assert [hit.doc_id for hit in result.ranked] == ["KB-805"]


def test_exact_event_with_similarly_named_policy(tmp_path):
    # 在同一库里混入两版同名管理制度，查当天事件仍须保留月日这一识别线索。
    files = {
        f"KB-{800 + day}.md": f"# 临时通知\n3月{day}日园区临时闭店，下午停止营业。"
        for day in range(11, 19)
    }
    files["KB-901.md"] = (
        "---\neffective_from: 2027-01-01\nsuperseded_by: KB-902\n---\n园区临时闭店管理规定。"
    )
    files["KB-902.md"] = "---\neffective_from: 2028-01-01\n---\n园区临时闭店管理规定。"
    kb = make_kb(tmp_path / "kb", files)
    retriever = build_retriever(kb, tmp_path / "index.json", date(2029, 4, 1))
    for day in range(11, 19):
        result = retriever.search(f"3月{day}日园区临时闭店")
        assert result.ranked[0].doc_id == f"KB-{800 + day}"
