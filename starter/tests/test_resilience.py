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


def test_failed_database_write_keeps_previous(tmp_path):
    src, target = tmp_path / "pos.db", tmp_path / "clean.db"
    source(src)
    build_clean_db(src, target)
    before = target.read_bytes()
    # 让维表主键冲突发生在写入阶段，检查已有结果没有被半成品替换。
    db = sqlite3.connect(src)
    db.execute("INSERT INTO stores SELECT * FROM stores")
    db.commit()
    db.close()
    with pytest.raises(sqlite3.IntegrityError):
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


def test_failed_index_write_keeps_previous(tmp_path, monkeypatch):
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
