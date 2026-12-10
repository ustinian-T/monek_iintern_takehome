"""替换真实目录的副本，再生成内容不同的微型知识库。所有写入都在临时目录。"""

import argparse
import json
import random
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "starter"), str(ROOT / "docs/ranking")]
from check_support import check  # noqa: E402
from kbqa.index import load_index  # noqa: E402
from kbqa.retriever import Retriever  # noqa: E402
from sensitivity import rewrite  # noqa: E402


def engines(kb, cache):
    # 所有轮次复用同一个缓存路径，第一次必须识别替换，第二次必须能回读。
    return [Retriever(load_index(kb, cache), date(2026, 9, 1)) for _ in range(2)]


def retrieve(engine, query):
    return [
        h.as_result() for h in engine.search(query, top_k=5, fill_from_index=True).hits
    ]


def replacement(kb, cache, seed):
    mapping = rewrite(ROOT / "knowledge_base", kb, seed)
    cold, warm = engines(kb, cache)
    rows = check(lambda q: retrieve(cold, q), mapping)
    assert rows == check(lambda q: retrieve(warm, q), mapping)
    return rows


def generated(kb, cache, seed):
    # 编号、日期、数值和文件顺序随种子改变。预期从生成变量取得，不读取检索结果生成标签。
    rng = random.Random(seed)
    ids = [f"KB-{n}" for n in rng.sample(range(100, 990), 8)]
    old, new, note, letter, hours, noise, quota, policy = ids
    site = rng.choice(["青禾书社", "风铃工坊", "云湖展厅", "临江艺馆"])
    previous, now, amount, capacity, deadline = rng.sample(range(11, 29), 5)
    clock = f"{rng.randint(16, 22)}:{rng.choice(['05', '25', '45'])}"
    weekday = rng.choice("一二三四五六")
    docs = [
        (
            old,
            "md",
            f"---\nsuperseded_by: {new}\n---\n器材寄存旧版收费 {previous} 元。",
        ),
        (
            new,
            "md",
            f"---\neffective_from: 2026-09-01\n---\n器材寄存现行收费 {now} 元。",
        ),
        (note, "md", f"# 展柜破损\n展柜破损赔付金额详见 {letter}。"),
        (letter, "txt", f"Settlement letter\n\nCredit issued: USD {amount}."),
        (
            hours,
            "html",
            f"<title>{site}</title><p>{site}周{weekday}延长至 {clock}。</p>",
        ),
        (noise, "md", f"# {site}几点关闭\n发布时间：08:00。请查当日通知。"),
        (quota, "txt", f"手作课程报名限额 {capacity} 人。"),
        (
            policy,
            "md",
            f"# 预约安排\n## 发布\n每月 {deadline} 日前发布次月预约安排。\n## 归档\n预约安排由专人归档。",
        ),
    ]
    rng.shuffle(docs)
    for ident, ext, body in docs:
        encoding = (
            "gb18030"
            if ext == "txt" and seed % 2
            else "utf-8-sig"
            if seed % 3 == 0
            else "utf8"
        )
        (kb / f"{ident}.{ext}").write_text(
            body, encoding=encoding, newline="\r\n" if seed % 2 else "\n"
        )
    questions = [
        ("以前的器材寄存收费是多少", old, f"{previous} 元"),
        ("现在器材寄存收费是多少", new, f"{now} 元"),
        ("展柜破损赔了多少钱", letter, f"USD {amount}"),
        (f"{site}星期{weekday}几点关闭", hours, clock),
        ("手作课程报名限额几人", quota, f"{capacity} 人"),
        ("下个月的预约安排哪天发布", policy, f"{deadline} 日"),
    ]
    cold, warm = engines(kb, cache)
    assert set(cold.index.docs_meta) == set(ids)
    rows = []
    for query, doc, fact in questions:
        hits = retrieve(cold, query)
        assert hits == retrieve(warm, query)
        first = hits[0]
        rows.append(
            dict(
                query=query,
                expected=doc,
                fact=fact,
                first=first["chunk_id"],
                passed=first["score"] > 0
                and first["doc_id"] == doc
                and fact in first["text"],
            )
        )
    return rows


def main():
    if not __debug__:
        raise RuntimeError("Run without -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    results = {}
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        cache = Path(tmp) / "index.json"
        for name, fn, seeds in [
            ("replacement", replacement, [17, 83, 197]),
            ("generated", generated, range(32)),
        ]:
            runs = {}
            for seed in seeds:
                kb = Path(tmp) / f"{name}-{seed}"
                kb.mkdir()
                runs[seed] = fn(kb, cache, seed)
            rows = [r for run in runs.values() for r in run]
            failed = [r for r in rows if not r["passed"]]
            print(name, len(rows) - len(failed), "/", len(rows), failed[:2])
            results[name] = dict(checked=len(rows), failed=len(failed), runs=runs)
    args.output.write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    return int(any(group["failed"] for group in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
