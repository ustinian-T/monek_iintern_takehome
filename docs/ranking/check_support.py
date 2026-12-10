"""Offline acceptance check for the supplied corpus. Never imported by the service."""

import argparse
import json
import sys
from fnmatch import fnmatchcase
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "starter"))
from kbqa.service import Service  # noqa: E402


def cases():
    # Keep labels outside the application. A corpus or chunking change requires a fresh review.
    labels = {
        fields[0]: fields[1:]
        for line in (HERE / "support.txt").read_text(encoding="utf8").splitlines()
        if (fields := line.split()) and not line.startswith("#")
    }
    variants = dict(
        line.split("\t", 1)
        for line in (HERE / "paraphrases.tsv").read_text(encoding="utf8").splitlines()
    )
    jobs = []
    for group, path in [
        ("public", ROOT / "eval/public_questions.jsonl"),
        ("additional", HERE / "additional.jsonl"),
    ]:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if not line.strip():
                continue
            q = json.loads(line)
            if q["category"] != "retrieval":
                continue
            jobs.append((group, q["id"], q["query"]))
            if group == "public":
                jobs.append(("paraphrase", q["id"], variants[q["id"]]))
    if not jobs or {i for _, i, _ in jobs} != set(labels):
        raise ValueError(
            "Question IDs changed. Review the support labels before running."
        )
    return jobs, labels


def check(retrieve, mapping=None):
    # 换库只在评分端同步人工标注编号，检索函数仅接收问题和条数。
    mapping = mapping or {}
    jobs, labels = cases()
    rows = []
    for group, ident, query in jobs:
        hits = retrieve(query)
        # Zero-score fallback is required by the API but cannot prove that a query matched.
        ids = [h["chunk_id"] for h in hits if h["score"] > 0 and h["text"].strip()]
        needed = []
        for pattern in labels[ident]:
            doc, suffix = pattern.split("#")
            needed.append(mapping.get(doc, doc) + "#" + suffix)
        first = bool(ids and any(fnmatchcase(ids[0], p) for p in needed))
        missing = [p for p in needed if not any(fnmatchcase(i, p) for i in ids)]
        rows.append(
            dict(
                group=group,
                id=ident,
                query=query,
                required=needed,
                positive_hits=ids,
                first_supports=first,
                missing=missing,
                passed=first and not missing,
            )
        )
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    service = Service()
    rows = check(lambda query: service.retrieve(query, 5)["results"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    for row in rows:
        if not row["passed"]:
            print(row)
    print(sum(r["passed"] for r in rows), "/", len(rows))
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
