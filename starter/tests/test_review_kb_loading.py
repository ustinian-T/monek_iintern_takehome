"""复查用例 3：换知识库之后还能不能正确读进来。

第二轮会「换数据、换文档」，所以这里刻意用合成知识库覆盖各种真实写法。
标了「已知缺陷」的用例当前是红的。
"""

from __future__ import annotations

import pytest

from review_support import MINI_KB, make_kb, service_client

from kbqa.aliases import build_alias_table
from kbqa.chunker import chunk_document
from kbqa.index import load_index
from kbqa.loader import Document, load_document, load_knowledge_base


def _doc(tmp_path, name, text, fmt="md"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return load_document(path)


# ---------------------------------------------------------------------------
# 元数据
# ---------------------------------------------------------------------------


def test_txt_front_matter_is_parsed(tmp_path):
    """已知缺陷：YAML 头只在 .md 上解析。.txt 的 YAML 会被当成正文，
    title 变成「title: 旧退款规定」，superseded_by 丢失，
    于是已废止的旧版不会被过滤掉，还会把整段 YAML 当正文返回。"""
    doc = _doc(
        tmp_path,
        "KB-100_旧规定.txt",
        "---\ntitle: 旧退款规定\nstatus: 已废止\nsuperseded_by: KB-101\n"
        "effective_from: 2025-01-01\n---\n外卖订单必须在 7 天内申请退款。\n",
    )
    assert doc.title == "旧退款规定"
    assert doc.status == "已废止"
    assert doc.superseded_by == "KB-101"
    assert "title:" not in doc.text


def test_html_front_matter_is_parsed(tmp_path):
    """已知缺陷：同上，.html 的 YAML 头也不会被解析。"""
    path = tmp_path / "KB-110_旧通知.html"
    path.write_text(
        "---\ntitle: 旧通知\nstatus: 已废止\nsuperseded_by: KB-111\n---\n"
        "<html><head><title>旧通知</title></head><body><p>正文</p></body></html>\n",
        encoding="utf-8",
    )
    doc = load_document(path)
    assert doc.superseded_by == "KB-111"
    assert doc.status == "已废止"


def test_superseded_link_in_body_is_picked_up(tmp_path):
    """已知缺陷：非 .md 文档在正文里写「本通知已被 KB-030 取代」不会被识别成版本链。"""
    doc = _doc(
        tmp_path,
        "KB-120_旧通知.txt",
        "Subject: 旧通知\nDate: Mon, 01 Jun 2026 09:00:00 +0800\n\n"
        "本通知已被 KB-121 取代，自 2026-07-01 起失效。\n",
    )
    assert doc.superseded_by == "KB-121"


def test_crlf_front_matter(tmp_path):
    doc = _doc(
        tmp_path,
        "KB-130_CRLF.md",
        "---\r\ntitle: CRLF 文档\r\nstatus: 现行\r\neffective_from: 2026-02-01\r\n---\r\n正文。\r\n",
    )
    assert doc.title == "CRLF 文档"
    assert doc.effective_from is not None


def test_bom_and_gb18030(tmp_path):
    bom = tmp_path / "KB-131_BOM.md"
    bom.write_bytes("﻿---\ntitle: 带 BOM\n---\n正文。\n".encode("utf-8"))
    assert load_document(bom).title == "带 BOM"

    gbk = tmp_path / "KB-132_GBK.txt"
    gbk.write_bytes("Subject: 中文主题\nDate: Mon, 01 Jun 2026 09:00:00 +0800\n\n中文正文。\n".encode("gb18030"))
    doc = load_document(gbk)
    assert "中文正文" in doc.text


def test_html_title_is_not_truncated_at_hyphen(tmp_path):
    """已知缺陷：HTML 标题按 '-' 截断，
    「KB-061 常见问题 FAQ」会变成「KB」，「S01-S05 营业时间总表」会变成「S01」。"""
    for i, title in enumerate(["KB-061 常见问题 FAQ", "S01-S05 门店营业时间总表", "618-活动方案"]):
        path = tmp_path / ("KB-14%d.html" % i)
        path.write_text(
            "<html><head><title>%s</title></head><body><p>正文</p></body></html>" % title,
            encoding="utf-8",
        )
        doc = load_document(path)
        assert doc.title == title, "标题被截断成 %r" % doc.title


# ---------------------------------------------------------------------------
# 切块
# ---------------------------------------------------------------------------


def test_table_without_separator_keeps_every_row(tmp_path):
    """已知缺陷：没有分隔行的表格，第一行被当成表头直接丢弃。"""
    doc = Document(
        doc_id="KB-200",
        title="营业时间",
        text="| 门店 | 营业时间 |\n| S01 | 10:00-22:00 |\n| S02 | 09:00-21:00 |\n",
        path=tmp_path / "KB-200.md",
        fmt="md",
    )
    text = "\n".join(chunk.source_text for chunk in chunk_document(doc))
    assert "S01" in text and "S02" in text
    assert "门店" in text, "表头行被吃掉了：%r" % text


def test_single_row_table_is_not_dropped(tmp_path):
    """已知缺陷：文档里只有一行表格时，整行被丢掉（表头被吃掉又没有数据行）。"""
    doc = Document(
        doc_id="KB-201",
        title="说明",
        text="前面有一段说明。\n\n| 门店 | 营业时间 |\n",
        path=tmp_path / "KB-201.md",
        fmt="md",
    )
    text = "\n".join(chunk.source_text for chunk in chunk_document(doc))
    assert "营业时间" in text, "单行表格整行丢失：%r" % text


def test_table_rows_are_not_cut_in_the_middle(tmp_path):
    """超过 6 行的大表必须整行切，不能把一行劈成两半。"""
    rows = "\n".join("| S%02d | 10:00-22:00 |" % i for i in range(1, 15))
    doc = Document(
        doc_id="KB-202",
        title="营业时间",
        text="| 门店 | 营业时间 |\n|---|---|\n" + rows + "\n",
        path=tmp_path / "KB-202.md",
        fmt="md",
    )
    chunks = chunk_document(doc)
    for chunk in chunks:
        for line in chunk.source_text.splitlines():
            assert line.count("|") >= 2, "出现了被截断的行：%r" % line
    joined = "\n".join(chunk.source_text for chunk in chunks)
    for i in range(1, 15):
        assert ("S%02d" % i) in joined


def test_long_paragraph_is_split_not_lost(tmp_path):
    text = "。".join("第 %d 句话" % i for i in range(1, 80)) + "。"
    doc = Document(doc_id="KB-203", title="长文", text=text, path=tmp_path / "KB-203.md", fmt="md")
    chunks = chunk_document(doc)
    joined = "".join(chunk.source_text for chunk in chunks)
    for i in (1, 40, 79):
        assert ("第 %d 句话" % i) in joined


# ---------------------------------------------------------------------------
# 文档编号与文件
# ---------------------------------------------------------------------------


def test_duplicate_doc_id_prefers_the_current_version(tmp_path):
    """已知缺陷：同一编号的两个文件只保留按文件名排序的第一个。
    如果旧版排在前面，现行版就整篇进不了索引。"""
    kb = tmp_path / "kb"
    make_kb(
        kb,
        {
            "KB-300_2024版.md": "---\ntitle: 2024 版\nstatus: 已废止\nsuperseded_by: KB-301\n---\n旧版内容。\n",
            "KB-300_2026版.md": "---\ntitle: 2026 版\nstatus: 现行\n---\n现行内容。\n",
        },
    )
    docs, warnings = load_knowledge_base(kb)
    titles = {doc.doc_id: doc.title for doc in docs}
    assert "现行内容" in "".join(doc.text for doc in docs), (
        "现行版被丢掉了，实际载入：%s；告警：%s" % (titles, warnings)
    )


def test_unsupported_extension_is_reported(tmp_path):
    """已知缺陷：带 KB 编号但扩展名不支持的文件被静默跳过，
    既不进索引也不进 warnings，健康检查的 kb_docs 会和对方统计口径对不上。"""
    kb = tmp_path / "kb"
    make_kb(
        kb,
        {
            "KB-400_手册.md": "---\ntitle: 手册\n---\n正文。\n",
            "KB-401_附件.pdf": b"%PDF-1.4 fake",
            "KB-402_明细.csv": "a,b\n1,2\n",
        },
    )
    docs, warnings = load_knowledge_base(kb)
    assert [doc.doc_id for doc in docs] == ["KB-400"]
    assert any("KB-401" in w or "KB-402" in w for w in warnings), (
        "不支持的扩展名没有任何告警：%s" % warnings
    )


def test_files_without_kb_number_are_reported(tmp_path):
    kb = tmp_path / "kb"
    make_kb(kb, {"KB-500_手册.md": "---\ntitle: 手册\n---\n正文。\n", "README.md": "说明。\n"})
    docs, warnings = load_knowledge_base(kb)
    assert [doc.doc_id for doc in docs] == ["KB-500"]
    assert any("README.md" in w for w in warnings)


def test_documents_in_subdirectories_are_loaded(tmp_path):
    kb = tmp_path / "kb"
    make_kb(
        kb,
        {
            "handbook/KB-600_手册.md": "---\ntitle: 手册\n---\n正文。\n",
            "policy/KB-601_政策.md": "---\ntitle: 政策\n---\n正文。\n",
        },
    )
    docs, warnings = load_knowledge_base(kb)
    assert sorted(doc.doc_id for doc in docs) == ["KB-600", "KB-601"]


def test_empty_document_does_not_break_index(tmp_path):
    kb = tmp_path / "kb"
    make_kb(kb, {"KB-700_空.md": "", "KB-701_正常.md": "---\ntitle: 正常\n---\n正文。\n"})
    index = load_index(kb, tmp_path / "index.json")
    assert len(index.docs_meta) == 2
    assert all(chunk.text.strip() for chunk in index.chunks)


# ---------------------------------------------------------------------------
# 别名词典
# ---------------------------------------------------------------------------


def test_markdown_alias_table_is_parsed(tmp_path):
    doc = Document(
        doc_id="KB-003",
        title="别名词典",
        text="| 数据库写法 | 别名 |\n|---|---|\n| 三文鱼poke | Salmon Poke、salmon |\n",
        path=tmp_path / "KB-003.md",
        fmt="md",
    )
    table = build_alias_table([doc])
    assert table.canonical_of.get("三文鱼poke") == "三文鱼poke"
    assert table.canonical_of.get("salmon") == "三文鱼poke"
    assert "Salmon Poke" in table.aliases_of.get("三文鱼poke", [])


def test_html_alias_table_is_parsed(tmp_path):
    """已知缺陷：HTML 表格的单元格没有分隔符，转成可见文本后表格结构丢失，
    别名词典解析不出来，英文邮件里的 Salmon Poke 就再也对不上中文商品名。"""
    path = tmp_path / "KB-800_别名.html"
    path.write_text(
        "<html><head><title>别名表</title></head><body>"
        "<table><tr><th>数据库写法</th><th>别名</th></tr>"
        "<tr><td>三文鱼poke</td><td>Salmon Poke、salmon</td></tr>"
        "<tr><td>牛肉poke</td><td>Beef Poke、beef</td></tr></table>"
        "</body></html>",
        encoding="utf-8",
    )
    doc = load_document(path)
    table = build_alias_table([doc])
    assert table.aliases_of, "HTML 别名表完全没解析出来，可见正文：%r" % doc.text


def _alias_bridge_kb(kb_dir, alias_file):
    """正文只有中文，别名表是唯一的中英桥梁。"""
    from review_support import make_kb as _make_kb

    _make_kb(
        kb_dir,
        {
            "KB-001_验收标准.md": "---\ntitle: 验收标准\n---\n三文鱼波奇饭的到货验收标准：中心温度不高于 4 度。\n",
            "KB-002_其他.md": "---\ntitle: 其他\n---\n门店每周二例会，店长必须参加。\n",
            **alias_file,
        },
    )
    return kb_dir


def _english_query_score(tmp_path, alias_file):
    data = tmp_path / "data"
    from review_support import MINI_PRODUCTS, MINI_STORES, make_pos_db, mini_sales

    make_pos_db(data / "pos.db", MINI_STORES, MINI_PRODUCTS, mini_sales())
    kb = _alias_bridge_kb(tmp_path / "kb", alias_file)
    with service_client(data, kb, tmp_path / "var") as http:
        results = http.post("/api/retrieve", json={"query": "Salmon Poke", "top_k": 3}).json()["results"]
    return {item["doc_id"]: item["score"] for item in results}


def test_markdown_alias_bridges_english_query(tmp_path):
    """对照组：别名词典是 .md 时，纯英文查询能通过别名命中文中正文。"""
    scores = _english_query_score(
        tmp_path,
        {"KB-003_别名词典.md": "---\ntitle: 别名词典\n---\n| 数据库写法 | 别名 |\n|---|---|\n| 三文鱼波奇饭 | Salmon Poke、salmon |\n"},
    )
    assert scores.get("KB-001", 0) > 0, scores


def test_html_alias_table_bridges_english_query(tmp_path):
    """已知缺陷：同样的别名表换成 .html，中文正文就再也命中不了（得分 0）。"""
    scores = _english_query_score(
        tmp_path,
        {
            "KB-003_别名词典.html": (
                "<html><head><title>别名词典</title></head><body>"
                "<table><tr><th>数据库写法</th><th>别名</th></tr>"
                "<tr><td>三文鱼波奇饭</td><td>Salmon Poke、salmon</td></tr></table>"
                "</body></html>"
            )
        },
    )
    assert scores.get("KB-001", 0) > 0, "HTML 别名表没有把英文查询带到中文正文：%s" % scores
