"""独立对账。真实数据从 CSV 读，合成数据先生成标准账本，再注入重复与错误。"""

import argparse
import csv
import json
import random
import sqlite3
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "starter"))
from kbqa.cleaning import build_clean_db  # noqa: E402
from kbqa.tools import DataTools  # noqa: E402


def read_csv(name):
    with (ROOT / "data" / name).open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def reference():
    # 不调用服务的解析函数。日期用标准库格式解析，整行集合去重。
    stores = {r["store_id"].strip().upper() for r in read_csv("stores.csv")}
    products = {r["product_id"].strip().upper() for r in read_csv("products.csv")}
    rows = set()
    raw = 0
    for r in read_csv("sales.csv"):
        raw += 1
        s, p = r["store_id"].strip().upper(), r["product_id"].strip().upper()
        if s not in stores or p not in products:
            continue
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y"):
            try:
                day = datetime.strptime(r["date"].strip(), fmt).date().isoformat()
                break
            except ValueError:
                pass
        else:
            continue
        try:
            qty = Decimal(r["qty"])
            amount = Decimal(
                r["amount"].strip().removeprefix("¥").removeprefix("￥").strip()
            )
            cents = int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            if qty <= 0 or int(qty) != qty or cents == 0:
                continue
        except (ValueError, InvalidOperation, OverflowError):
            continue
        rows.add(
            (r["order_id"].strip(), day, s, p, int(qty), cents, r["payment"].strip())
        )
    return raw, rows, sorted(stores), sorted(products)


def totals(lines):
    # 先分开销售和退款。用整除和余数独立检查半分舍入，包含负客单价。
    paid = [r for r in lines if r[5] > 0]
    returned = [r for r in lines if r[5] < 0]
    refund = -sum(r[5] for r in returned)
    net = sum(r[5] for r in paid) - refund
    orders = len({r[0] for r in paid})
    mean = None
    if orders:
        whole, rem = divmod(abs(net), orders)
        mean = (whole + int(rem * 2 >= orders)) * (-1 if net < 0 else 1) / 100
    return dict(
        net_revenue=net / 100,
        refund_amount=refund / 100,
        orders=orders,
        aov=mean,
        qty=sum(r[4] for r in paid) - sum(r[4] for r in returned),
    )


def synthetic(path, seed):
    rng = random.Random(seed)
    stores = [f"T{seed}{i}" for i in range(rng.randint(1, 5))]
    products = [f"Q{seed}{i}" for i in range(rng.randint(2, 8))]
    start = rng.choice([date(2024, 2, 25), date(2025, 12, 24), date(2026, 6, 1)])
    rows = set()
    raw = []
    for i in range(300):
        day = start + timedelta(days=rng.randrange(18))
        s, p = rng.choice(stores), rng.choice(products)
        order = str(rng.randrange(100))
        qty = rng.randint(1, 7)
        cents = rng.randint(1, 15000) * (-1 if rng.random() < (seed % 5) / 4 else 1)
        pay = rng.choice(["卡", "现金", "移动"])
        rows.add((order, day.isoformat(), s, p, qty, cents, pay))
        fmt = rng.choice(["%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y"])
        amount = rng.choice(["", "¥", "￥"]) + f"{Decimal(cents) / 100:.2f}"
        line = [
            order,
            day.strftime(fmt),
            " " + s.lower(),
            p.lower() + " ",
            str(qty),
            " " + amount + " ",
            pay,
        ]
        raw.append(line)
        if i % 3 == 0:
            raw.append(
                [order, day.isoformat(), s, p, str(qty), str(Decimal(cents) / 100), pay]
            )
        # 每个污染副本至少违反一条规则，不能出现在期望集合里。
        bad = line.copy()
        field, value = rng.choice(
            [
                (1, "2026-02-30"),
                (2, "unknown"),
                (3, None),
                (4, "0"),
                (4, "-1"),
                (4, "1.5"),
                (5, None),
                (5, "NaN"),
                (5, "1¥2"),
                (5, "0"),
            ]
        )
        bad[field] = value
        raw.append(bad)
    rng.shuffle(raw)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE stores(store_id,store_name,category,district);
        CREATE TABLE products(product_id,product_name,product_category,unit_price);
        CREATE TABLE sales(order_id,date,store_id,product_id,qty,amount,payment);
        """)
        db.executemany(
            "INSERT INTO stores VALUES (?, '店','类','区')", [(s,) for s in stores]
        )
        db.executemany(
            "INSERT INTO products VALUES (?, '品','类',999)", [(p,) for p in products]
        )
        db.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?)", raw)
        db.commit()
    return len(raw), rows, stores, products


def verify(source, target, expected, seed=None):
    raw, rows, stores, products = expected
    report = build_clean_db(source, target)
    tools = DataTools(target)
    try:
        # 比对七列和退款标记，另验行数，防止集合比较漏掉重复写入。
        actual = {tuple(r) for r in tools.conn.execute("SELECT * FROM sales_clean")}
        want = {r + (int(r[5] < 0),) for r in rows}
        assert actual == want, (seed, list(want - actual)[:2], list(actual - want)[:2])
        assert report.raw_rows == raw == sum(report.removed.values()) + len(rows)
        assert tools.valid_sales_rows() == len(rows)
        first = date.fromisoformat(min(r[1] for r in rows)) - timedelta(days=1)
        last = date.fromisoformat(max(r[1] for r in rows)) + timedelta(days=1)
        dates = [
            (first + timedelta(days=i)).isoformat()
            for i in range((last - first).days + 1)
        ]
        # 每行分别属于全店、单店、单品和交叉筛选，避免用服务 SQL 生成期望结果。
        groups = defaultdict(lambda: defaultdict(list))
        for r in rows:
            for key in product((None, r[2]), (None, r[3])):
                groups[key][r[1]].append(r)
        rng = random.Random(seed if seed is not None else 314)
        summaries = daily_records = daily_queries = 0
        for s, p in product([None, *stores, "unknown"], [None, *products, "unknown"]):
            by_day = groups[s, p]
            daily = tools.daily_metrics(dates[0], dates[-1], s, p)["days"]
            assert [d["date"] for d in daily] == dates, (seed, s, p)
            daily_queries += 1
            for d in daily:
                t = totals(by_day[d["date"]])
                assert all(d[k] == t[k] for k in ("net_revenue", "orders", "aov")), (
                    seed,
                    s,
                    p,
                    d,
                    t,
                )
                daily_records += 1
            # 真实账本逐日核对完整五项，再覆盖每月、全期和随机跨日窗口。
            windows = {(0, len(dates) - 1)}
            if seed is None:
                windows.update((i, i) for i in range(len(dates)))
                for month in {d[:7] for d in dates}:
                    indices = [i for i, d in enumerate(dates) if d.startswith(month)]
                    windows.add((min(indices), max(indices)))
            for _ in range(12):
                windows.add(tuple(sorted(rng.sample(range(len(dates)), 2))))
            for lo, hi in sorted(windows):
                t = totals([r for d in dates[lo : hi + 1] for r in by_day[d]])
                result = tools.query_metrics(dates[lo], dates[hi], s, p)
                assert all(result[k] == v for k, v in t.items()), (seed, result, t)
                summaries += 1
        return dict(
            seed=seed,
            raw=raw,
            kept=len(rows),
            stores=len(stores),
            products=len(products),
            start=dates[0],
            end=dates[-1],
            summaries=summaries,
            daily_queries=daily_queries,
            daily_records=daily_records,
            removed=report.removed,
            passed=True,
        )
    finally:
        tools.close()


def main():
    if not __debug__:
        raise RuntimeError("Run without -O so assertions are active")
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--seeds", type=int, default=64)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("seeds must be positive")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        root = Path(temp)
        # 每轮复用输出目录，能发现上一轮数据残留。
        target = root / "clean.db"
        real = verify(ROOT / "data/pos.db", target, reference())
        print(real, flush=True)
        runs = []
        for seed in range(args.seeds):
            source = root / f"{seed}.db"
            runs.append(verify(source, target, synthetic(source, seed), seed))
    totals_by_field = {
        k: sum(r[k] for r in runs)
        for k in ("raw", "kept", "summaries", "daily_queries", "daily_records")
    }
    print(totals_by_field)
    args.output.write_text(
        json.dumps(dict(real=real, synthetic=totals_by_field, runs=runs), indent=2)
        + "\n",
        encoding="utf8",
    )


if __name__ == "__main__":
    main()
