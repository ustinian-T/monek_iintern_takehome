"""复查用例 4：检索语义（版本、排序、补位、确定性）。

标了「已知缺陷」的用例当前是红的。
"""

from __future__ import annotations

import pytest

from review_support import (  # noqa: F401
    MINI_KB,
    MINI_PRODUCTS,
    MINI_STORES,
    make_kb,
    make_pos_db,
    mini,
    mini_root,
    mini_sales,
    service_client,
)


def _retrieve(http, query, top_k=5):
    response = http.post("/api/retrieve", json={"query": query, "top_k": top_k})
    assert response.status_code == 200, response.text
    return response.json()["results"]


def test_superseded_document_is_filtered_for_current_questions(mini):
    """KB-002 已被 KB-001 取代，问“现在”的口径时不应该拿到它。"""
    results = _retrieve(mini["http"], "净营业额怎么算，退款算不算进去")
    scored = [item for item in results if item["score"] > 0]
    assert scored, "应该有非零分的结果"
    assert all(item["doc_id"] != "KB-002" for item in scored), results


def test_time_words_do_not_promote_the_superseded_document(mini):
    """已知缺陷：问句里出现「过去 / 原来 / 以前」时，
    wants_historical 整体解除版本过滤并给已废止文档 2.4 倍加权，
    于是「过去一个月的净营业额怎么算」把 KB-002（旧口径）排到 KB-001（现行）前面。
    这类时间词在运营问句里非常常见（「过去一周」「过去一个月」）。"""
    for query in ("过去一个月的净营业额怎么算", "原来净营业额怎么算", "过去客单价是怎么算的"):
        results = _retrieve(mini["http"], query)
        assert results[0]["doc_id"] == "KB-001", (query, [r["doc_id"] for r in results])


def test_historical_question_still_returns_the_old_version(mini):
    """明确问旧版时，旧版必须能查到（不能因为过滤而答不出）。"""
    results = _retrieve(mini["http"], "旧版口径手册里营业额怎么算")
    assert any(item["doc_id"] == "KB-002" for item in results), results


def test_current_question_wins_over_old_version(mini):
    results = _retrieve(mini["http"], "现在的净营业额口径是什么")
    assert results[0]["doc_id"] == "KB-001"


def test_padding_only_when_there_is_no_match(mini):
    """没有命中时补位，补位分数为 0，且仍然要凑够 top_k。"""
    results = _retrieve(mini["http"], "zzzqqq", top_k=4)
    assert len(results) == 4
    assert all(item["score"] == 0 for item in results)


def test_prefix_is_stable_across_top_k(mini):
    """top_k 变大不能改变已经给出的前缀。"""
    for query in ("净营业额怎么算", "外卖订单多久内可以申请退款", "Salmon Poke 赔付"):
        full = [item["chunk_id"] for item in _retrieve(mini["http"], query, top_k=10)]
        for k in (1, 3, 5):
            part = [item["chunk_id"] for item in _retrieve(mini["http"], query, top_k=k)]
            assert part == full[:k], (query, k, part, full[:k])


def test_same_query_returns_same_results(mini):
    first = _retrieve(mini["http"], "退款政策")
    second = _retrieve(mini["http"], "退款政策")
    assert first == second


def test_alias_helps_cross_language_query(mini):
    """别名词典在位时，英文名要能查到中文文档。"""
    results = _retrieve(mini["http"], "Salmon Poke 的赔付金额")
    assert results[0]["doc_id"] == "KB-022", [item["doc_id"] for item in results]


def test_future_document_is_not_the_answer_for_now(tmp_path):
    """生效日期在今天的文档，不该作为「现在」的回答。"""
    data = tmp_path / "data"
    kb = tmp_path / "kb"
    make_pos_db(data / "pos.db", MINI_STORES, MINI_PRODUCTS, mini_sales())
    files = dict(MINI_KB)
    files["KB-900_未来通知.md"] = (
        "---\ntitle: 未来通知\nstatus: 现行\neffective_from: 2026-12-01\n---\n"
        "自 2026 年 12 月 1 日起，外卖订单退款时限改为 48 小时。\n"
    )
    make_kb(kb, files)
    with service_client(data, kb, tmp_path / "var") as http:
        results = _retrieve(http, "外卖订单多久内可以申请退款")
    assert results[0]["doc_id"] == "KB-013", (
        "未来的文档被当成了现在的规定：%s" % [item["doc_id"] for item in results]
    )


def test_score_is_zero_for_padded_and_positive_for_matched(mini):
    results = _retrieve(mini["http"], "外卖订单退款时限", top_k=5)
    matched = [item for item in results if item["score"] > 0]
    assert matched, results
    assert matched[0]["doc_id"] == "KB-013"


def test_results_never_repeat_a_chunk(mini):
    for query in ("退款", "净营业额", "Salmon Poke", "门店"):
        ids = [item["chunk_id"] for item in _retrieve(mini["http"], query, top_k=8)]
        assert len(ids) == len(set(ids)), (query, ids)


def test_retrieve_works_when_index_is_empty(tmp_path):
    """知识库是空目录时，四个接口都要能正常返回，而不是 500。"""
    data = tmp_path / "data"
    kb = tmp_path / "kb"
    kb.mkdir(parents=True)
    make_pos_db(data / "pos.db", MINI_STORES, MINI_PRODUCTS, mini_sales())
    with service_client(data, kb, tmp_path / "var") as http:
        health = http.get("/api/health").json()
        assert health["kb_docs"] == 0
        assert health["kb_chunks"] == 0
        results = http.post("/api/retrieve", json={"query": "退款", "top_k": 5}).json()["results"]
        assert results == []
        assert http.get("/api/metrics/summary", params={"start": "2026-06-01", "end": "2026-06-30"}).status_code == 200
