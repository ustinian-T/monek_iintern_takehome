"""第二轮复查用例 A：换库后的版本链、排除规则、表格结构与别名表。

夹具、门店、商品、编号段、文档类型、版本链形状全部与第一轮不同（见 review2_support.py）。
本文件只新增用例，不改动 kbqa 源码，也不改动第一轮用例。
"""

from __future__ import annotations

import pytest

from review2_support import (  # noqa: F401  （fixture 必须显式导入才会生效）
    TODAY,
    fresh_client,
    make_kb,
    shop,
    shop_root,
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def retrieve(env, query: str, top_k: int = 3) -> list[dict]:
    response = env["http"].post("/api/retrieve", json={"query": query, "top_k": top_k})
    assert response.status_code == 200, response.text
    return response.json()["results"]


def doc_ids(results: list[dict]) -> list[str]:
    return [hit["doc_id"] for hit in results]


def chat(env, question: str, session_id: str | None = None) -> dict:
    payload = {"question": question}
    if session_id:
        payload["session_id"] = session_id
    response = env["http"].post("/api/chat", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def cited_ids(body: dict) -> list[str]:
    return [item.get("doc_id") for item in (body.get("citations") or [])]


# ---------------------------------------------------------------------------
# 版本链与排除规则
# ---------------------------------------------------------------------------


def test_dangling_superseded_by_keeps_document_reachable(shop):
    """接替文档不在知识库里时，这篇文档本身仍然现行，不该整篇消失。

    KB-204 声明 superseded_by: KB-299，而 KB-299 并不存在——换库时删掉一篇文档、
    或者编号写错，都会出现这种断链。文档自己写着 status: 现行，内容也在，
    这时把它对“现在”类问题整篇排除，等于让这个主题永远查不到。
    """
    results = retrieve(shop, "包装规范要求什么")
    # 仅出现在零分补位中仍然不可用。
    assert any(
        h["doc_id"] == "KB-204" and h["score"] > 0 and h.get("padded") is False
        for h in results
    ), (
        "断链文档被排除了，实际返回：%s" % results
    )


def test_dangling_superseded_by_is_reported_in_health(shop):
    """断链不能静默：health 的 kb_warnings 里应当点名这篇文档和它指向的编号。"""
    health = shop["http"].get("/api/health").json()
    warnings = " ".join(health.get("kb_warnings") or [])
    assert "KB-204" in warnings and "KB-299" in warnings, (
        "断链没有任何告警，当前告警：%s" % (health.get("kb_warnings") or [])
    )


def test_self_referencing_superseded_by_is_ignored(shop):
    """YAML 里把 superseded_by 写成自己的编号是录入错误，不该让文档自生效日起消失。

    loader 只对正文里的“本通知已被 KB-xxx 取代”做了自指保护（link[1] != doc_id），
    YAML 头这条路径没有，于是 _effective_to[KB-205] = 自己的 effective_from，
    从生效那天起就被判为“已被取代”。
    """
    results = retrieve(shop, "门店每日盘点时间")
    assert "KB-205" in doc_ids(results), (
        "自指废止的文档被排除了，实际返回：%s" % doc_ids(results)
    )


def test_status_history_is_not_a_retirement_status(shop):
    """status 写「历史」不等于废止：没有接替文档时它仍是唯一来源。

    RETIRED 把「历史」和「废止/作废/失效」放在一起，会把“历史数据归档说明”这类
    仍在使用的文档一起排除。KB-206 讲的是 2025 年旧报表的编号规则，问到它时
    整篇被排除，答案只能来自别的文档。
    """
    results = retrieve(shop, "2025年旧报表的编号规则")
    # 仅出现在零分补位中仍然不可用。
    assert any(
        h["doc_id"] == "KB-206" and h["score"] > 0 and h.get("padded") is False
        for h in results
    ), (
        "status=历史 的文档被当成废止排除了，实际返回：%s" % doc_ids(results)
    )


def test_three_version_chain_only_answers_with_the_newest(shop):
    """KB-201 → KB-202 → KB-203 三版链：问“现在”的规定只能拿最新一版。"""
    results = retrieve(shop, "外卖配送时效是多久")
    assert doc_ids(results)[0] == "KB-203"
    assert "KB-201" not in doc_ids(results)
    assert "KB-202" not in doc_ids(results)


def test_retired_version_is_reachable_for_a_dated_question(shop):
    """带日期的追问要能取回旧版：2026 年 9 月只有 v1 生效。"""
    body = chat(shop, "2026年9月的退货政策是多少天")
    assert "KB-221" in cited_ids(body)
    assert "7 天" in body["answer"]


def test_previous_version_question_answers_the_retired_version(shop):
    """“以前那一版的<业务名>政策”必须回到旧版，而不是答现行版。

    wants_historical 的第一条正则要求规则词紧跟在“以前/过去/原来/从前/早先
    (的|那一版的?)”之后，中间不能插业务名；第二条要求“的”紧跟时间词。
    于是“以前的退货政策”能识别，“以前那一版的退货政策”识别不出来，
    旧版被过滤掉，答案变成现行版（14 天）。
    """
    body = chat(shop, "以前那一版的退货政策是多少天")
    assert "KB-221" in cited_ids(body), "问旧版却引用了：%s" % cited_ids(body)
    assert "7 天" in body["answer"]


@pytest.mark.parametrize(
    "question",
    [
        "以前那一版的退货政策是多少天",
        "以前那一版退货政策",
        "以前那一版的折扣标准",
        "以前那一版的收费",
        "原来那一版的退货政策",
        "从前那一版的退货政策",
        "早先那一版的退货政策",
        "以前那一版的门店营业时间",
        "以前那一版的配送时效",
        "之前的退货政策",
    ],
)
def test_historical_phrasing_with_a_business_name_is_recognised(question):
    """单元层面钉住历史词判定：这些问法问的都是旧版。"""
    from kbqa.entities import wants_historical

    assert wants_historical(question), "未识别为历史问句：%s" % question


@pytest.mark.parametrize(
    "question",
    [
        "过去三个月的退货政策是多少天",
        "过去三个月的会员折扣是多少",
        "过去一周的退货政策",
        "退货政策是多少天",
        "2026年9月的退货政策",
    ],
)
def test_time_window_questions_are_not_historical(question):
    """时间窗口里的“过去”不是问旧版，不能解除版本过滤（防止把现行版排除掉）。"""
    from kbqa.entities import wants_historical

    assert not wants_historical(question), "被误判为历史问句：%s" % question


# ---------------------------------------------------------------------------
# 被排除的文档不能让无关文档顶替
# ---------------------------------------------------------------------------


def test_excluded_source_does_not_fall_back_to_an_unrelated_document(shop):
    """唯一来源被排除时，宁可说查不到，也不要拿无关文档的句子当答案。

    “门店每日盘点时间”唯一来源是 KB-205（自指废止被排除），于是系统改用
    “门店/时间”两个词去撞 KB-211 的营业时间表，答出“S12 粥到 07:00-21:00”。
    这种答案带引用、看起来很确定，但与问题无关。
    """
    body = chat(shop, "门店每日盘点时间")
    answer = body["answer"]
    assert "没有找到" in answer or "KB-205" in cited_ids(body), (
        "用无关文档顶替了答案：%s / 引用 %s" % (answer, cited_ids(body))
    )
    assert "07:00-21:00" not in answer


def test_store_scoped_rule_is_not_answered_from_another_document(shop):
    """问 S12 的后厨消毒频次，而规范只适用 S11：不能拿配送办法的句子顶替。"""
    body = chat(shop, "粥到的后厨多久消毒一次")
    answer = body["answer"]
    assert "KB-203" not in cited_ids(body), "引用了无关文档：%s" % cited_ids(body)
    assert "50 分钟" not in answer and "恶劣天气" not in answer


def test_store_scoped_rule_is_answered_for_its_own_store(shop):
    """同一篇门店级规定，问 S11 时必须答得出来。"""
    body = chat(shop, "面线大王的后厨多久消毒一次")
    assert "KB-220" in cited_ids(body)
    assert "4 小时" in body["answer"]


# ---------------------------------------------------------------------------
# HTML 表格结构
# ---------------------------------------------------------------------------


def test_headerless_html_table_first_row_is_usable(shop):
    """没有 <th> 的表格，第一行是数据：不能被当成表头而永远无法作为答案。

    loader 把首行当表头并补一行分隔符，chunker 又把 table_header 记成首行，
    units() 再把“等于表头的那一行”跳过——于是第一行数据既不是表头也不是答案。
    """
    body = chat(shop, "面线大王的配送范围是多少")
    assert "3 公里" in body["answer"], "首行数据不可用，实际答案：%s" % body["answer"]
    assert "KB-212" in cited_ids(body)


def test_headerless_table_row_does_not_leak_into_another_row(shop):
    """首行被当表头后，它的单元格会混进别的行的答案里。

    问 S12 的配送范围，答案渲染成“S12：面线大王 粥到，3 公里 5 公里”，
    把首行（S11 的 3 公里）当成了表头列名。
    """
    body = chat(shop, "粥到的配送范围是多少")
    answer = body["answer"]
    assert "5 公里" in answer
    assert "3 公里" not in answer, "首行数据混进了答案：%s" % answer
    assert "面线大王" not in answer, "首行门店名混进了答案：%s" % answer


def test_nested_html_table_keeps_the_outer_row(shop):
    """嵌套表格：外层单元格里还有表格时，外层这一行不能整行丢掉。"""
    results = retrieve(shop, "嵌套表格里的内层营业时间")
    hits = [hit for hit in results if hit["doc_id"] == "KB-213"]
    assert hits, "嵌套表格文档应当能被检索到，实际：%s" % doc_ids(results)
    assert "S11" in hits[0]["text"], (
        "外层单元格 S11 被内层表格覆盖丢失，片段正文：%r" % hits[0]["text"]
    )


def test_html_table_with_header_still_answers(shop):
    """有表头的 HTML 表格不受影响（回归保护）。"""
    body = chat(shop, "面线大王的营业时间")
    assert "10:00-22:00" in body["answer"]
    assert "KB-211" in cited_ids(body)


# ---------------------------------------------------------------------------
# 别名表
# ---------------------------------------------------------------------------


def test_two_alias_tables_merge_instead_of_overwriting(shop):
    """两张别名表出现同一个“数据库写法”时应当合并，而不是后一张覆盖前一张。

    build_alias_table 里 canonical_of 用 setdefault（保留先到的），
    aliases_of 却是直接赋值（后到的覆盖先到的），两张表一旦重叠，
    表就自相矛盾：canonical_of 还认得 Rice Noodle，aliases_of 里却没有它。
    """
    aliases = shop["service"].index.aliases
    variants = set(aliases.variants("招牌米线"))
    assert {"招牌米线", "Rice Noodle", "招牌米线王", "米线王中王"} <= variants, (
        "别名被覆盖丢失，实际：%s" % sorted(variants)
    )


def test_alias_overlap_does_not_cross_contaminate_entities(shop):
    """别名被覆盖后，英文桥接词会指向错误的商品，造成跨实体污染。

    招牌米线的别名被 KB-215 覆盖后，distinctive_tokens 里 “rice” 只剩
    紫米饭团（Purple Rice Ball）一个主人，于是问紫米饭团的赔付，
    系统引用了讲 Rice Noodle 的供应商邮件。
    """
    body = chat(shop, "紫米饭团的赔付是多少")
    assert "KB-210" not in cited_ids(body), (
        "把招牌米线的邮件当成了紫米饭团的证据：%s" % cited_ids(body)
    )


def test_english_alias_still_bridges_to_the_right_product(shop):
    """回归保护：英文别名仍然要能桥接到正确的商品。"""
    body = chat(shop, "招牌米线的赔付是多少")
    assert "KB-210" in cited_ids(body)


def test_alias_table_without_trailing_pipe_is_parsed(shop):
    """Markdown 表格省略行尾竖线是合法写法，别名表不该整张认不出来。

    KB-216 的每一行都以 `| 列1 | 列2` 结尾（没有收尾竖线），
    _TABLE_ROW 要求行尾必须是 `|`，于是整张表被忽略，“乌梅汤”不是酸梅汤的别名。
    """
    aliases = shop["service"].index.aliases
    assert aliases.canonical_of.get("乌梅汤") == "酸梅汤", (
        "缺尾竖线的别名表没被解析，当前 canonical_of：%s" % aliases.canonical_of
    )


def test_alias_table_with_swapped_columns_keeps_the_canonical_column(shop_root, tmp_path):
    """别名列写在第一列时，仍然要按“数据库写法”那一列取规范名。

    build_alias_table 固定用 row[0] 当规范名、其余含“别名”的列当别名，
    于是列顺序一颠倒，整张表被反过来：规范名变成别名，数据库写法整列丢失。
    """
    from review2_support import cached_service

    kb_dir = make_kb(
        tmp_path / "kb",
        {
            "KB-401_别名词典.md": (
                "---\ndoc_id: KB-401\ntitle: 别名词典\ntype: 参考表\n---\n"
                "| 别名 | 数据库写法 |\n|---|---|\n"
                "| Rice Noodle | 招牌米线 |\n"
                "| 面线王 | 面线大王 |\n"
            ),
        },
        attachment=False,
    )
    service = cached_service(shop_root["data"], kb_dir, tmp_path / "var")
    aliases = service.index.aliases
    assert aliases.resolve("Rice Noodle") == "招牌米线", (
        "列顺序颠倒后规范名取错了，canonical_of=%s" % aliases.canonical_of
    )
    assert aliases.resolve("面线王") == "面线大王"
