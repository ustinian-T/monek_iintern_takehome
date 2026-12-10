"""复查用测试支撑。

只新增文件，不改动 kbqa 源码，也不改动已有测试。
所有用例都把 DATA_DIR / KB_DIR / VAR_DIR 指到临时目录，避免写进仓库的 starter/var。
"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

TESTS_DIR = Path(__file__).resolve().parent
STARTER_DIR = TESTS_DIR.parent
REPO_ROOT = STARTER_DIR.parent

if str(STARTER_DIR) not in sys.path:
    sys.path.insert(0, str(STARTER_DIR))

from kbqa import server  # noqa: E402

#: 契约规定的“今天”。
TODAY = "2026-09-01"

#: 仓库自带的真实数据与知识库。
REAL_DATA_DIR = REPO_ROOT / "data"
REAL_KB_DIR = REPO_ROOT / "knowledge_base"


def make_pos_db(path: Path, stores, products, sales) -> Path:
    """按作业包的结构造一个最小 POS 库。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE stores(store_id, store_name, category, district);
        CREATE TABLE products(product_id, product_name, product_category, unit_price);
        CREATE TABLE sales(order_id, date, store_id, product_id, qty, amount, payment);
        """
    )
    db.executemany("INSERT INTO stores VALUES (?,?,?,?)", stores)
    db.executemany("INSERT INTO products VALUES (?,?,?,?)", products)
    db.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?)", sales)
    db.commit()
    db.close()
    return path


def make_kb(kb_dir: Path, files: dict) -> Path:
    """files: {文件名: 文本或字节}。"""
    kb_dir.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        target = kb_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return kb_dir


#: 一份最小但自洽的知识库：现行手册 + 别名词典 + 一份英文邮件 + 一份已废止旧版。
MINI_KB = {
    "KB-001_指标口径手册_v3.md": (
        "---\ndoc_id: KB-001\ntitle: 指标口径手册 v3\ntype: 手册\nstatus: 现行\n"
        "effective_from: 2026-05-01\n---\n"
        "# 指标口径手册 v3\n\n"
        "净营业额 = 销售行金额之和 + 退款行金额之和。\n"
        "有效订单数 = 销售行中不同 order_id 的个数。\n"
        "客单价 = 净营业额 ÷ 有效订单数，四舍五入保留 2 位小数。\n"
    ),
    "KB-002_指标口径手册_v2.md": (
        "---\ndoc_id: KB-002\ntitle: 指标口径手册 v2\ntype: 手册\nstatus: 已废止\n"
        "effective_from: 2025-09-01\nsuperseded_by: KB-001\n---\n"
        "# 指标口径手册 v2\n\n"
        "营业额 = 全部销售行金额之和，退款行在清洗阶段剔除。\n"
    ),
    "KB-003_商品与门店别名词典.md": (
        "---\ndoc_id: KB-003\ntitle: 商品与门店别名词典\ntype: 参考表\n---\n"
        "| 数据库写法 | 别名 | 门店编号 |\n|---|---|---|\n"
        "| 三文鱼poke | Salmon Poke、salmon | |\n"
        "| 牛肉poke | Beef Poke、beef | |\n"
        "| Super Souper | SS、汤面店 | S01 |\n"
        "| Makai Poke | MP | S02 |\n"
    ),
    "KB-013_退款政策_v2.md": (
        "---\ndoc_id: KB-013\ntitle: 退款政策 v2\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-15\n---\n"
        "# 退款政策 v2\n\n"
        "1. 门店订单在消费后 7 天内可以申请退款。\n"
        "2. 外卖订单在送达后 24 小时内提出，超过 24 小时不再受理。\n"
    ),
    "KB-022_Supplier_Email.txt": (
        "From: supplier@example.com\nTo: ops@example.com\n"
        "Subject: Salmon delivery of 2026-07-04 - reefer failure\n"
        "Date: Mon, 06 Jul 2026 09:12:00 +0800\n\n"
        "All 3 pallets of Salmon Poke were rejected.\n"
        "We will issue a credit note of CNY 8,600 against your July account.\n"
    ),
}

MINI_STORES = [
    ("S01", "Super Souper", "面馆", "城东"),
    ("S02", "Makai Poke", "轻食", "城西"),
]
MINI_PRODUCTS = [
    ("P01", "三文鱼poke", "主食", 38.0),
    ("P02", "牛肉poke", "主食", 42.0),
]


def mini_sales():
    """两店两商品、含退款、含重复行、含多行订单的最小账本。"""
    return [
        # 6 月：S01 卖三文鱼 2 单，牛肉 1 单（同一订单两行）
        ("o1", "2026-06-01", "S01", "P01", 2, "76.00", "微信"),
        ("o2", "2026-06-01", "S01", "P01", 1, "38.00", "现金"),
        ("o3", "2026-06-02", "S01", "P02", 1, "42.00", "微信"),
        ("o3", "2026-06-02", "S01", "P01", 1, "38.00", "微信"),
        # 完全重复行，应只留一条
        ("o2", "2026-06-01", "S01", "P01", 1, "¥38.00", "现金"),
        # 退款行：日期是退款当天
        ("o1", "2026-06-05", "S01", "P01", 1, "-38.00", "微信"),
        # 7 月：S02
        ("o4", "2026-07-10", "S02", "P01", 3, "114.00", "支付宝"),
        ("o5", "2026-07-11", "S02", "P02", 2, "84.00", "支付宝"),
        # 脏数据：日期无法解析、金额为空、数量为 0、脏外键
        ("o6", "2026-13-01", "S01", "P01", 1, "38.00", "微信"),
        ("o7", "2026-06-03", "S01", "P01", 1, "", "微信"),
        ("o8", "2026-06-03", "S01", "P01", 0, "38.00", "微信"),
        ("o9", "2026-06-03", "S99", "P01", 1, "38.00", "微信"),
        ("o10", "2026-06-03", "S01", "P99", 1, "38.00", "微信"),
    ]


@contextmanager
def _env(data_dir, kb_dir, var_dir, today: str = TODAY):
    """临时把环境变量切到指定目录，退出时原样还原。"""
    import os

    keys = ("DATA_DIR", "KB_DIR", "VAR_DIR", "TODAY",
            "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
    previous = {key: os.environ.get(key) for key in keys}
    os.environ["DATA_DIR"] = str(data_dir)
    os.environ["KB_DIR"] = str(kb_dir)
    os.environ["VAR_DIR"] = str(var_dir)
    os.environ["TODAY"] = today
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        os.environ.pop(key, None)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def build_service(data_dir, kb_dir, var_dir, today: str = TODAY):
    """在指定目录上新建一个 Service 实例。"""
    from kbqa.service import Service

    with _env(data_dir, kb_dir, var_dir, today):
        server._service = None
        return Service()


_SERVICE_CACHE: dict = {}


def cached_service(data_dir, kb_dir, var_dir, today: str = TODAY):
    """同一组目录只建一次，避免每个用例都重建索引。"""
    key = (str(data_dir), str(kb_dir), str(var_dir), today)
    if key not in _SERVICE_CACHE:
        _SERVICE_CACHE[key] = build_service(data_dir, kb_dir, var_dir, today)
    return _SERVICE_CACHE[key]


@contextmanager
def service_client(data_dir, kb_dir, var_dir, today: str = TODAY):
    """每次都新建 Service：用于「换数据 / 换知识库 / 损坏产物」这类需要重启的场景。"""
    # 和线上一样由首个请求初始化，才能真正测到启动异常的 HTTP 响应。
    server._service = None
    try:
        with _env(data_dir, kb_dir, var_dir, today):
            with TestClient(server.app, raise_server_exceptions=False) as http:
                yield http
    finally:
        server._service = None


@contextmanager
def cached_client(data_dir, kb_dir, var_dir, today: str = TODAY):
    server._service = cached_service(data_dir, kb_dir, var_dir, today)
    try:
        with TestClient(server.app, raise_server_exceptions=False) as http:
            yield http
    finally:
        server._service = None


@pytest.fixture(scope="session")
def mini_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("mini")
    data = root / "data"
    kb = root / "kb"
    var = root / "var"
    make_pos_db(data / "pos.db", MINI_STORES, MINI_PRODUCTS, mini_sales())
    make_kb(kb, MINI_KB)
    return {"root": root, "data": data, "kb": kb, "var": var}


@pytest.fixture
def mini(mini_root):
    """最小数据集 + 最小知识库 + 已经起好的服务。"""
    with cached_client(mini_root["data"], mini_root["kb"], mini_root["var"]) as http:
        yield dict(mini_root, http=http)


@pytest.fixture(scope="session")
def real_root(tmp_path_factory):
    var = tmp_path_factory.mktemp("real_var")
    return {"data": REAL_DATA_DIR, "kb": REAL_KB_DIR, "var": var}


@pytest.fixture
def real(real_root):
    """仓库自带的真实数据与知识库，产物写到临时目录。"""
    with cached_client(real_root["data"], real_root["kb"], real_root["var"]) as http:
        yield dict(real_root, http=http)
