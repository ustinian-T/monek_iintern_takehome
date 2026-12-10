"""故障注入只用临时副本，避免在真实数据上制造写入中断。"""

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from kbqa import server
from kbqa.cleaning import build_clean_db, open_readonly
from kbqa.index import load_index, save_index


def source(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE stores(store_id,store_name,category,district);
        CREATE TABLE products(product_id,product_name,product_category,unit_price);
        CREATE TABLE sales(order_id,date,store_id,product_id,qty,amount,payment);
        INSERT INTO stores VALUES ('A','甲','店','东');
        INSERT INTO products VALUES ('X','茶','饮品',1);
        INSERT INTO sales VALUES ('a','2026-01-01','A','X',1,2,'卡');
    """)
    db.close()


def test_failed_database_write_keeps_previous(tmp_path, monkeypatch):
    src, target = tmp_path / "pos.db", tmp_path / "clean.db"
    source(src)
    build_clean_db(src, target)
    before = target.read_bytes()
    # 完全相同的重复行现在可以合并。直接注入写入中断，仍验证临时文件清理。
    def fail(target, *args):
        target.write_bytes(b"partial")
        raise sqlite3.OperationalError("write interrupted")

    monkeypatch.setattr("kbqa.cleaning._write_clean_db", fail)
    with pytest.raises(sqlite3.OperationalError):
        build_clean_db(src, target)
    assert target.read_bytes() == before
    assert set(tmp_path.iterdir()) == {src, target}


def test_source_cannot_be_output(tmp_path):
    src = tmp_path / "pos.db"
    source(src)
    before = src.read_bytes()
    with pytest.raises(ValueError):
        build_clean_db(src, src)
    assert src.read_bytes() == before


def test_uri_characters(tmp_path):
    # SQLite URI 会把井号之后当作片段标识，未转义时可能打开错误的文件。
    src = tmp_path / "店 #1%20.db"
    source(src)
    db = open_readonly(src)
    try:
        assert db.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM sales")
    finally:
        db.close()


def test_failed_index_write_keeps_previous(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    path = tmp_path / "index.json"
    index = load_index(kb, path)
    before = path.read_bytes()
    # 模拟编码失败，不能让已发布的索引变成半截 JSON。
    index.warnings.append(object())
    with pytest.raises(TypeError):
        save_index(index, path)
    assert path.read_bytes() == before
    assert set(tmp_path.iterdir()) == {kb, path}


def test_cache_valid_json_but_missing_chunks(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-877.md").write_text("公告", encoding="utf8")
    path = tmp_path / "index.json"
    load_index(kb, path)
    payload = json.loads(path.read_text(encoding="utf8"))
    payload["chunks"] = []
    path.write_text(json.dumps(payload), encoding="utf8")
    assert len(load_index(kb, path).chunks) == 1


def test_concurrent_first_request(monkeypatch):
    # 同步放行线程，扩大首次构建的竞争窗口，避免只测到已缓存的单例。
    gate = threading.Barrier(8)
    calls = []

    def slow_service():
        calls.append(1)
        time.sleep(0.04)
        return object()

    monkeypatch.setattr(server, "Service", slow_service)
    monkeypatch.setattr(server, "_service", None)

    def request(_):
        gate.wait(timeout=5)
        return server.service()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(request, range(8)))
    assert len(calls) == 1 and all(s is results[0] for s in results)


def test_startup_retry(monkeypatch):
    # 一次初始化失败不能把锁或错误结果留给后续请求。
    monkeypatch.setattr(server, "_service", None)

    def fail():
        raise OSError("temporary")

    monkeypatch.setattr(server, "Service", fail)
    with pytest.raises(OSError):
        server.service()
    monkeypatch.setattr(server, "Service", object)
    assert server.service() is server.service()


def test_missing_kb_is_not_empty_kb(tmp_path):
    # 路径拼错时不能用空索引覆盖旧结果，真实存在的空目录仍然合法。
    cache = tmp_path / "index.json"
    cache.write_text("previous", encoding="utf8")
    with pytest.raises(FileNotFoundError):
        load_index(tmp_path / "missing", cache)
    assert cache.read_text(encoding="utf8") == "previous"


def test_aggregate_overflow_keeps_exact_cancellation(tmp_path):
    # 单行能写入 SQLite 不代表多行之和仍在 64 位内。浮点求和会吞掉最后一分。
    from kbqa.tools import DataTools

    src, target = tmp_path / "pos.db", tmp_path / "clean.db"
    source(src)
    db = sqlite3.connect(src)
    db.execute("DELETE FROM sales")
    db.executemany(
        "INSERT INTO sales VALUES (?, '2026-01-01','A','X',1,?,'卡')",
        enumerate(
            [
                "60000000000000000",
                "60000000000000000",
                "-60000000000000000",
                "-59999999999999999.99",
            ],
            1,
        ),
    )
    db.commit()
    db.close()
    build_clean_db(src, target)
    tools = DataTools(target)
    try:
        day = "2026-01-01"
        assert tools.query_metrics(day, day)["net_revenue"] == 0.01
        assert tools.daily_metrics(day, day)["days"][0]["net_revenue"] == 0.01
    finally:
        tools.close()


@pytest.mark.parametrize("route", ["summary", "daily"])
@pytest.mark.parametrize("key", ["start", "end", "store_id", "product_id"])
def test_repeated_filter(shop, route, key):
    # 同一参数给两个值，静默取最后一个会让用户拿到错误门店或日期的报表。
    params = [("start", "2024-02-28"), ("end", "2024-03-01")]
    if key.endswith("_id"):
        params.append((key, "A"))
    params.append((key, "2024-02-29" if key in ("start", "end") else "B"))
    result = shop.get("/api/metrics/" + route, params=params)
    assert result.status_code in (400, 422) and result.json()


@pytest.mark.parametrize(
    "payload", [b'{"query":"\\ud800"}', b'{"query":"\\u0000"}', b'{"query":"\\u200b"}']
)
def test_invalid_query_characters(shop, payload):
    # 孤立代理码、空字符和不可见的空查询都不能形成可用检索词。
    r = shop.post(
        "/api/retrieve", content=payload, headers={"Content-Type": "application/json"}
    )
    assert r.status_code in (400, 422) and r.json()


def test_long_daily_json(shop):
    # 跨多个输出批次，确保分隔符、闰日、退款以及首尾日期都正确。
    from datetime import date, timedelta

    start, end = date(2020, 1, 1), date(2030, 12, 31)
    r = shop.get(
        "/api/metrics/daily",
        params={"start": start.isoformat(), "end": end.isoformat()},
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith(
        "application/json"
    )
    days = r.json()["days"]
    assert len(days) == (end - start).days + 1
    assert all(
        d["date"] == (start + timedelta(days=i)).isoformat() for i, d in enumerate(days)
    )
    assert [d["net_revenue"] for d in days if d["net_revenue"]] == [4.01, -1]


def test_full_calendar_is_lazy(tmp_path):
    # 只消费前两日，防止全日期范围预先分配数百万个字典。
    from itertools import islice

    from kbqa.tools import DataTools

    src, target = tmp_path / "pos.db", tmp_path / "clean.db"
    source(src)
    build_clean_db(src, target)
    tools = DataTools(target)
    try:
        rows = tools.iter_daily("0001-01-01", "9999-12-31")
        assert iter(rows) is rows
        assert [r["date"] for r in islice(rows, 2)] == ["0001-01-01", "0001-01-02"]
    finally:
        tools.close()


def test_dimension_conflict_is_visible(tmp_path, caplog):
    # 同编号保留首条并告警，保证交易不翻倍且歧义可追查。
    src, target = tmp_path / "pos.db", tmp_path / "clean.db"
    source(src)
    build_clean_db(src, target)
    db = sqlite3.connect(src)
    db.execute("INSERT INTO stores SELECT * FROM stores")
    db.execute("INSERT INTO stores VALUES (' a ','乙','店','东')")
    db.commit()
    db.close()
    assert build_clean_db(src, target).kept_rows == 1
    assert "stores 编号 A 内容冲突" in caplog.text
    db = sqlite3.connect(target)
    assert db.execute("SELECT store_id,store_name FROM stores").fetchall() == [("A", "甲")]
    db.close()


@pytest.mark.parametrize("raw", ["1,23", "1,,234", "12,3456", "-¥-1", "¥¥1", "①", "1¥2"])
def test_ambiguous_money_is_rejected(raw):
    # 扩大合法导出格式时，防止误删内部字符或把圈号当数字。
    from kbqa.cleaning import parse_amount
    assert parse_amount(raw) == (None, "bad")


@pytest.mark.parametrize(("raw", "expected"), [
    ("－￥１，２３４．５０", -123450), ("38.005", 3801), ("-38.005", -3801),
    ("0.004", 0), ("0.00499999999999999999999999999999", 0),
])
def test_money_rounds_once_at_cent_boundary(raw, expected):
    # 边界两侧都测，避免 Decimal 默认精度引入二次舍入。
    from kbqa.cleaning import parse_amount
    assert parse_amount(raw) == (expected, "ok")
