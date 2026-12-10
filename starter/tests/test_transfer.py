"""跨格式、跨月份及缓存重启验证。所有写入限于临时目录。"""

import calendar
import sqlite3
from datetime import date

import pytest

from kbqa.cleaning import build_clean_db, cache_current
from kbqa.index import build_index
from kbqa.retriever import Retriever
from kbqa.timeparse import parse_time
from review_support import MINI_PRODUCTS, MINI_STORES, make_kb, make_pos_db, mini_sales, service_client


@pytest.mark.parametrize("month", range(1, 13))
def test_calendar_after_identifier(month):
    # 用日历独立计算闰年的月末，避免仅修复单个门店或月份。
    end = calendar.monthrange(2024, month)[1]
    for prefix in ("S02 ", "p18\t", "门店S09　"):
        spec = parse_time(f"{prefix}{month} 月销量", date(2024, 12, 31))
        assert spec.windows == [(f"2024-{month:02}-01", f"2024-{month:02}-{end}")]


def test_committed_wal_changes_and_damaged_schema(tmp_path):
    # 保持写连接打开，确认已提交但没并回主文件的变化也会被感知。
    src = make_pos_db(tmp_path / "pos.db", MINI_STORES, MINI_PRODUCTS, mini_sales())
    target = tmp_path / "clean.db"
    db = sqlite3.connect(src)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        build_clean_db(src, target)
        assert cache_current(src, target)
        db.execute("UPDATE sales SET amount=11")
        db.commit()
        assert not cache_current(src, target)
        build_clean_db(src, target)
        assert cache_current(src, target)
        damaged = sqlite3.connect(target)
        damaged.execute("DROP TABLE products")
        damaged.close()
        assert not cache_current(src, target)
    finally:
        db.close()


@pytest.mark.parametrize("successor", [None, "新版寄存规定"])
def test_retired_without_cutover(tmp_path, successor):
    # 明确废止但缺少切换日期时，不可作为当前答案。追溯旧版仍可引用。
    files = {"KB-811.txt": "旧寄存规定\n本通知已被 KB-812 取代。寄存收费十元。"}
    if successor:
        files["KB-812.txt"] = successor
    make_kb(tmp_path, files)
    engine = Retriever(build_index(tmp_path), date(2026, 9, 1))
    assert all(h.doc_id != "KB-811" for h in engine.search("寄存收费").hits)
    assert any(h.doc_id == "KB-811" for h in engine.search("旧版寄存收费").hits)


def test_new_policy_and_matrix_have_verbatim_evidence(tmp_path):
    # 改商品、列顺序、折率和是否允许叠加，防止答案绑定公开库。
    data, kb = tmp_path / "data", tmp_path / "kb"
    make_pos_db(data / "pos.db", MINI_STORES, MINI_PRODUCTS, mini_sales())
    policy = "# 员工折扣制度\n员工本人到店消费享 8 折优惠。\n员工折扣可以和活动叠加使用。"
    matrix = "# 过敏原对照表\n|商品|芝麻|大豆|牛奶|\n|---|---|---|---|\n|香梨奶茶|—|—|✓|"
    make_kb(kb, {"KB-901.md": policy, "KB-902.md": matrix})
    with service_client(data, kb, tmp_path / "var") as http:
        for question, source, required in [
            ("员工折扣几折，能不能和活动叠加？", policy, ["8 折", "可以和活动叠加"]),
            ("香梨奶茶含哪些过敏原？", matrix, ["牛奶"]),
        ]:
            body = http.post("/api/chat", json={"question": question, "session_id": question}).json()
            assert all(word in body["answer"] for word in required), body["answer"]
            assert body["citations"] and all(c["quote"] in source for c in body["citations"])
            if source == matrix:
                assert "芝麻" not in body["answer"] and "大豆" not in body["answer"]


def test_subcent_adjustments_are_auditable(tmp_path):
    # 一行四舍五入后保留，另一行归零。精度计数与剔除计数不能混用。
    rows = [(str(i), "2026-06-01", "S01", "P01", 1, amount, "卡")
            for i, amount in enumerate(["38.005", "0.004", "2.000"])]
    src = make_pos_db(tmp_path / "pos.db", MINI_STORES, MINI_PRODUCTS, rows)
    report = build_clean_db(src, tmp_path / "clean.db").as_dict()
    assert report["rounded_amounts"] == 2
    assert report["removed"]["zero_amount"] == 1
    assert report["kept_rows"] == 2


@pytest.mark.parametrize(("question", "expected"), [
    ("以前的器材寄存收费是多少", True),
    ("原来的行李保管价格是多少", True),
    ("早先的会员折扣是多少", True),
    ("过去一个月的寄存收费总额", False),
    ("以前的订单怎么计算净额", False),
    ("过去一周的会员折扣是多少", False),
])
def test_old_terms_vs_reporting_window(question, expected):
    # 换库实验发现制度名称常夹在“以前的”和“收费”中间。
    from kbqa.entities import wants_historical
    assert wants_historical(question) is expected
