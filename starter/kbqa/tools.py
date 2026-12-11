"""指标查询，全部走清洗表。"""

from __future__ import annotations

import sqlite3
import threading
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Iterator, Optional

from .cleaning import normalise_id, open_readonly

METRIC_FIELDS = ("net_revenue", "refund_amount", "orders", "aov", "qty")


def yuan(cents: int) -> float:
    """分转元，保留 2 位小数。"""
    return float(Decimal(cents) / 100)


def round2(value: Decimal) -> float:
    """四舍五入保留 2 位（KB-001 §4 的客单价口径，不用银行家舍入）。"""
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


class _WideSum:
    """SQLite 的 SUM 溢出时，用 Python 整数累计分，文本返回以跨过 64 位接口。"""

    def __init__(self):
        self.total = 0

    def step(self, value):
        if value is not None:
            self.total += int(value)

    def finalize(self):
        return str(self.total)


class DataTools:
    """清洗表之上的一组只读工具。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        # SQLite 连接绑定线程，而 FastAPI 的同步接口跑在线程池里，
        # 所以每个线程各持一条只读连接。
        self._local = threading.local()

    # -- 基础设施 ---------------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = open_readonly(self.db_path)
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def _where(self, start: str, end: str, store_id=None, product_id=None) -> tuple[str, list]:
        # 闭区间：两端都要算进去。
        clause = ["date >= ?", "date <= ?"]
        params: list[Any] = [start, end]
        if store_id:
            clause.append("store_id = ?")
            # 筛选参数与入库主键采用相同的全角归一规则。
            params.append(normalise_id(store_id))
        if product_id:
            clause.append("product_id = ?")
            params.append(normalise_id(product_id))
        return " AND ".join(clause), params

    # -- 元信息 -----------------------------------------------------------------

    def cleaning_report(self) -> dict:
        row = self.conn.execute("SELECT value FROM meta WHERE key='cleaning_report'").fetchone()
        import json

        return json.loads(row[0]) if row else {}

    def valid_sales_rows(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM sales_clean").fetchone()[0])

    def stores(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM stores ORDER BY store_id")]

    def products(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM products ORDER BY product_id")]

    def data_period(self) -> dict:
        row = self.conn.execute("SELECT MIN(date), MAX(date) FROM sales_clean").fetchone()
        return {"start": row[0], "end": row[1]}

    # -- 指标 -------------------------------------------------------------------

    def _metric_rows(self, sql: str, params: list) -> list[sqlite3.Row]:
        # 常规查询保留 SQLite 原生速度。溢出可能直到读取后面的日期才发生，
        # 因此在同一个保护范围内取完结果，失败后整条查询重算，避免返回半份日表。
        try:
            return self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if str(exc) != "integer overflow":
                raise
        self.conn.create_aggregate("wide_sum", 1, _WideSum)
        # 只替换下方固定 SQL 的聚合函数名，所有用户输入仍用绑定参数。
        return self.conn.execute(sql.replace("SUM(", "wide_sum("), params).fetchall()

    # 汇总、逐日和排名使用同一组聚合，避免有一条路径遗漏退款或订单去重。
    _METRICS = """COALESCE(SUM(amount_cents), 0),
                   COALESCE(SUM(CASE WHEN is_refund=1 THEN amount_cents END), 0),
                   COUNT(DISTINCT CASE WHEN is_refund=0 THEN order_id END),
                   COALESCE(SUM(CASE WHEN is_refund=1 THEN -qty ELSE qty END), 0)"""

    @staticmethod
    def _metrics(row):
        net_cents, refund_cents, orders, qty = int(row[0]), int(row[1]), int(row[2]), int(row[3])
        aov = round2(Decimal(net_cents) / 100 / orders) if orders else None
        return {
            "net_revenue": yuan(net_cents),
            "refund_amount": yuan(-refund_cents),
            "orders": orders,
            "aov": aov,
            "qty": qty,
        }

    def query_metrics(self, start: str, end: str, store_id=None, product_id=None, windows=None,
                      store_ids=None, product_ids=None) -> dict:
        where, params = self._where(start, end, store_id, product_id)
        # 多对象合计在明细集合上去重。相加各店订单数或平均各店客单价都会失真。
        for field, ids in (("store_id", store_ids), ("product_id", product_ids)):
            if ids is not None:
                where += f" AND {field} IN (" + ",".join("?" for _ in ids) + ")"
                params.extend(normalise_id(value) for value in ids)
        if windows:
            where += " AND (" + " OR ".join("date BETWEEN ? AND ?" for _ in windows) + ")"
            params.extend(value for window in windows for value in window)
        row = self._metric_rows(f"SELECT {self._METRICS} FROM sales_clean WHERE {where}", params)[0]
        return {"start": start, "end": end, "store_id": store_id, "product_id": product_id,
                **self._metrics(row)}

    def daily_metrics(self, start: str, end: str, store_id=None, product_id=None, metric=None) -> dict:
        days = self.iter_daily(start, end, store_id, product_id, metric)
        if metric is None:
            return {"days": list(days)}
        # chat 只请求一个指标。连续相同值用闭区间记录，长串零日也能完整回放。
        ranges = []
        for day in days:
            if ranges and ranges[-1][metric] == day[metric]:
                ranges[-1]["through"] = day["date"]
            else:
                ranges.append({"date": day["date"], metric: day[metric]})
        return {"days": ranges}

    def iter_daily(self, start: str, end: str, store_id=None, product_id=None, metric=None) -> Iterator[dict]:
        where, params = self._where(start, end, store_id, product_id)
        rows = self._metric_rows(
            f"SELECT date, {self._METRICS} FROM sales_clean WHERE {where} GROUP BY date", params
        )
        found = {r[0]: self._metrics(r[1:]) for r in rows}
        return self._calendar_rows(start, end, found, metric)

    @staticmethod
    def _calendar_rows(start, end, found, metric):
        cursor = date.fromisoformat(start)
        last = date.fromisoformat(end)
        # 公开日表有固定字段；chat 可另外点选销量或退款。
        fields = dict.fromkeys(("net_revenue", "orders", "aov", metric))
        empty = {"net_revenue": 0.0, "refund_amount": 0.0, "qty": 0, "orders": 0, "aov": None}
        while cursor <= last:
            key = cursor.isoformat()
            values = found.get(key, empty)
            yield {"date": key, **{field: values[field] for field in fields if field}}
            if cursor == last:
                break
            cursor += timedelta(days=1)

    def payment_mix(self, start: str, end: str, store_id=None, product_id=None) -> dict:
        """各支付方式的订单数、金额与占比。"""
        where, params = self._where(start, end, store_id, product_id)
        rows = self._metric_rows(
            """
            SELECT payment,
                   COUNT(DISTINCT CASE WHEN is_refund=0 THEN order_id END),
                   COALESCE(SUM(amount_cents), 0),
                   COALESCE(SUM(CASE WHEN is_refund=0 THEN qty ELSE -qty END), 0)
            FROM sales_clean WHERE %s GROUP BY payment
            """
            % where,
            params,
        )
        total = self.query_metrics(start, end, store_id, product_id)
        total_orders = total["orders"]
        total_net = total["net_revenue"]
        payments = {}
        for payment, orders, cents, qty in rows:
            payments[payment] = {
                "orders": int(orders),
                "qty": int(qty),
                "net_revenue": yuan(int(cents)),
                "share_orders": round(orders / total_orders, 6) if total_orders else 0.0,
                "share_revenue": round(yuan(int(cents)) / total_net, 6) if total_net else 0.0,
            }
        return {
            "start": start,
            "end": end,
            "store_id": store_id,
            "total_orders": total_orders,
            "total_net_revenue": total_net,
            "payments": payments,
        }

    @staticmethod
    def _sort_metrics(rows, metric, ascending, identity):
        # 并列按标识稳定展示，空客单价始终排在有观测值之后。
        rows.sort(key=lambda r: (r[metric] is None, (1 if ascending else -1) * (r[metric] or 0), r[identity]))

    def top_products(self, start: str, end: str, store_id=None, limit: int = 10,
                     metric="net_revenue", ascending=False, product_id=None) -> dict:
        where, params = self._where(start, end, store_id, product_id)
        rows = self._metric_rows(
            f"SELECT product_id, {self._METRICS} FROM sales_clean WHERE {where} GROUP BY product_id", params
        )
        products = {r["product_id"]: r for r in self.products()}
        items = [{"product_id": r[0], "product_name": products[r[0]]["product_name"],
                  "product_category": products[r[0]]["product_category"], **self._metrics(r[1:])} for r in rows]
        self._sort_metrics(items, metric, ascending, "product_id")
        winners = [item["product_name"] for item in items if item[metric] is not None and item[metric] == items[0][metric]]
        return {"start": start, "end": end, "store_id": store_id, "products": items[:max(1, limit)],
                "winners": winners}

    def by_store(self, start: str, end: str, product_id=None, metric="net_revenue", ascending=False) -> dict:
        stores = []
        for store in self.stores():
            metrics = self.query_metrics(start, end, store["store_id"], product_id)
            metrics.update(
                store_name=store["store_name"],
                category=store["category"],
                district=store["district"],
            )
            stores.append(metrics)
        # 空客单价不能参与最高/最低判断，并列按门店编号稳定返回。
        self._sort_metrics(stores, metric, ascending, "store_id")
        return {"start": start, "end": end, "stores": stores}

    def by_store_category(self, start: str, end: str, metric="net_revenue", ascending=False,
                          store_id=None, product_id=None) -> dict:
        groups: dict[str, list] = {}
        for store in self.stores():
            if store_id is None or store_id == store["store_id"]:
                groups.setdefault(store["category"], []).append(store["store_id"])
        items = []
        for category, members in groups.items():
            metrics = self.query_metrics(start, end, store_ids=members, product_id=product_id)
            items.append({"category": category, "stores": members, **{k: metrics[k] for k in METRIC_FIELDS}})
        self._sort_metrics(items, metric, ascending, "category")
        return {"start": start, "end": end, "categories": items}

    def first_sale_date(self, product_id: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT MIN(date) FROM sales_clean WHERE product_id = ? AND is_refund = 0",
            (product_id.strip().upper(),),
        ).fetchone()
        return row[0] if row and row[0] else None

    def unit_price_check(self, product_id: str, start: str, end: str, store_id=None) -> dict:
        """实收单价 vs 维表建档价（KB-001 §5.3 的维表滞后）。

        同一天不同门店可能卖不同的价（活动只在一家店做），所以按门店也拆一份。
        """
        product_id = (product_id or "").strip().upper()
        params: list = [product_id, start, end]
        clause = ""
        if store_id:
            clause = " AND store_id = ?"
            # 筛选参数与入库主键采用相同的全角归一规则。
            params.append(normalise_id(store_id))
        rows = self.conn.execute(
            """
            SELECT date, amount_cents, qty, store_id FROM sales_clean
            WHERE product_id = ? AND is_refund = 0 AND qty > 0 AND date >= ? AND date <= ?%s
            ORDER BY date
            """
            % clause,
            params,
        ).fetchall()
        prices: dict[str, int] = {}
        by_store: dict[str, dict[str, int]] = {}
        latest_prices = set()
        latest_date = None
        for day, cents, qty, store in rows:
            price = round2(Decimal(cents) / Decimal(qty) / 100)
            key = "%.2f" % price
            prices[key] = prices.get(key, 0) + 1
            bucket = by_store.setdefault(store, {})
            bucket[key] = bucket.get(key, 0) + 1
            # 源库只有交易日期，同一天内不能挑一行当成唯一的“最近价格”。
            if latest_date != day:
                latest_date = day
                latest_prices.clear()
            latest_prices.add(price)
        table_price = None
        row = self.conn.execute(
            "SELECT unit_price FROM products WHERE product_id = ?", (product_id,)
        ).fetchone()
        if row:
            table_price = float(row[0])
        return {
            "product_id": product_id,
            "start": start,
            "end": end,
            "store_id": store_id,
            "observed_unit_prices": prices,
            "by_store": by_store if len(prices) > 1 else {},
            "rows": len(rows),
            "latest_prices": sorted(latest_prices),
            "latest_price": next(iter(latest_prices)) if len(latest_prices) == 1 else None,
            "latest_date": latest_date,
            "table_unit_price": table_price,
        }

    def compare_periods(
        self,
        start_a: str,
        end_a: str,
        start_b: str,
        end_b: str,
        store_id=None,
        product_id=None,
        metric=None,
    ) -> dict:
        """比较两个区间的全部指标：B 相对 A 的涨跌。"""
        first = self.query_metrics(start_a, end_a, store_id, product_id)
        second = self.query_metrics(start_b, end_b, store_id, product_id)
        deltas = {}
        if metric is not None:
            # 对比多个主体时，每份证据只需承载所问指标。
            first, second = ({metric: row[metric]} for row in (first, second))
        for field in ((metric,) if metric is not None else METRIC_FIELDS):
            before, after = first.get(field), second.get(field)
            if before is None or after is None:
                deltas[field] = {"delta": None, "pct": None, "direction": "未知"}
                continue
            delta = round(after - before, 2)
            deltas[field] = {
                "delta": delta,
                "pct": round(delta / before * 100, 2) if before else None,
                "direction": "涨" if delta > 0 else ("跌" if delta < 0 else "持平"),
            }
        return {"period_a": first, "period_b": second, "delta": deltas}
