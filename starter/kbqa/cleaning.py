"""把原始 sales 导进 var/clean.db，指标都查这张表。"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP
from pathlib import Path
from typing import Iterable, Optional

from .storage import staged_file

#: KB-001 §2.2 接受的三种日期格式。第三种是旧 POS 导出，**日在前**。
_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_SLASH = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")
_DAY_FIRST = re.compile(r"^(\d{1,2})-(\d{1,2})-(\d{4})$")

#: KB-001 §2.3：去掉 `¥` 前缀与首尾空白后按数字解析。
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
# 只转换全角数字和金额标点，避免把圈号、上标等兼容字符误读为金额。
_WIDTH = str.maketrans("０１２３４５６７８９＋－．，￥", "0123456789+-.,¥")
_GROUPED = re.compile(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]*)?")
_ID_WIDTH = {i + 0xFEE0: i for i in range(48, 123) if chr(i).isalnum()}
_MAX_INT = 2**63 - 1

REMOVAL_REASONS = (
    "1_unparseable_date",
    "2_empty_amount",
    "3_qty_le_zero",
    "4_store_not_in_stores",
    "5_product_not_in_products",
    "6_duplicate_row",
    "zero_amount",
)


def normalise_id(value: Optional[str]) -> str:
    """KB-001 §2.1：去首尾空白并转大写。`s01`、`S01 `、` p06` 都是可恢复的写法。"""
    # 只折叠全角字母数字，维表和销售行使用同一键，不把圈号等符号转成编号。
    return str(value or "").strip().translate(_ID_WIDTH).upper()


def parse_date(value: Optional[str]) -> Optional[date]:
    """KB-001 §2.2：三种格式，`DD-MM-YYYY` 日在前。解析不了的返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    for pattern, order in ((_ISO, "ymd"), (_SLASH, "ymd"), (_DAY_FIRST, "dmy")):
        match = pattern.match(text)
        if not match:
            continue
        a, b, c = (int(part) for part in match.groups())
        year, month, day = (a, b, c) if order == "ymd" else (c, b, a)
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def parse_amount(value: Optional[str], *, report=None) -> tuple[Optional[int], str]:
    """返回 (分, 状态)。状态取值：`ok`、`empty`、`bad`。

    KB-001 §2.3 与 §3.2：`¥38.00` 与 `38.00` 是同一个金额；空金额直接剔除，**不回填**。
    """
    text = "" if value is None else str(value).strip()
    if not text:
        return None, "empty"
    # 只去掉一个前缀。删除所有符号会把损坏的 1¥2 悄悄改成 12。
    text = text.translate(_WIDTH)
    original = text
    # 逐层识别会计记号。尾负号和括号已表达负数，不能再接受第二个符号。
    text = text.removesuffix("元").rstrip()
    accounting = text.endswith("-") or (text.startswith("(") and text.endswith(")"))
    if accounting:
        text = (text[:-1] if text.endswith("-") else text[1:-1]).strip()
        if "+" in text or "-" in text:
            return None, "bad"
    text = re.sub(r"^([+-])\s+¥", r"\1¥", text)
    if text.startswith("¥"):
        text = text[1:].strip()
    elif text.startswith(("-¥", "+¥")):
        text = text[0] + text[2:].strip()
    if accounting:
        text = "-" + text
    if _GROUPED.fullmatch(text):
        text = text.replace(",", "")
    if not _NUMBER.fullmatch(text):
        return None, "bad"
    try:
        # 先直接量化到分，避免长小数先乘 100 时被上下文精度舍入到半分。
        exact = Decimal(text)
        rounded = exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        cents = int(rounded * 100)
        if abs(cents) > _MAX_INT:
            return None, "bad"
    except (DecimalException, ValueError):
        return None, "bad"
    # 单独统计精度损失，避免把仍被保留的行混入剔除原因。
    if report is not None and exact != rounded:
        report.rounded_amounts += 1
    if report is not None and (accounting or original.endswith("元") or re.match(r"^[+-]\s+¥", original)):
        report.note_recovered_amount += 1
    return cents, "ok"


def parse_qty(value: Optional[str]) -> Optional[int]:
    """KB-001 §2.4：按整数解析。解析不了的按 0 处理，会被 §3.3 剔除。"""
    text = "" if value is None else str(value).strip()
    text = text.translate(_WIDTH)
    if not _NUMBER.fullmatch(text):
        return None
    # 先检查是否为整数再转换，避免 int 将小数数量截断成合法销售。
    number = Decimal(text)
    if number != number.to_integral_value() or abs(number) > _MAX_INT:
        return None
    return int(number)


@dataclass
class CleaningReport:
    raw_rows: int = 0
    kept_rows: int = 0
    kept_sales_rows: int = 0
    kept_refund_rows: int = 0
    removed: dict[str, int] = field(default_factory=lambda: {k: 0 for k in REMOVAL_REASONS})
    note_unparseable_amount: int = 0
    rounded_amounts: int = 0
    note_missing_order_id: int = 0
    note_recovered_amount: int = 0

    def as_dict(self) -> dict:
        return {
            **{k: v for k, v in (("note_missing_order_id", self.note_missing_order_id),
                                  ("note_recovered_amount", self.note_recovered_amount)) if v},
            **({"rounded_amounts": self.rounded_amounts} if self.rounded_amounts else {}),
            "raw_rows": self.raw_rows,
            "removed": dict(self.removed, note_unparseable_amount=self.note_unparseable_amount),
            "kept_rows": self.kept_rows,
            "kept_sales_rows": self.kept_sales_rows,
            "kept_refund_rows": self.kept_refund_rows,
        }


def open_readonly(path: Path) -> sqlite3.Connection:
    """只读连接。"""
    # 让井号、百分号和空格按路径字符传给 SQLite，避免 URI 被截断。
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def clean_rows(
    rows: Iterable[sqlite3.Row],
    store_ids: set[str],
    product_ids: set[str],
) -> tuple[list[tuple], CleaningReport]:
    """KB-001 §3：按顺序剔除，最后按七个规范化字段去重。"""
    report = CleaningReport()
    seen: set[tuple] = set()
    kept: list[tuple] = []
    for row in rows:
        report.raw_rows += 1
        day = parse_date(row["date"])
        if day is None:
            report.removed["1_unparseable_date"] += 1
            continue
        cents, status = parse_amount(row["amount"], report=report)
        if status != "ok":
            report.removed["2_empty_amount"] += 1
            if status == "bad":
                report.note_unparseable_amount += 1
            continue
        qty = parse_qty(row["qty"])
        if qty is None or qty <= 0:
            report.removed["3_qty_le_zero"] += 1
            continue
        store_id = normalise_id(row["store_id"])
        if store_id not in store_ids:
            report.removed["4_store_not_in_stores"] += 1
            continue
        product_id = normalise_id(row["product_id"])
        if product_id not in product_ids:
            report.removed["5_product_not_in_products"] += 1
            continue
        order_id = str(row["order_id"] or "").strip()
        payment = str(row["payment"] or "").strip()
        # 同一单的不同商品、支付方式或后续退款都是真实明细，仅合并七列完全相同的行。
        key = (order_id, day.isoformat(), store_id, product_id, qty, cents, payment)
        if cents == 0:
            # KB-001 §4 and health count only positive sales and negative refunds.
            report.removed["zero_amount"] += 1
            continue
        if key in seen:
            report.removed["6_duplicate_row"] += 1
            continue
        seen.add(key)
        kept.append(key + (1 if cents < 0 else 0,))
    report.kept_rows = len(kept)
    report.kept_refund_rows = sum(1 for row in kept if row[-1])
    report.kept_sales_rows = report.kept_rows - report.kept_refund_rows
    # 七列去重完成后才编号，先保留所有真实编号，避免与稍后出现的真实订单合并。
    occupied = {row[0] for row in kept}
    serial = 0
    for i, row in enumerate(kept):
        if not row[0]:
            while True:
                serial += 1
                key = f"__missing__-{serial:04d}"
                if key not in occupied:
                    break
            kept[i] = (key, *row[1:])
            report.note_missing_order_id += 1
    return kept, report


_SCHEMA = """
CREATE TABLE stores (store_id TEXT PRIMARY KEY, store_name TEXT, category TEXT, district TEXT);
CREATE TABLE products (product_id TEXT PRIMARY KEY, product_name TEXT,
                       product_category TEXT, unit_price REAL);
CREATE TABLE sales_clean (
    order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
    qty INTEGER, amount_cents INTEGER, payment TEXT, is_refund INTEGER
);
CREATE INDEX idx_clean_date ON sales_clean(date);
CREATE INDEX idx_clean_store ON sales_clean(store_id);
CREATE INDEX idx_clean_product ON sales_clean(product_id);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _dimensions(rows, table):
    # 与销售行使用同一关联键。编号决定销售归属，名称冲突也不应丢掉交易。
    unique = {}
    for raw, *values in rows:
        key = normalise_id(raw)
        row = (key, *values)
        if not key:
            logging.getLogger(__name__).warning("%s 跳过空编号", table)
            continue
        if unique.setdefault(key, row) != row:
            logging.getLogger(__name__).warning("%s 编号 %s 内容冲突，保留首条，请核对源库", table, key)
    return list(unique.values())


def _fingerprint(source):
    # 版本随清洗口径变化。WAL 可能包含尚未写回主文件的已提交销售。
    digest = hashlib.sha256(b"clean-v4")
    for path in (source, source.with_name(source.name + "-wal")):
        try:
            with path.open("rb") as stream:
                # 第一次只读连接也可能创建空 WAL，它和不存在的 WAL 表示相同数据。
                if path != source and not stream.peek(1):
                    continue
                digest.update(hashlib.file_digest(stream, "sha256").digest())
        except FileNotFoundError:
            if path == source:
                raise
    return digest.hexdigest()


def cache_current(source, target):
    # 只在启动时校验。旧格式、损坏文件或缺失的表均可由只读源库恢复。
    if not target.is_file():
        return False
    fingerprint = _fingerprint(source)
    try:
        with closing(open_readonly(target)) as db:
            meta = dict(db.execute("SELECT key,value FROM meta"))
            if meta.get("fingerprint") != fingerprint:
                return False
            db.execute("SELECT store_id,store_name,category,district FROM stores LIMIT 0")
            db.execute("SELECT product_id,product_name,product_category,unit_price FROM products LIMIT 0")
            db.execute("SELECT order_id,date,store_id,product_id,qty,amount_cents,payment,is_refund FROM sales_clean LIMIT 0")
            report = json.loads(meta["cleaning_report"])
            return (isinstance(report, dict) and CleaningReport().as_dict().keys() <= report.keys()
                    and db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                    and db.execute("SELECT count(*) FROM sales_clean").fetchone()[0] == report["kept_rows"])
    except (sqlite3.DatabaseError, KeyError, ValueError, TypeError):
        return False


def build_clean_db(source: Path, target: Path) -> CleaningReport:
    """从只读的源库重建清洗表。返回清洗台账，供 `/api/health` 与数据质量面板使用。"""
    if not source.exists():
        raise FileNotFoundError("找不到源数据库：%s" % source)
    # 配错输出路径也不能覆盖原始 POS。samefile 同时检查硬链接。
    if target.exists() and source.samefile(target):
        raise ValueError("清洗输出不能与原始数据库相同")
    fingerprint = _fingerprint(source)
    src = open_readonly(source)
    try:
        # 三张表必须来自同一个读取快照。
        src.execute("BEGIN")
        stores = [tuple(r) for r in src.execute("SELECT store_id, store_name, category, district FROM stores")]
        products = [
            tuple(r)
            for r in src.execute(
                "SELECT product_id, product_name, product_category, unit_price FROM products"
            )
        ]
        stores = _dimensions(stores, "stores")
        products = _dimensions(products, "products")
        rows, report = clean_rows(
            src.execute("SELECT order_id, date, store_id, product_id, qty, amount, payment FROM sales"),
            {normalise_id(s[0]) for s in stores},
            {normalise_id(p[0]) for p in products},
        )
    finally:
        src.close()

    # 维表冲突或磁盘写入失败时仍保留旧库，避免服务读到只建了一半的表。
    with staged_file(target) as pending:
        _write_clean_db(pending, source, stores, products, rows, report, fingerprint)
        if fingerprint != _fingerprint(source):
            raise RuntimeError("重建期间源库发生变化，请重试")
    return report


def _write_clean_db(target, source, stores, products, rows, report, fingerprint):
    out = sqlite3.connect(target)
    try:
        out.executescript(_SCHEMA)
        out.executemany("INSERT INTO stores VALUES (?,?,?,?)", stores)
        out.executemany("INSERT INTO products VALUES (?,?,?,?)", products)
        out.executemany("INSERT INTO sales_clean VALUES (?,?,?,?,?,?,?,?)", rows)
        out.execute(
            "INSERT INTO meta VALUES ('cleaning_report', ?)",
            (json.dumps(report.as_dict(), ensure_ascii=False),),
        )
        out.execute("INSERT INTO meta VALUES ('source_db', ?)", (source.name,))
        out.execute("INSERT INTO meta VALUES ('fingerprint', ?)", (fingerprint,))
        out.commit()
    finally:
        out.close()
