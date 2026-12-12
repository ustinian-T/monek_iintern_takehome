"""最终验收。区分制度效力、回顾性资料的所属期和实际发布日期。"""

import shutil
from datetime import date

import pytest
from kbqa.retriever import build_retriever
from review_support import REAL_DATA_DIR, REAL_KB_DIR, cached_client, make_kb
from test_policy_versions import TERMS, add_refund_version, check_version, retrieve


@pytest.fixture(scope="module")
def mixed_kb(tmp_path_factory):
    root = tmp_path_factory.mktemp("mixed-policies")
    kb = shutil.copytree(REAL_KB_DIR, root / "kb")
    add_refund_version(kb)
    make_kb(
        kb,
        {
            "KB-830.md": (
                "---\ntitle: 储值政策未来版\ntype: 政策\neffective_from: 2027-06-01\n---\n"
                "以前的会员储值政策充500送多少，送100元。"
            )
        },
    )
    return kb, root / "var"


def chat(http, question):
    response = http.post("/api/chat", json={"question": question})
    assert response.status_code == 200, response.text
    return response.json()


def test_feedback_summary_can_be_published_after_reporting_month(mixed_kb):
    # 原库和重编号库的片段证据检查曾在这条问法上同时失败。
    with cached_client(REAL_DATA_DIR, *mixed_kb) as http:
        hits = retrieve(http, "想看七月客人的意见汇总，应该查哪份资料？")
        assert any(h["doc_id"] == "KB-060" and not h["padded"] and h["score"] > 0 for h in hits)


@pytest.mark.parametrize("kind", ["参考资料", "月报", "周报"])
def test_only_published_retrospectives_for_that_period_are_eligible(tmp_path, kind):
    # 同一批文件中包含未发布汇总、其他月份的报告、正式制度和有版本链的资料。
    def doc(title, category, published, extra=""):
        return (
            f"---\ntitle: {title}\ntype: {category}\neffective_from: {published}\n"
            f"{extra}---\n冷链周转箱问题汇总，顾客意见见附件。"
        )

    title = "2029 年 3 月冷链周转箱问题汇总"
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-801.md": doc(title, kind, "2029-04-02"),
            "KB-802.md": doc(title, kind, "2029-07-15"),
            "KB-803.md": doc(title, "制度", "2029-04-02"),
            "KB-804.md": doc(title.replace("3 月", "4 月"), kind, "2029-05-01"),
            "KB-805.md": doc(title, kind, "2029-04-02", "superseded_by: KB-806\n"),
            "KB-806.md": doc(title, kind, "2029-05-01"),
        },
    )
    engine = build_retriever(kb, tmp_path / "index.json", date(2029, 6, 1))
    hits = engine.search("2029年三月冷链周转箱问题汇总", top_k=10)
    assert {hit.doc_id for hit in hits.ranked} == {"KB-801"}


def test_historical_language_cannot_authorize_future_versions(mixed_kb):
    question = "以前的会员储值政策充500送多少"
    with cached_client(REAL_DATA_DIR, *mixed_kb) as http:
        rows = retrieve(http, question)
        real = {hit["doc_id"] for hit in rows if not hit["padded"]}
        assert "KB-010" in real and "KB-830" not in real
        body = chat(http, question)
        assert "KB-830" not in body["answer"]
        assert TERMS["KB-010"] in body["answer"]


def test_historical_answer_distinguishes_successor_from_current(mixed_kb):
    # 第一版的直接后继也已废止。历史说明若指向现行制度，必须走到生效的第三版。
    with cached_client(REAL_DATA_DIR, *mixed_kb) as http:
        body = chat(http, "以前的退款政策，买完几天内凭小票可以申请退款")
        assert TERMS["KB-012"] in body["answer"]
        assert "现行规定见 KB-071" in body["answer"]
        assert "现行规定见 KB-013" not in body["answer"]


def test_days_are_not_a_count_of_refund_cases(mixed_kb):
    # “几天”需要时长，不能用同篇的每月笔数阈值回答。
    with cached_client(REAL_DATA_DIR, *mixed_kb) as http:
        body = chat(http, "以前的外卖退款政策是几天")
        assert TERMS["KB-012"] in body["answer"], body


@pytest.mark.parametrize(
    "metadata,expected",
    [
        ("effective_from: 2030-03-01", "KB-770"),
        ("effective_from: 2030-03-02", None),
        ("effective_from: 2030-03-01\nstores: [S02]", None),
        ("effective_from: 2030-03-01\nsuperseded_by: KB-771", None),
        ("effective_from: 2030-03-01\nsuperseded_by: KB-779", None),
        ("status: 现行", None),
    ],
)
def test_successor_note_requires_verifiable_cutover(tmp_path, metadata, expected):
    # 后继文档存在也不足以证明它今天在本店适用，特别要防止循环引用。
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-771.md": (
                "---\neffective_from: 2029-01-01\nsuperseded_by: KB-770\n---\n寄存规定。"
            ),
            "KB-770.md": f"---\n{metadata}\n---\n寄存规则修订。",
        },
    )
    engine = build_retriever(kb, tmp_path / "index.json", date(2030, 3, 1))
    assert engine.current_successor("KB-771", "S01") == expected


@pytest.mark.parametrize(
    "question,expected",
    [
        ("2026年5月的时候外卖订单的退款期限是多久", "KB-012"),
        ("2026年6月初外卖订单多久内可以退款", "KB-012"),
        ("6月15日前外卖订单多久内可以退款", "KB-012"),
        ("6月15日外卖订单多久内可以退款", "KB-013"),
        ("今年7月的时候外卖订单多久内可以退款", "KB-013"),
        ("现在外卖订单多久内可以退款", "KB-071"),
        ("2026年6月的时候充500送多少", "KB-010"),
        ("今年7月之前充500送多少", "KB-010"),
        ("2026年6月30日充500送多少", "KB-010"),
        ("今年7月1日充500送多少", "KB-011"),
    ],
)
def test_chat_and_retrieval_agree_on_clause(mixed_kb, question, expected):
    # 一句单项制度问题应只引用支持该条款的文件，排除碰巧同日的活动及调价通知。
    with cached_client(REAL_DATA_DIR, *mixed_kb) as http:
        check_version(retrieve(http, question), expected)
        body = chat(http, question)
        assert [c["doc_id"] for c in body["citations"]] == [expected], body["answer"]
        assert TERMS[expected] in body["citations"][0]["quote"]
