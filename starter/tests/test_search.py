import pytest

from kbqa.index import build_index, load_index
from kbqa.retriever import Retriever
from kbqa.tokenizer import tokenize
from datetime import date


def put(root, name, text, encoding="utf8"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)
    return path


def test_formats(tmp_path):
    put(tmp_path, "nested/KB-311.TXT", "中文通知", "gb18030")
    put(tmp_path, "KB-312.html", "<script>secret</script><p>茶点 &amp; 水</p>")
    texts = {c.doc_id:c.text for c in build_index(tmp_path).chunks}
    assert "中文通知" in texts["KB-311"]
    assert "茶点 & 水" in texts["KB-312"] and "secret" not in texts["KB-312"]


def test_filename_identity(tmp_path):
    for name in ("README.md","KB-310.md"):
        put(tmp_path, name, "---\ndoc_id: KB-999\n---\n正文")
    assert set(build_index(tmp_path).docs_meta) == {"KB-310"}


def test_sections(tmp_path):
    put(tmp_path, "KB-310.md", "# 开始\n春茶\n## 中间\n夏茶\n## 末尾\n秋茶")
    chunks = build_index(tmp_path).chunks
    assert [c.source_text.splitlines()[-1] for c in chunks] == ["春茶","夏茶","秋茶"]
    assert len({c.chunk_id for c in chunks}) == 3


def test_cache_lifecycle(tmp_path):
    kb, cache = tmp_path/"kb", tmp_path/"index.json"
    def read():
        return load_index(kb, cache)
    path = put(kb, "KB-310.md", "春茶")
    first = read()
    assert read().key == first.key
    path.write_text("秋茶", encoding="utf8")
    assert "秋茶" in read().chunks[0].text
    path.rename(kb/"KB-320.md")
    assert set(read().docs_meta) == {"KB-320"}
    extra = put(kb, "KB-330.md", "夏茶")
    assert len(read().chunks) == 2
    extra.unlink()
    assert len(read().chunks) == 1
    cache.write_text("{", encoding="utf8")
    assert read().chunks[0].doc_id == "KB-320"


def test_code_token():
    assert "s07" in tokenize("问Ｓ０７店")


def test_chinese(tmp_path):
    put(tmp_path, "KB-310.md", "雨天暂停配送。")
    put(tmp_path, "KB-320.md", "顾客可在前台办理行李寄存手续。")
    engine = Retriever(build_index(tmp_path), date(2026,9,1))
    best = engine.search("行李寄存怎么办", top_k=1).hits[0]
    assert best.doc_id == "KB-320" and best.score > 0


def test_health(shop):
    r = shop.get("/api/health")
    assert r.headers["content-type"].startswith("application/json")
    assert r.json()["kb_docs"] == r.json()["kb_chunks"] == 2


def test_valid_rows(shop):
    assert shop.get("/api/health").json()["valid_sales_rows"] == 4


def search(shop, q, k):
    r = shop.post("/api/retrieve", json=dict(query=q, top_k=k))
    assert r.status_code == 200
    return r.json()["results"]


def test_versions(shop):
    assert search(shop,"现在寄存规定",1)[0]["doc_id"] == "KB-902"
    assert search(shop,"以前的旧版寄存规定",1)[0]["doc_id"] == "KB-901"


@pytest.mark.parametrize("k", [1,2,200])
def test_fill(shop,k):
    hits = search(shop,"zzzxxyy",k)
    assert len(hits) == min(k,2)
    assert len({h["chunk_id"] for h in hits}) == len(hits)
    assert all(h["text"] and isinstance(h["score"], (float,int)) for h in hits)
    assert hits == sorted(hits,key=lambda h:-h["score"]) == search(shop,"zzzxxyy",k)


@pytest.mark.parametrize("body", [
    {}, {"query":None}, {"query":"  "}, {"query":[]}, {"query":123},
    *[dict(query="茶",top_k=k) for k in (0,-1,True,1.5,"3",None)],
])
def test_bad_search(shop,body):
    r = shop.post("/api/retrieve",json=body)
    assert r.status_code in (400,422) and r.json()


def test_broken_json(shop):
    r = shop.post("/api/retrieve",content="{",headers={"Content-Type":"application/json"})
    assert r.status_code == 422 and r.json()
    assert shop.get("/api/health").status_code == 200


def test_empty_index(tmp_path):
    assert Retriever(build_index(tmp_path),date.today()).search("茶").hits == []

def test_ranked_sections(tmp_path):
    put(tmp_path, "KB-401.md", "# 甲\nlocker\n## 乙\nlocker storage\n## 丙\nother")
    engine = Retriever(build_index(tmp_path), date(2026,9,1))
    hits = engine.search("locker storage",top_k=3).hits
    assert len(hits) == 3
    assert hits[0].score > hits[1].score > hits[2].score == 0


@pytest.mark.parametrize("action", ["add","remove","rename"])
def test_cache_paths(tmp_path, action):
    kb, cache = tmp_path/"kb", tmp_path/"index.json"
    path = put(kb,"KB-410.md","通知")
    load_index(kb, cache)
    if action == "add":
        put(kb,"KB-420.md","通知")
        expected = {"KB-410","KB-420"}
    elif action == "rename":
        path.rename(kb/"KB-420.md")
        expected = {"KB-420"}
    else:
        path.unlink()
        expected = set()
    assert set(load_index(kb, cache).docs_meta) == expected
