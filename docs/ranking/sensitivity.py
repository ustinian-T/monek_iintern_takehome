"""Offline sensitivity check. Original inputs are read only. No test labels reach the service."""

import argparse
import json
import random
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "starter"))
from kbqa.index import load_index  # noqa: E402
from kbqa.loader import document_paths  # noqa: E402
from kbqa.retriever import Retriever  # noqa: E402

ID = re.compile(r"KB-\d+")
TODAY = date(2026, 9, 1)


def rewrite(source, destination, seed):
    files = [p for p in document_paths(source) if ID.match(p.name)]
    names = [ID.match(p.name)[0] for p in files]
    numbers = random.Random(seed).sample(range(1000, 10000), len(names))
    mapping = dict(zip(names, [f"KB-{n}" for n in numbers]))

    def change(text):
        return ID.sub(lambda m: mapping.get(m[0], m[0]), text)

    for p in files:
        raw = p.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        target = destination / str(len(text) % 5) / change(p.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(change(text), encoding="utf8", newline="\n")
    for n, body in enumerate(
        [
            "设备报修费用 350 元，工作日受理。",
            "资料室每周五开放到 19:40。",
            "包装耗材订单可在 48 小时内申请换货。",
        ]
    ):
        (destination / f"KB-{10000 + n}.txt").write_text(body, encoding="utf8")
    return mapping


def measure(engine, questions, mapping, wording):
    rows = []
    for q in questions:
        query = wording.get(q["id"], q["query"])
        hits = engine.search(query, top_k=q.get("top_k", 5), fill_from_index=True).hits
        targets = [
            mapping.get(t, t) for t in q.get("gold_any", []) + q.get("gold_all", [])
        ]
        rank = next((i for i, h in enumerate(hits, 1) if h.doc_id in targets), None)
        rows.append(
            dict(
                id=q["id"],
                query=query,
                targets=targets,
                rank=rank,
                hits=[h.chunk_id for h in hits],
            )
        )
    return dict(
        first=sum(r["rank"] == 1 for r in rows),
        within_five=sum(r["rank"] is not None for r in rows),
        rows=rows,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    questions = [
        json.loads(line)
        for line in (ROOT / "eval/public_questions.jsonl")
        .read_text(encoding="utf-8-sig")
        .splitlines()
        if line.strip()
    ]
    questions = [q for q in questions if q["category"] == "retrieval"]
    wording = dict(
        line.split("\t", 1)
        for line in (HERE / "paraphrases.tsv").read_text(encoding="utf8").splitlines()
    )
    if set(wording) != {q["id"] for q in questions}:
        parser.error("Supply matching paraphrases for the current question set")
    source = ROOT / "knowledge_base"
    results = {}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        cache = Path(tmp) / "shared.json"
        for seed in (None, 17, 83, 197):
            kb = source if seed is None else Path(tmp) / str(seed)
            mapping = {} if seed is None else rewrite(source, kb, seed)
            index = load_index(kb, cache)
            warm = load_index(kb, cache)
            if mapping and set(mapping.values()) - set(index.docs_meta):
                raise RuntimeError("Stale index after replacement")
            for label, variants in [("original", {}), ("paraphrase", wording)]:
                result = measure(Retriever(index, TODAY), questions, mapping, variants)
                if result != measure(
                    Retriever(warm, TODAY), questions, mapping, variants
                ):
                    raise RuntimeError("Cold and warm results disagree")
                key = f"{seed or 'source'}-{label}"
                results[key] = dict(documents=len(index.docs_meta), **result)
                print(key, result["first"], result["within_five"], len(questions))
    args.output.write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    main()
