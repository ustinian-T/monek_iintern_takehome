"""Record actual ranked hits. Labels are read only after retrieval and never enter scoring."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "starter"))
from kbqa.service import Service  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--questions", type=Path, default=ROOT / "eval/public_questions.jsonl"
    )
    args = parser.parse_args()
    service = Service()
    records = []
    for line in args.questions.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        q = json.loads(line)
        if q["category"] != "retrieval":
            continue
        hits = service.retrieve(q["query"], q.get("top_k", 5))["results"]
        gold = set(q.get("gold_any", [])) | set(q.get("gold_all", []))
        rank = next((i for i, h in enumerate(hits, 1) if h["doc_id"] in gold), None)
        records.append(
            dict(
                id=q["id"],
                query=q["query"],
                targets=sorted(gold),
                rank=rank,
                hits=[
                    dict(
                        chunk=h["chunk_id"],
                        score=h["score"],
                        excerpt=" ".join(h["text"].split())[:160],
                    )
                    for h in hits
                ],
            )
        )
    if not records:
        parser.error("No retrieval questions")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    print("First matching document ranks:", [(r["id"], r["rank"]) for r in records])
    print("Top 1:", sum(r["rank"] == 1 for r in records), "/", len(records))
    print(
        "MRR within returned hits:",
        round(sum(1 / r["rank"] for r in records if r["rank"]) / len(records), 4),
    )


if __name__ == "__main__":
    main()
