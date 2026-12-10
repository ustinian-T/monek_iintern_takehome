"""All HTTP tests exercise the real retriever. Keep generated files local to each fixture."""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from kbqa import config, server


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("VAR_DIR", str(tmp_path_factory.mktemp("var")))
        for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
            patch.delenv(key, raising=False)
        patch.setattr(server, "_service", None)
        with TestClient(server.app) as http:
            yield http


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    root = tmp_path_factory.mktemp("shop")
    kb = root / "kb"
    kb.mkdir()
    for name, text in {
        "README.md": "说明",
        "KB-901.md": "---\nsuperseded_by: KB-902\n---\n旧版寄存规定",
        "KB-902.md": "---\neffective_from: 2026-09-01\n---\n新版寄存规定",
    }.items():
        (kb / name).write_text(text, encoding="utf8")
    db = sqlite3.connect(root / "pos.db")
    db.executescript("""
        CREATE TABLE stores(store_id,store_name,category,district);
        INSERT INTO stores VALUES ('A','甲','店','东'),('B','乙','店','西');
        CREATE TABLE products(product_id,product_name,product_category,unit_price);
        INSERT INTO products VALUES ('X','茶','饮品',99),('Y','水','饮品',99);
        CREATE TABLE sales(order_id,date,store_id,product_id,qty,amount,payment);
        INSERT INTO sales VALUES
        ('a','28-02-2024',' a ','x','1','¥1.00','卡'),
        ('a','2024/2/28','A','X','1','1','卡'),
        ('a','2024-02-28','A','Y','2','2','卡'),
        ('b','2024-02-28','B','X','1','1.01','卡'),
        ('r','2024-03-01','A','X','1','-1','卡');
    """)
    db.close()
    with pytest.MonkeyPatch.context() as patch:
        for key, value in {
            "DATA_DIR": root,
            "KB_DIR": kb,
            "VAR_DIR": root / "out",
            "TODAY": "2026-09-01",
            "LLM_API_KEY": "",
        }.items():
            patch.setenv(key, str(value))
        patch.setattr(config, "PROJECT_DIR", root)
        patch.setattr(server, "_service", None)
        with TestClient(server.app, raise_server_exceptions=False) as http:
            yield http
