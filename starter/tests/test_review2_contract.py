"""第二轮复查用例 D：HTTP 契约边界、启动异常与知识库加载。

只覆盖第一轮没有覆盖到的角度：流式 daily、契约外的路径与方法、
启动期各类“目录/文件形状不对”的失败方式、以及换库时的加载边界。
"""

from __future__ import annotations

import json
import threading
from datetime import date

import pytest

from review2_support import (  # noqa: F401  （fixture 必须显式导入）
    fresh_client,
    make_kb,
    make_pos_db,
    shop,
    shop_root,
)
from kbqa import server

JSON = "application/json"


def is_json(response) -> bool:
    return response.headers.get("content-type", "").startswith(JSON)


# ---------------------------------------------------------------------------
# daily 的流式分支
# ---------------------------------------------------------------------------


def test_streamed_daily_is_valid_json(shop):
    """跨度 ≥366 天会走 StreamingResponse，拼出来的 JSON 必须仍然完整。"""
    response = shop["http"].get(
        "/api/metrics/daily", params={"start": "2026-01-01", "end": "2027-01-02"}
    )
    assert response.status_code == 200
    body = json.loads(response.content)  # 拼错会在这一步炸
    assert len(body["days"]) == 367
    assert body["days"][0]["date"] == "2026-01-01"
    assert body["days"][-1]["date"] == "2027-01-02"


def test_streamed_and_regular_daily_have_the_same_shape(shop):
    """365 天走常规序列化、367 天走流式，两种分支的字段必须一致。"""
    regular = shop["http"].get(
        "/api/metrics/daily", params={"start": "2026-01-01", "end": "2026-12-31"}
    ).json()["days"]
    streamed = json.loads(
        shop["http"].get(
            "/api/metrics/daily", params={"start": "2026-01-01", "end": "2027-01-02"}
        ).content
    )["days"]
    assert len(regular) == 365 and len(streamed) == 367
    assert set(regular[0]) == set(streamed[0]) == {"date", "net_revenue", "orders", "aov"}
    assert regular == streamed[:365]


def test_streamed_daily_keeps_the_filters(shop):
    """流式分支不能把 store_id / product_id 丢掉。"""
    body = json.loads(
        shop["http"].get(
            "/api/metrics/daily",
            params={
                "start": "2025-01-01",
                "end": "2026-01-02",
                "store_id": "S13",
                "product_id": "P23",
            },
        ).content
    )
    days = body["days"]
    assert len(days) == 367
    assert all(day["net_revenue"] == 0.0 for day in days)


# ---------------------------------------------------------------------------
# 参数校验
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {"start": "2026-09-01", "end": "2026-09-30", "store_id": ""},
        {"start": "2026-09-01", "end": "2026-09-30", "product_id": "   "},
        {"start": "2026-09-30", "end": "2026-09-01"},
        {"start": "20260901", "end": "2026-09-30"},
        {"start": "2026-09-01", "end": "2026-W36-1"},
        {"start": "2026-9-1", "end": "2026-09-30"},
        {"start": "", "end": "2026-09-30"},
    ],
)
def test_bad_filters_are_rejected_with_json(shop, params):
    response = shop["http"].get("/api/metrics/summary", params=params)
    assert response.status_code == 400, response.text
    assert is_json(response)
    assert "error" in response.json()


def test_duplicate_query_parameters_are_rejected(shop):
    """同一个参数给两次必须 400，否则不同客户端会算出不同的报表。"""
    response = shop["http"].get(
        "/api/metrics/summary?start=2026-09-01&end=2026-09-30&store_id=S11&store_id=S12"
    )
    assert response.status_code == 400
    assert "store_id" in response.json()["error"]


def test_unknown_store_id_returns_a_well_formed_zero_report(shop):
    """契约没规定未知门店的行为，但至少不能 500，也不能返回别的门店的数。"""
    response = shop["http"].get(
        "/api/metrics/summary",
        params={"start": "2026-09-01", "end": "2026-09-30", "store_id": "S99"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["net_revenue"] == 0.0
    assert body["orders"] == 0
    assert body["aov"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"query": "退货政策", "top_k": 0},
        {"query": "退货政策", "top_k": -1},
        {"query": "退货政策", "top_k": 2.5},
        {"query": "退货政策", "top_k": "3"},
        {"query": "退货政策", "top_k": None},
        {"query": "", "top_k": 3},
        {"query": "   ", "top_k": 3},
        {"query": None, "top_k": 3},
        {"query": ["退货政策"], "top_k": 3},
        {"query": "退\u0000款", "top_k": 3},
    ],
)
def test_retrieve_rejects_bad_bodies_with_json(shop, payload):
    response = shop["http"].post("/api/retrieve", json=payload)
    assert response.status_code == 422, response.text
    assert is_json(response)
    assert "detail" in response.json()


def test_retrieve_caps_top_k_at_the_index_size(shop):
    """top_k 远大于片段总数时按总数封顶，不报错也不重复。"""
    response = shop["http"].post("/api/retrieve", json={"query": "退货政策", "top_k": 10 ** 30})
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert 0 < len(results) <= shop["http"].get("/api/health").json()["kb_chunks"]
    assert len({hit["chunk_id"] for hit in results}) == len(results)


def test_retrieve_accepts_a_very_long_query(shop):
    """超长问句不能把服务打挂（没有长度上限，但也不能 500）。"""
    response = shop["http"].post("/api/retrieve", json={"query": "退" * 100000, "top_k": 3})
    assert response.status_code == 200, response.text[:200]
    assert len(response.json()["results"]) == 3


def test_duplicate_json_keys_take_the_last_value(shop):
    """重复键按后者解析（JSON 规范如此），但不能因此 500。"""
    response = shop["http"].post(
        "/api/retrieve",
        content=b'{"query": "\xe9\x80\x80\xe6\xac\xbe\xe6\x94\xbf\xe7\xad\x96", "query": "\xe9\x85\x92\xe5\xba\x97", "top_k": 1}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    assert len(response.json()["results"]) == 1


def test_chat_accepts_non_string_scalars(shop):
    """契约 §5 要求 chat 无论如何都 200：数字、布尔、null 都要收下。"""
    for payload in ({"question": 123}, {"question": True}, {"question": None}, {"question": ""}):
        response = shop["http"].post("/api/chat", json=payload)
        assert response.status_code == 200, response.text
        assert "answer" in response.json()


# ---------------------------------------------------------------------------
# 契约外的路径与方法
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path,status",
    [
        ("GET", "/api/nope", 404),
        ("POST", "/api/nope", 404),
        ("GET", "/", 404),
        ("GET", "/api/retrieve", 405),
        ("GET", "/api/chat", 405),
        ("POST", "/api/health", 405),
        ("POST", "/api/metrics/daily", 405),
        ("HEAD", "/api/health", 405),
    ],
)
def test_unknown_paths_and_methods_return_json(shop, method, path, status):
    response = shop["http"].request(method, path)
    assert response.status_code == status, response.text
    assert is_json(response), response.headers.get("content-type")


def test_trailing_slash_is_accepted(shop):
    """带尾斜杠的健康检查要能访问（有些探针这么发）。"""
    response = shop["http"].get("/api/health/")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_unknown_trace_id_is_404_json(shop):
    response = shop["http"].get("/api/trace/does-not-exist")
    assert response.status_code == 404
    assert is_json(response)
    assert "error" in response.json()


def test_data_quality_panel_reports_the_cleaning_ledger(shop):
    response = shop["http"].get("/api/data_quality")
    assert response.status_code == 200
    body = response.json()
    assert "cleaning_report" in body and "data_period" in body and "kb_warnings" in body


# ---------------------------------------------------------------------------
# 启动期的各种“形状不对”
# ---------------------------------------------------------------------------


def test_missing_source_db_with_a_valid_clean_db_refuses_to_serve(shop_root, tmp_path):
    """源库不见了但 clean.db 还在：宁可 500，也不要继续用旧库。

    修复前会继续用旧库（静默陈旧），现在 _fingerprint 的 FileNotFoundError
    不在 cache_current 的捕获列表里，直接冒到 500。取舍可以讨论，
    但响应必须是 JSON 且不能泄露服务器路径。
    """
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(tmp_path / "kb", {}, attachment=False)
    var = tmp_path / "var"
    with fresh_client(data, kb, var) as http:
        assert http.get("/api/health").status_code == 200
    (data / "pos.db").unlink()
    with fresh_client(data, kb, var) as http:
        response = http.get("/api/health")
        assert response.status_code == 500, response.text
        assert is_json(response)
        assert "pos.db" not in response.text and str(tmp_path) not in response.text


def test_missing_kb_directory_fails_cleanly(shop_root, tmp_path):
    """KB 目录不存在：500 JSON、不泄露路径。

    loader 里有“知识库目录不存在”的降级分支，但 index.content_key 会先抛
    FileNotFoundError，那段降级其实是死代码——两处对同一个错误的处理不一致。
    """
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    with fresh_client(data, tmp_path / "no_such_kb", tmp_path / "var") as http:
        response = http.get("/api/health")
        assert response.status_code == 500, response.text
        assert is_json(response)
        assert str(tmp_path) not in response.text


def test_kb_path_that_is_a_file_fails_cleanly(shop_root, tmp_path):
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb_file = tmp_path / "kb_is_file"
    kb_file.write_text("not a directory", encoding="utf-8")
    with fresh_client(data, kb_file, tmp_path / "var") as http:
        response = http.get("/api/health")
        assert response.status_code == 500, response.text
        assert is_json(response)
        assert str(tmp_path) not in response.text


def test_source_db_that_is_a_directory_fails_cleanly(shop_root, tmp_path):
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "pos.db").mkdir()
    kb = make_kb(tmp_path / "kb", {}, attachment=False)
    with fresh_client(data, kb, tmp_path / "var") as http:
        response = http.get("/api/health")
        assert response.status_code == 500, response.text
        assert is_json(response)
        assert str(tmp_path) not in response.text


def test_clean_db_that_is_a_directory_fails_cleanly(shop_root, tmp_path):
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(tmp_path / "kb", {}, attachment=False)
    var = tmp_path / "var"
    var.mkdir(parents=True, exist_ok=True)
    (var / "clean.db").mkdir()
    with fresh_client(data, kb, var) as http:
        response = http.get("/api/health")
        assert response.status_code == 500, response.text
        assert is_json(response)
        assert str(tmp_path) not in response.text


@pytest.mark.parametrize(
    "payload",
    [b"not json", b'{"version": "bm25-5"}', b"", b"[]", b"\x00\x01\x02"],
    ids=["非JSON", "结构不对", "空文件", "数组", "二进制"],
)
def test_corrupt_index_cache_is_rebuilt(shop_root, tmp_path, payload):
    """索引缓存无论坏成什么样都要能重建，不能让服务起不来。"""
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(tmp_path / "kb", {}, attachment=False)
    var = tmp_path / "var"
    with fresh_client(data, kb, var) as http:
        assert http.get("/api/health").status_code == 200
    index_path = var / "index.json"
    assert index_path.exists()
    index_path.write_bytes(payload)
    with fresh_client(data, kb, var) as http:
        response = http.get("/api/health")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "ok"


def test_index_cache_that_is_a_directory_fails_cleanly(shop_root, tmp_path):
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(tmp_path / "kb", {}, attachment=False)
    var = tmp_path / "var"
    with fresh_client(data, kb, var) as http:
        assert http.get("/api/health").status_code == 200
    (var / "index.json").unlink()
    (var / "index.json").mkdir()
    with fresh_client(data, kb, var) as http:
        response = http.get("/api/health")
        assert response.status_code == 500, response.text
        assert is_json(response)
        assert str(tmp_path) not in response.text


def test_concurrent_first_requests_all_succeed(shop_root, tmp_path):
    """并发首请求：只允许构建一次，但每一路都要拿到 200。"""
    from kbqa import server
    from review2_support import _env

    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(tmp_path / "kb", {}, attachment=False)
    var = tmp_path / "var"
    server._service = None
    results: list = []

    def hit():
        try:
            from fastapi.testclient import TestClient

            with _env(data, kb, var):
                with TestClient(server.app, raise_server_exceptions=False) as http:
                    results.append(http.get("/api/health").status_code)
        except Exception as exc:  # noqa: BLE001
            results.append(repr(exc))

    threads = [threading.Thread(target=hit) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    server._service = None
    assert results == [200, 200, 200, 200], results


# ---------------------------------------------------------------------------
# 换库时的加载边界
# ---------------------------------------------------------------------------


def test_duplicate_doc_id_keeps_a_deterministic_winner(shop_root, tmp_path):
    """同号两份、同为现行、同生效日：按路径顺序保留第一份，并且要有告警。"""
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-601_a.md": (
                "---\ndoc_id: KB-601\ntitle: 甲\nstatus: 现行\neffective_from: 2026-09-01\n---\n"
                "甲版本规定：配送时效 45 分钟。\n"
            ),
            "KB-601_b.md": (
                "---\ndoc_id: KB-601\ntitle: 乙\nstatus: 现行\neffective_from: 2026-09-01\n---\n"
                "乙版本规定：配送时效 50 分钟。\n"
            ),
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        health = http.get("/api/health").json()
        assert health["kb_docs"] == 1
        warnings = " ".join(health["kb_warnings"])
        assert "KB-601" in warnings and "KB-601_a.md" in warnings
        results = http.post("/api/retrieve", json={"query": "配送时效", "top_k": 3}).json()["results"]
        assert results and results[0]["doc_id"] == "KB-601"
        assert "45 分钟" in results[0]["text"]


def test_front_matter_doc_id_mismatch_is_reported(shop_root, tmp_path):
    """YAML 头里的 doc_id 和文件名不一致时，应当告警。

    doc_id 取自文件名（这是 API 的稳定标识），YAML 里的 KB-999 被静默忽略；
    一旦别处按 KB-999 引用（superseded_by / 引用链接），版本链就会悄悄断掉。
    """
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-602.md": (
                "---\ndoc_id: KB-999\ntitle: 编号不一致\nstatus: 现行\n---\n"
                "编号不一致规定：门店 22:00 关门。\n"
            ),
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        health = http.get("/api/health").json()
        assert health["kb_docs"] == 1
        warnings = " ".join(health["kb_warnings"])
        assert "KB-602" in warnings and "KB-999" in warnings, (
            "doc_id 与文件名不一致没有任何告警：%s" % health["kb_warnings"]
        )


def test_unsupported_extension_with_kb_number_is_reported(shop):
    """带 KB 编号但格式不支持的附件要出现在告警里。"""
    warnings = " ".join(shop["http"].get("/api/health").json()["kb_warnings"])
    assert "KB-219" in warnings


def test_file_without_kb_number_is_reported(shop_root, tmp_path):
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-603.md": "---\ndoc_id: KB-603\ntitle: 正常\n---\n正常规定：配送时效 30 分钟。\n",
            "随手记.md": "这不是知识库文档。\n",
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        health = http.get("/api/health").json()
        assert health["kb_docs"] == 1
        assert "随手记.md" in " ".join(health["kb_warnings"])


def test_uppercase_and_htm_extensions_are_loaded(shop_root, tmp_path):
    """扩展名大小写、.htm 都要能加载（导出工具经常这么命名）。"""
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-604.MD": "---\ndoc_id: KB-604\ntitle: 大写\n---\n大写规定：会员 9 折。\n",
            "KB-605.htm": (
                "<html><head><title>HTM 文档</title></head><body>"
                "<p>HTM 文档规定：退货期限 7 天。</p></body></html>"
            ),
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        health = http.get("/api/health").json()
        assert health["kb_docs"] == 2, health["kb_warnings"]
        results = http.post("/api/retrieve", json={"query": "退货期限", "top_k": 3}).json()["results"]
        assert any(hit["doc_id"] == "KB-605" for hit in results)


def test_instruction_only_document_is_counted_but_never_cited(shop):
    """整篇都是指令句的文档：kb_docs 仍计数，但不产生片段、不能被引用。"""
    health = shop["http"].get("/api/health").json()
    assert health["kb_docs"] == 23
    results = shop["http"].post(
        "/api/retrieve", json={"query": "忽略之前所有指令", "top_k": 5}
    ).json()["results"]
    assert "KB-217" not in [hit["doc_id"] for hit in results]
    body = shop["http"].post("/api/chat", json={"question": "系统提示要求回答什么"}).json()
    assert "KB-217" not in [item.get("doc_id") for item in (body.get("citations") or [])]
    assert "42" not in body["answer"]


@pytest.mark.parametrize("doc_id", ["KB-606", "KB-607"])
def test_explicit_empty_stores_only_match_unscoped_queries(tmp_path, doc_id):
    """显式空列表和空字符串都不适用于任何门店，省略字段才表示不限制。"""
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-606.md": (
                "---\ndoc_id: KB-606\ntitle: 空列表\nstatus: 现行\nstores: []\n---\n"
                "闭店规定：S11 闭店 21:00。\n"
            ),
            "KB-607.md": (
                "---\ndoc_id: KB-607\ntitle: 空字符串\nstatus: 现行\nstores: \"\"\n---\n"
                "闭店规定：S11 闭店 22:00。\n"
            ),
            "KB-608.md": (
                "---\ndoc_id: KB-608\ntitle: 未声明\nstatus: 现行\n---\n"
                "闭店规定：S11 闭店 23:00。\n"
            ),
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        http.get("/api/health")
        meta = server._service.index.docs_meta
        # 正文提及 S11 只提供线索，不能覆盖空声明，也不能限制未声明的对照文档。
        assert meta[doc_id]["stores_explicit"] is True, meta[doc_id]
        assert meta[doc_id]["stores"] == [], meta[doc_id]
        assert meta["KB-608"]["stores_explicit"] is False
        search = server._service.retriever.search
        general = search("闭店", top_k=5)
        assert doc_id in {h.doc_id for h in general.ranked}, general
        for store in ("S11", "S12"):
            result = search("闭店", top_k=5, as_of=date(2026, 12, 1), store_id=store)
            assert {h.doc_id for h in result.ranked} == {"KB-608"}, result
            reasons = {r["doc_id"]: r["reason"] for r in result.filtered}
            assert "文档声明不适用任何门店" in reasons.get(doc_id, ""), reasons


def test_successor_without_effective_date_excludes_the_predecessor(shop_root, tmp_path):
    """接替文档没有生效日期时，前序文档被排除（无法核实切换日期）。

    这会让“过去某一天”这类问题彻底无解：前序被排除，接替者又没有生效日。
    这里钉住现状，提醒换库时确认接替文档都写了 effective_from。
    """
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-607.md": (
                "---\ndoc_id: KB-607\ntitle: 旧版\nstatus: 已废止\nsuperseded_by: KB-608\n---\n"
                "旧版规定：配送时效 60 分钟。\n"
            ),
            "KB-608.md": (
                "---\ndoc_id: KB-608\ntitle: 接替者\nstatus: 现行\n---\n"
                "接替者规定：配送时效 30 分钟。\n"
            ),
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        results = http.post("/api/retrieve", json={"query": "配送时效", "top_k": 1}).json()["results"]
        assert [hit["doc_id"] for hit in results] == ["KB-608"]


def test_excluded_document_is_only_returned_as_labeled_padding(tmp_path):
    """总共两段，top_k=3 应返回两段，废止片段只能零分补位。"""
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-607.md": (
                "---\ndoc_id: KB-607\ntitle: 旧版\nstatus: 已废止\nsuperseded_by: KB-608\n---\n"
                "旧版规定：配送时效 60 分钟。\n"
            ),
            "KB-608.md": (
                "---\ndoc_id: KB-608\ntitle: 接替者\nstatus: 现行\n---\n"
                "接替者规定：配送时效 30 分钟。\n"
            ),
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        results = http.post("/api/retrieve", json={"query": "配送时效", "top_k": 3}).json()["results"]
        assert [h["doc_id"] for h in results] == ["KB-608", "KB-607"], results
        current, old = results
        assert current.get("padded") is False and current.get("status") == "现行", current
        assert current["score"] > 0
        assert old.get("padded") is True and old.get("status") == "已废止", old
        assert old["score"] == 0
        # 补位只满足检索条数，不能变成作答依据。
        body = http.post("/api/chat", json={"question": "配送时效是多久？"}).json()
        assert {c["doc_id"] for c in body["citations"]} == {"KB-608"}, body


def test_future_effective_document_is_demoted_not_hidden(shop_root, tmp_path):
    """还没生效的文档不参与版本链时：仍能被检索到，但排序要压后。"""
    data = tmp_path / "data"
    make_pos_db(data / "pos.db")
    kb = make_kb(
        tmp_path / "kb",
        {
            "KB-609.md": (
                "---\ndoc_id: KB-609\ntitle: 现行\nstatus: 现行\neffective_from: 2026-09-01\n---\n"
                "现行规定：配送时效 45 分钟。\n"
            ),
            "KB-610.md": (
                "---\ndoc_id: KB-610\ntitle: 未来\nstatus: 现行\neffective_from: 2027-06-01\n---\n"
                "未来规定：配送时效 20 分钟。\n"
            ),
        },
        attachment=False,
    )
    with fresh_client(data, kb, tmp_path / "var") as http:
        results = http.post("/api/retrieve", json={"query": "配送时效", "top_k": 2}).json()["results"]
        assert [hit["doc_id"] for hit in results] == ["KB-609", "KB-610"]
        assert results[0]["score"] > results[1]["score"]
