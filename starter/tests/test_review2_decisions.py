"""独立验收。基线 dec44fb 保留原始 153 项，当前断言按后续确认的业务口径编写。

所有资料都在临时目录生成。每组只改变待测因素，便于区别过滤、排序、展示和计单错误。
此文件不依赖其他测试的执行顺序。可选台账字段不作为通过条件。

在 starter 下用 python -m pytest tests -k review2 -q 运行独立套件。
用 python -m pytest tests --ignore-glob="*review2*" -q 单独核对原有测试。
对 a9ca825 的首次验收共 200 项，125 通过、75 失败。失败分为：
* 原问题中未涉及本次决策的 38 项。
* 历史可达、断链可达和告警、会计金额、补位标记共 5 项。
* 两种显式空门店声明和五项匿名订单相关统计共 7 项。
* 本文件的 46 项中 25 项未满足。这里的计数表示用例数，多个用例可对应同一原因。

旧 test_transfer.test_retired_without_cutover 的缺文件分支使用正文明确宣告被取代，
与按默认“现行”恢复断链存在口径冲突。实施时需区分正文明确废止与单独的断链字段。
本次仅改独立测试，保留旧断言供对照。
"""

from contextlib import closing
from datetime import date
import sqlite3

import pytest

from kbqa.cleaning import build_clean_db, parse_amount
from kbqa.index import build_index
from kbqa.retriever import Retriever
from review2_support import fresh_client, make_kb, make_pos_db


QUESTION = "冷藏柜每日清洁规定是什么？"
FACT = "冷藏柜每日清洁规定要求闭店后擦拭内壁并登记。"


def document(status, successor=None):
    # 保持标题、正文和编号一致，消除词频、长度和多文档竞争对分数的影响。
    link = f"superseded_by: {successor}\n" if successor else ""
    return f"---\ntitle: 冷藏柜清洁规定\nstatus: {status}\n{link}---\n{FACT}\n"


def engine(root, status, successor=None):
    kb = make_kb(root, {"KB-711.md": document(status, successor)}, attachment=False)
    return Retriever(build_index(kb), date(2026, 12, 1))


@pytest.mark.parametrize(
    ("status", "successor"),
    [
        ("历史", None),
        ("归档", None),
        ("现行", "KB-799"),
    ],
)
def test_reference_is_reachable_at_eighty_percent(tmp_path, status, successor):
    # 使用内部未取整的正分，避免公开接口四位小数舍入或零分补位造成假通过。
    control = engine(tmp_path / "control", "现行").search(QUESTION)
    result = engine(tmp_path / "variant", status, successor).search(QUESTION)
    assert len(control.ranked) == 1 and control.ranked[0].score > 0, control
    assert len(result.ranked) == 1, result
    assert result.ranked[0].score == pytest.approx(0.8 * control.ranked[0].score)


@pytest.mark.parametrize("status", ["现行", "已废止"])
def test_missing_successor_warns_without_reviving_retired_policy(tmp_path, status):
    # 断链告警应在冷启动和缓存回读时都存在，且同一条告警能定位两个编号。
    data, kb = tmp_path / "data", tmp_path / "kb"
    make_pos_db(data / "pos.db")
    make_kb(kb, {"KB-711.md": document(status, "KB-799")}, attachment=False)
    for _ in range(2):
        with fresh_client(data, kb, tmp_path / "var") as http:
            health = http.get("/api/health")
            assert health.status_code == 200, health.text
            warnings = health.json()["kb_warnings"]
            assert any("KB-711" in w and "KB-799" in w for w in warnings), warnings
            response = http.post("/api/retrieve", json={"query": QUESTION, "top_k": 1})
            assert response.status_code == 200, response.text
            (hit,) = response.json()["results"]
            assert hit["doc_id"] == "KB-711" and hit.get("status") == status, hit
            retired = status == "已废止"
            assert hit.get("padded") is retired, hit
            assert hit["score"] == 0 if retired else hit["score"] > 0, hit
            if retired:
                body = http.post("/api/chat", json={"question": QUESTION}).json()
                assert body["citations"] == [] and "擦拭内壁" not in body["answer"], (
                    body
                )


@pytest.mark.parametrize("status", ["历史", "归档", "现行"])
def test_document_status_is_visible_without_changing_quote(tmp_path, status):
    # 独立检查 chat，避免 retrieve 缺字段掩盖作答和逐字引用的错误。
    data, kb = tmp_path / "data", tmp_path / "kb"
    make_pos_db(data / "pos.db")
    make_kb(kb, {"KB-711.md": document(status)}, attachment=False)
    with fresh_client(data, kb, tmp_path / "var") as http:
        response = http.post("/api/chat", json={"question": QUESTION})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["answer_type"] == "doc" and "擦拭内壁" in body["answer"], body
        assert "notes" not in body
        assert ("归档文档，仅供历史参考" in body["answer"]) == (status != "现行"), body
        assert body["citations"], body
        for citation in body["citations"]:
            assert (
                citation["doc_id"] == "KB-711" and citation.get("status") == status
            ), citation
            assert "擦拭内壁" in citation["quote"] and citation["quote"] in FACT, (
                citation
            )


@pytest.mark.parametrize("status", ["历史", "归档", "现行"])
def test_retrieve_keeps_original_status(tmp_path, status):
    data, kb = tmp_path / "data", tmp_path / "kb"
    make_pos_db(data / "pos.db")
    make_kb(kb, {"KB-711.md": document(status)}, attachment=False)
    with fresh_client(data, kb, tmp_path / "var") as http:
        response = http.post("/api/retrieve", json={"query": QUESTION, "top_k": 1})
        assert response.status_code == 200, response.text
        (hit,) = response.json()["results"]
        assert hit.get("padded") is False and hit.get("status") == status, hit
        assert hit["score"] > 0 and FACT in hit["text"], hit


@pytest.mark.parametrize(
    ("raw", "cents"),
    [
        ("26.00-", -2600),
        ("(26.00)", -2600),
        ("26.00元", 2600),
        ("- ¥26.00", -2600),
        ("+ ¥26.00", 2600),
        ("+26.00元", 2600),
        ("-26.00元", -2600),
        ("(1,234.50)", -123450),
        ("¥-26.00", -2600),
        ("￥+26.00", 2600),
        ("  26.00-  ", -2600),
    ],
)
def test_accounting_sign_is_preserved(raw, cents):
    # 分别核对每项，避免汇总时正负错误恰好抵消。
    assert parse_amount(raw) == (cents, "ok")


@pytest.mark.parametrize(
    "raw",
    [
        "1¥2",
        "(26.00",
        "26.00)",
        "(-26.00)",
        "(+26.00)",
        "(26.00)-",
        "-26.00-",
        "+26.00-",
        "- ¥-26.00",
        "+ ¥-26.00",
        "26元元",
        "2 6元",
        "26--",
        "26.00+",
        "1,23.00-",
        "元",
        "()",
    ],
)
def test_accounting_rejects_ambiguous_input(raw):
    # 清理整串标点会把损坏金额变成可入账的数值。
    assert parse_amount(raw) == (None, "bad")


def anonymous_rows():
    # 首两行七列归一后完全相同，第三行跨日，退款不产生销售订单。
    return [
        (None, "2026-09-01", "S11", "P21", 1, "12", "卡"),
        ("  ", "2026-09-01", " s11 ", "P21", 1, "12.00", "卡"),
        ("", "2026-09-02", "S11", "P21", 1, "18", "卡"),
        ("", "2026-09-03", "S11", "P21", 1, "-6", "卡"),
    ]


def test_placeholder_ids_are_stable_and_assigned_after_dedup(tmp_path):
    source = make_pos_db(tmp_path / "pos.db", sales=anonymous_rows())
    snapshots = []
    for name in ("first.db", "second.db"):
        target = tmp_path / name
        report = build_clean_db(source, target)
        assert report.kept_rows == 3 and report.removed["6_duplicate_row"] == 1
        with closing(sqlite3.connect(target)) as db:
            snapshots.append(
                db.execute(
                    "SELECT date, order_id FROM sales_clean ORDER BY date"
                ).fetchall()
            )
    assert snapshots[0] == snapshots[1]
    assert [key for _, key in snapshots[0]] == [
        "__missing__-0001",
        "__missing__-0002",
        "__missing__-0003",
    ]


def test_anonymous_daily_and_summary_reconcile_without_cross_day_real_orders(tmp_path):
    # 仅匿名销售的样本才有此等式。真实订单跨日仍应按区间去重。
    data, kb = tmp_path / "data", tmp_path / "kb"
    make_pos_db(data / "pos.db", sales=anonymous_rows())
    make_kb(kb, {"KB-711.md": document("现行")}, attachment=False)
    period = {"start": "2026-09-01", "end": "2026-09-03"}
    with fresh_client(data, kb, tmp_path / "var") as http:
        total = http.get("/api/metrics/summary", params=period).json()
        days = http.get("/api/metrics/daily", params=period).json()["days"]
        assert [d["orders"] for d in days] == [1, 1, 0], days
        assert total["orders"] == sum(d["orders"] for d in days) == 2, total
        assert (total["net_revenue"], total["refund_amount"], total["aov"]) == (
            24,
            6,
            12,
        ), total


def test_placeholder_cannot_merge_with_real_order_number(tmp_path):
    # 源系统若已使用同名前缀，应跳过占用编号且保留真实订单号。
    rows = anonymous_rows() + [
        ("__missing__-0001", "2026-09-04", "S11", "P21", 1, "8", "卡")
    ]
    source = make_pos_db(tmp_path / "pos.db", sales=rows)
    target = tmp_path / "clean.db"
    build_clean_db(source, target)
    with closing(sqlite3.connect(target)) as db:
        ids = db.execute(
            "SELECT date, order_id FROM sales_clean ORDER BY date"
        ).fetchall()
    assert ids[-1] == ("2026-09-04", "__missing__-0001")
    assert all(key.strip() for _, key in ids) and len({key for _, key in ids}) == 4, ids


def test_unmatched_current_document_is_also_labeled_as_padding(tmp_path):
    # padded 说明是否补位，不能简单从 status 是否废止来推断。
    data, kb = tmp_path / "data", tmp_path / "kb"
    make_pos_db(data / "pos.db")
    make_kb(kb, {"KB-711.md": document("现行")}, attachment=False)
    with fresh_client(data, kb, tmp_path / "var") as http:
        response = http.post("/api/retrieve", json={"query": "zzzxqv", "top_k": 5})
        assert response.status_code == 200, response.text
        (hit,) = response.json()["results"]
        assert hit["score"] == 0 and hit.get("padded") is True, hit
        assert hit.get("status") == "现行", hit


def test_retired_dangling_rule_is_filtered_even_before_public_padding(tmp_path):
    # 单独验证可达性，避免告警或响应字段缺失时看不到这条安全边界是否已满足。
    result = engine(tmp_path, "已废止", "KB-799").search(QUESTION)
    assert not result.ranked, result
    assert any(row["doc_id"] == "KB-711" for row in result.filtered), result


def test_existing_successor_without_date_is_not_a_missing_file(tmp_path):
    # 编号存在但切换日期未知，保留已有的谨慎过滤。不能把所有未知日期都当成断链。
    kb = make_kb(
        tmp_path,
        {
            "KB-711.md": document("现行", "KB-712"),
            "KB-712.md": document("现行"),
        },
        attachment=False,
    )
    result = Retriever(build_index(kb), date(2026, 12, 1)).search(QUESTION)
    assert [h.doc_id for h in result.ranked] == ["KB-712"], result


def test_missing_successor_can_support_an_answer_without_a_false_pointer(tmp_path):
    # 可用的断链资料必须能支持原问题，不能把不存在的后继宣称为可查的新版本。
    data, kb = tmp_path / "data", tmp_path / "kb"
    make_pos_db(data / "pos.db")
    make_kb(kb, {"KB-711.md": document("现行", "KB-799")}, attachment=False)
    with fresh_client(data, kb, tmp_path / "var") as http:
        response = http.post("/api/chat", json={"question": QUESTION})
        assert response.status_code == 200, response.text
        body = response.json()
        assert "擦拭内壁" in body["answer"], body
        assert "现行规定见 KB-799" not in body["answer"], body
        assert {c["doc_id"] for c in body["citations"]} == {"KB-711"}, body
