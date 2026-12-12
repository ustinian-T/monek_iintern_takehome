"""第二轮逐日复核。只在临时目录加入第三版、重排编号和放置索引。"""

import argparse
import json
import shutil
import sys
import tempfile
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("starter", "starter/tests", "docs/ranking")]

from kbqa.retriever import build_retriever
from review_support import REAL_KB_DIR, TODAY
from sensitivity import rewrite
from test_policy_versions import RECHARGE, REFUNDS, TERMS, add_refund_version


def questions(day):
    # 按两份原政策和新增政策的条款手工划分有效期。不能用待测检索器反推期望。
    refund = "KB-012" if day < date(2026, 6, 15) else "KB-013"
    if day >= date(2026, 8, 1):
        refund = "KB-071"
    recharge = "KB-010" if day < date(2026, 7, 1) else "KB-011"
    for prefix in (
        day.isoformat(),
        f"今年{day.month}月{day.day}日",
        f"{day.year}年{day.month}月{day.day}日的时候",
    ):
        yield prefix + "外卖订单的退款期限是多久", refund, REFUNDS
        yield prefix + "外卖订单多久内可以退款", refund, REFUNDS
        yield prefix + "充500送多少", recharge, RECHARGE
        yield prefix + "单笔充值500元能送多少", recharge, RECHARGE


def check(kb, cache, mapping):
    today = date.fromisoformat(TODAY)
    engine = build_retriever(kb, cache, today)
    counts = {code: Counter() for code in sorted(TERMS)}
    start = date(2026, 1, 1)
    for offset in range((today - start).days + 1):
        for query, key, chain in questions(start + timedelta(days=offset)):
            result = engine.search(query, top_k=5, fill_from_index=True)
            # 检查含具体条款的片段，且前五中不能混入同一制度的其他真实版本。
            expected = mapping[key]
            versions = {mapping[doc] for doc in chain}
            found = {hit.doc_id for hit in result.ranked} & versions
            rank = next(
                (
                    i
                    for i, hit in enumerate(result.hits, 1)
                    if hit.doc_id == expected
                    and not hit.padded
                    and hit.score > 0
                    and TERMS[key] in hit.text
                ),
                None,
            )
            if not rank or found != {expected}:
                raise AssertionError(
                    (query, expected, [h.chunk_id for h in result.hits])
                )
            counts[key][rank] += 1
    return {
        "checked": sum(hist.total() for hist in counts.values()),
        "clause_ranks": {mapping[key]: counts[key] for key in counts},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        kb = shutil.copytree(REAL_KB_DIR, root / "three")
        add_refund_version(kb)
        cache = root / "index.json"
        runs = {"three": check(kb, cache, {key: key for key in TERMS})}
        for seed in (17, 83, 197):
            # 沿用前轮重编号和干扰文档生成器，复用缓存路径检验换库失效。
            other = root / str(seed)
            mapping = rewrite(kb, other, seed)
            runs[str(seed)] = check(other, cache, mapping)
    print({key: run["checked"] for key, run in runs.items()})
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(runs, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
