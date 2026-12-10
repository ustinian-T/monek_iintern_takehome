"""用真实回环 HTTP 测并发、非法请求和故障后的可用性，不占用用户已有端口。"""

import argparse
import json
import os
import socket
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import mkdtemp

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "starter"))


def run(url):
    # 并发首请求不预热服务，能检测只在初始化时出现的竞争。
    with httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        gate = threading.Barrier(12)

        def first(_):
            gate.wait(timeout=10)
            response = client.get("/api/health")
            response.raise_for_status()
            return response.json()

        with ThreadPoolExecutor(max_workers=12) as pool:
            snapshots = list(pool.map(first, range(12)))
        health = snapshots[0]
        assert all(h == health for h in snapshots) and health["status"] == "ok"
        assert health["kb_chunks"] > 0 and health["valid_sales_rows"] > 0
        dates = health["data_period"]
        jobs = []
        for route in ("summary", "daily"):
            path = "/api/metrics/" + route
            jobs.extend(
                [
                    ("GET", path, dates, 200),
                    ("GET", path, dict(dates, store_id="' OR 1=1 --"), 200),
                    ("GET", path, {}, 422),
                    ("GET", path, dict(dates, start="2025-02-29"), 400),
                    ("GET", path, dict(dates, end="0001-01-01"), 400),
                    ("GET", path, dict(dates, product_id=" "), 400),
                    (
                        "GET",
                        path,
                        list(dates.items()) + [("start", dates["start"])],
                        400,
                    ),
                ]
            )
        for q in [
            "中文 mixed １２３",
            "🧾",
            "zzznomatch",
            "旧版规定",
            "\n开票\t流程",
            "x" * 4096,
        ]:
            for k in [1, 5, health["kb_chunks"] + 10]:
                jobs.append(
                    (
                        "POST",
                        "/api/retrieve",
                        json.dumps(dict(query=q, top_k=k)).encode(),
                        200,
                    )
                )
        for body in [
            b"{",
            b"null",
            b"[]",
            b"{}",
            b'{"query":"q","top_k":NaN}',
            b'{"query":"\\ud800"}',
            b'{"query":"\\u0000"}',
            b'{"query":"q","top_k":false}',
            b'{"query":42}',
            b'{"query":"  "}',
            b'{"query":"q","top_k":-1}',
            b'{"query":"q","top_k":1.5}',
        ]:
            jobs.append(("POST", "/api/retrieve", body, 422))

        def call(job):
            method, path, data, expected = job
            if method == "GET":
                r = client.get(path, params=data)
            else:
                r = client.post(
                    path, content=data, headers={"Content-Type": "application/json"}
                )
            assert r.status_code == expected and r.headers["content-type"].startswith(
                "application/json"
            ), (job, r.status_code, r.text[:100])
            value = r.json()
            if expected != 200:
                assert "error" in value or "detail" in value
            elif method == "POST":
                hits = value["results"]
                assert len(hits) == min(json.loads(data)["top_k"], health["kb_chunks"])
                assert len({h["chunk_id"] for h in hits}) == len(hits)
                assert hits == sorted(hits, key=lambda h: -h["score"])
            return value

        # 串行快照用于检查并发一致性，数值正确性另由独立 CSV 账本核对。
        reference = [call(j) for j in jobs]
        sequence = list(range(len(jobs))) * 12

        def repeat(i):
            assert call(jobs[i]) == reference[i], jobs[i]
            return jobs[i][-1]

        with ThreadPoolExecutor(max_workers=12) as pool:
            codes = Counter(pool.map(repeat, sequence))
        assert first_health(client) == health
        return dict(
            workers=12,
            cold_health=12,
            serial_cases=len(jobs),
            concurrent_status=dict(codes),
            final_health=1,
            total=13 + len(jobs) + len(sequence),
            passed=True,
        )


def first_health(client):
    r = client.get("/api/health")
    r.raise_for_status()
    return r.json()


def main():
    if not __debug__:
        raise RuntimeError("Run without -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    # 每次独立产物，避免 Windows 仍持有上轮 SQLite 句柄。进程退出后可清理 var。
    base = ROOT / "starter/var"
    base.mkdir(exist_ok=True)
    os.environ.update(
        VAR_DIR=mkdtemp(dir=base, prefix="http-"),
        DATA_DIR=str(ROOT / "data"),
        KB_DIR=str(ROOT / "knowledge_base"),
        LLM_API_KEY="",
        TODAY="2026-09-01",
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config("kbqa.server:app", log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Startup failed")
                time.sleep(0.02)
            result = run(url)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(result)


if __name__ == "__main__":
    main()
