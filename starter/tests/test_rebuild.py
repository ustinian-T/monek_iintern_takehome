"""Independent ledger and rebuild checks. No answers from the public question file."""

import gc
import sqlite3
from datetime import date, timedelta
from itertools import combinations_with_replacement

import pytest
from fastapi.testclient import TestClient
from kbqa import config, rebuild, server
from kbqa.cleaning import build_clean_db
from kbqa.tools import DataTools

# Expected lines are expressed in cents, before deliberately dirtying the POS export.
# The same order can span products and days. Refund dates are independent.
LEDGER = [
    ("a", 0, "A", "X", 1, 100),
    ("a", 0, "A", "Y", 2, 150),
    ("b", 0, "B", "X", 1, 101),
    ("a", 2, "A", "X", 1, -500),
    ("a", 3, "A", "Y", 1, 40),
    ("r", 3, "B", "Y", 3, -301),
    ("c", 3, "B", "X", 1, 10),
]
DATES = [(date(2025, 12, 31) + timedelta(days=i)).isoformat() for i in range(5)]


def export(path, lines):
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE stores(store_id,store_name,category,district);
            INSERT INTO stores VALUES ('A','甲','店','东'),('B','乙','店','西');
            CREATE TABLE products(product_id,product_name,product_category,unit_price);
            INSERT INTO products VALUES ('X','茶','饮品',99),('Y','水','饮品',99);
            CREATE TABLE sales(order_id,date,store_id,product_id,qty,amount,payment);
        """)
        for order, day, store, product, qty, cents in lines:
            db.execute(
                "INSERT INTO sales VALUES (?,?,?,?,?,?,?)",
                (
                    order,
                    DATES[day],
                    " " + store.lower(),
                    product,
                    str(qty),
                    f"¥{cents / 100:.2f}",
                    "卡",
                ),
            )
        db.execute("INSERT INTO sales SELECT * FROM sales")
        db.execute(
            "INSERT INTO sales VALUES ('bad','2026-01-01','A','X','1',NULL,'卡')"
        )
    db.close()


def expected(lines):
    sales = [r for r in lines if r[-1] > 0]
    refunds = [r for r in lines if r[-1] < 0]
    n = len({r[0] for r in sales})
    refund = -sum(r[-1] for r in refunds)
    net = sum(r[-1] for r in sales) - refund
    # Round absolute cents using integer arithmetic, then restore the sign.
    mean = (
        None
        if not n
        else ((2 * abs(net) + n) // (2 * n)) * (-1 if net < 0 else 1) / 100
    )
    return {
        "net_revenue": net / 100,
        "refund_amount": refund / 100,
        "orders": n,
        "aov": mean,
        "qty": sum(r[-2] for r in sales) - sum(r[-2] for r in refunds),
    }


@pytest.fixture(scope="module")
def ledger(tmp_path_factory):
    root = tmp_path_factory.mktemp("ledger")
    export(root / "pos.db", reversed(LEDGER))
    build_clean_db(root / "pos.db", root / "clean.db")
    tools = DataTools(root / "clean.db")
    yield tools
    tools.close()


@pytest.mark.parametrize("store", [None, "A", "B", "unknown"])
@pytest.mark.parametrize("product", [None, "X", "Y", "unknown"])
def test_all_windows(ledger, store, product):
    selected = [r for r in LEDGER if store in (None, r[2]) and product in (None, r[3])]
    for lo, hi in combinations_with_replacement(range(len(DATES)), 2):
        args = DATES[lo], DATES[hi], store, product
        want = expected([r for r in selected if lo <= r[1] <= hi])
        actual = ledger.query_metrics(*args)
        assert {k: actual[k] for k in want} == want, args
        days = ledger.daily_metrics(*args)["days"]
        assert [d["date"] for d in days] == DATES[lo : hi + 1]
        for i, day in enumerate(days, lo):
            daily = expected([r for r in selected if r[1] == i])
            assert day == dict(
                date=DATES[i], **{k: daily[k] for k in ("net_revenue", "orders", "aov")}
            )


def test_negative_half_cent(ledger):
    assert ledger.query_metrics(DATES[3], DATES[3])["aov"] == -1.26


def test_replace_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setenv("VAR_DIR", str(tmp_path / "shared"))
    monkeypatch.setenv("LLM_API_KEY", "")
    for i, lines in enumerate((LEDGER[:1], LEDGER[1:2], [])):
        root = tmp_path / str(i)
        kb = root / "kb"
        kb.mkdir(parents=True)
        export(root / "pos.db", lines)
        before = (root / "pos.db").read_bytes()
        if lines:
            (kb / f"KB-{501 + i}.md").write_text(f"配送区域第{i}版", encoding="utf8")
        monkeypatch.setenv("DATA_DIR", str(root))
        monkeypatch.setenv("KB_DIR", str(kb))
        assert rebuild.main() == rebuild.main() == 0
        monkeypatch.setattr(server, "_service", None)
        with TestClient(server.app) as http:
            health = http.get("/api/health").json()
            assert health["valid_sales_rows"] == len(lines)
            assert health["kb_docs"] == health["kb_chunks"] == int(bool(lines))
            hits = http.post("/api/retrieve", json={"query": "配送区域"}).json()[
                "results"
            ]
            assert [h["doc_id"] for h in hits] == ([f"KB-{501 + i}"] if lines else [])
            total = http.get(
                "/api/metrics/summary", params={"start": DATES[0], "end": DATES[-1]}
            ).json()
            assert all(total[k] == v for k, v in expected(lines).items())
        assert (root / "pos.db").read_bytes() == before

        gc.collect()  # Release cyclic SQLite connections after TestClient stops on Windows.
