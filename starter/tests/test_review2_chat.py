"""第二轮复查用例 B：/api/chat 的问法、追问与实体识别。

重点是“换一批问法”之后暴露出来的三类问题：
1. 门店/商品编号紧邻汉字时识别失败，口径被静默放大；
2. 追问里换门店、换商品时，旧实体仍然生效；
3. 一句话里有多个实体或多个时间段时，只答其中一个。
"""

from __future__ import annotations

import pytest

from review2_support import shop, shop_root  # noqa: F401  （fixture 必须显式导入）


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
# 编号紧邻汉字
# ---------------------------------------------------------------------------


def test_store_code_followed_by_chinese_is_recognised(shop):
    """"S11的净营业额"里的编号必须被认出来。

    entities.find_store 用 \\bs\\d{1,2}\\b，而汉字在 Python 的 Unicode 正则里
    也是单词字符，"s11的" 后面没有单词边界，整条编号匹配失败，
    于是问题被当成“全部门店”，口径被静默放大。retriever._store_concepts
    已经用 (?<![a-z0-9])s\\d{2}(?![a-z0-9]) 修过同一个坑，catalog 这边没修。
    """
    body = chat(shop, "S11的净营业额")
    assert "全部门店" not in body["answer"], body["answer"]
    assert "S11" in body["answer"]


def test_product_code_followed_by_chinese_is_recognised(shop):
    """"P21的销量"同理，不能被当成全部商品。"""
    body = chat(shop, "P21的销量")
    assert "招牌米线" in body["answer"], body["answer"]
    assert "全部商品" not in body["answer"]


def test_catalog_resolves_codes_next_to_chinese(shop):
    """单元层面钉住：编号后面跟汉字、跟顿号、跟斜杠都要能解析。"""
    catalog = shop["service"].catalog
    assert catalog.find_store("S11的净营业额")[0] == "S11"
    assert catalog.find_store("S11净营业额")[0] == "S11"
    assert catalog.find_store("S11店9月的净营业额")[0] == "S11"
    assert catalog.find_product("P21的销量")[0] == "P21"


def test_store_code_with_inner_space_is_not_silently_widened(shop):
    """编号里夹了空格（"S 11"）时，要么认出来，要么明确说认不出。

    现在既没认出门店，也没提示，直接给了全部门店的数。
    """
    body = chat(shop, "S 11 的净营业额")
    answer = body["answer"]
    assert "S11" in answer or "认不出" in answer or "没有" in answer, (
        "静默放大成全部门店：%s" % answer
    )
    assert "全部门店" not in answer


def test_store_code_with_space_still_works(shop):
    """回归保护：编号与汉字之间有空格时本来就正常。"""
    body = chat(shop, "S11 9月的净营业额")
    assert "S11" in body["answer"]
    assert "1502.00" in body["answer"]


def test_unknown_store_code_is_refused(shop):
    """回归保护：不存在的门店编号要拒答，不能当成全部门店。"""
    body = chat(shop, "S99 9月的净营业额")
    assert "S99" in body["answer"]
    assert "全部门店" not in body["answer"]


# ---------------------------------------------------------------------------
# 一句话多个实体 / 多个时间段
# ---------------------------------------------------------------------------


def test_two_stores_in_one_question_are_both_answered(shop):
    """问两家店时不能默默只答第一家。"""
    body = chat(shop, "面线大王和粥到9月的净营业额")
    answer = body["answer"]
    assert "1502.00" in answer and "62.00" in answer, (
        "只答了一家店：%s" % answer
    )


def test_two_store_codes_in_one_question_are_both_answered(shop):
    """"S11和S12 9月的净营业额"现在因为编号识别失败直接变成全部门店。"""
    body = chat(shop, "S11和S12 9月的净营业额")
    answer = body["answer"]
    assert "全部门店" not in answer, "两家店的问题被放大成全部门店：%s" % answer
    assert "1502.00" in answer and "62.00" in answer


def test_two_products_in_one_question_are_both_answered(shop):
    """“各卖了多少份”这种并列问法，两家都要给。"""
    body = chat(shop, "招牌米线和皮蛋瘦肉粥9月各卖了多少份")
    answer = body["answer"]
    assert "1494.00" in answer and "54.00" in answer, "只答了一个商品：%s" % answer


def test_two_months_in_one_question_cover_both(shop):
    """“9月和10月”不能只答 9 月。"""
    body = chat(shop, "9月和10月的净营业额")
    answer = body["answer"]
    assert "10" in answer and ("2026-10" in answer or "10 月" in answer), (
        "只答了 9 月：%s" % answer
    )


# ---------------------------------------------------------------------------
# 追问
# ---------------------------------------------------------------------------


def test_follow_up_can_switch_store(shop):
    """追问里换了门店，就要按新门店算。

    追问还原把上一轮问句（含旧门店）和本轮拼在一起，find_store 按目录顺序
    取第一家命中的门店，于是“那粥到呢”仍然答 S11。
    """
    session = "r2-switch-store"
    chat(shop, "面线大王9月的净营业额", session)
    body = chat(shop, "那粥到呢", session)
    assert "S12" in body["answer"], body["answer"]
    assert "62.00" in body["answer"]


@pytest.mark.parametrize("second", ["那酸梅汤呢", "那紫米饭团呢", "那皮蛋瘦肉粥呢"])
def test_follow_up_can_switch_product(shop, second):
    """追问里换了商品，就要按新商品算。

    find_product 用“名字最长”的那条赢，所以只有名字比旧商品长的才换得动；
    “那酸梅汤呢”“那紫米饭团呢”都还停在招牌米线。
    """
    session = "r2-switch-product-%d" % (abs(hash(second)) % 100000)
    chat(shop, "招牌米线9月卖了多少份", session)
    body = chat(shop, second, session)
    assert "招牌米线" not in body["answer"], body["answer"]


def test_follow_up_with_explicit_switch_word(shop):
    """"换成粥到"是明确的切换意图，不该退化成一次知识库检索。"""
    session = "r2-switch-word"
    chat(shop, "面线大王9月的净营业额", session)
    body = chat(shop, "换成粥到", session)
    assert "62.00" in body["answer"], body["answer"]


def test_follow_up_keeps_the_previous_period(shop):
    """回归保护：追问只换实体时，上一轮的时间要保留。"""
    session = "r2-keep-period"
    chat(shop, "面线大王9月的净营业额", session)
    body = chat(shop, "那S12呢", session)
    assert "9 月" in body["answer"] or "2026-09" in body["answer"], body["answer"]
    assert "62.00" in body["answer"]


# ---------------------------------------------------------------------------
# 双焦点
# ---------------------------------------------------------------------------


def test_two_focuses_in_two_documents_are_both_answered(shop):
    """折扣在 KB-223、叠加规则在 KB-224，两个焦点都要给引用。

    answerer 的 pending 逻辑只在同一篇文档里追加第二个焦点，
    跨文档时第二篇永远被跳过，于是“几折 + 能不能叠加”只答了折扣。
    """
    body = chat(shop, "金卡会员几折，能不能和满减叠加")
    assert {"KB-223", "KB-224"} <= set(cited_ids(body)), (
        "只引用了 %s" % cited_ids(body)
    )


def test_two_focuses_in_two_documents_via_follow_up(shop):
    """追问第二个焦点时同样要能引到另一篇。"""
    session = "r2-dual-focus"
    chat(shop, "金卡会员几折", session)
    body = chat(shop, "那能不能和满减叠加", session)
    assert "KB-224" in cited_ids(body), "只引用了 %s" % cited_ids(body)
    assert "叠加" in body["answer"]


def test_single_focus_question_is_unaffected(shop):
    """回归保护：只问折扣时只引折扣那一篇。"""
    body = chat(shop, "金卡会员几折")
    assert cited_ids(body) == ["KB-223"]
    assert "8.5 折" in body["answer"]


# ---------------------------------------------------------------------------
# 正确的口径（回归保护）
# ---------------------------------------------------------------------------


def test_store_month_numbers(shop):
    body = chat(shop, "面线大王9月的净营业额")
    answer = body["answer"]
    # 旧预期漏掉两笔 26 元退款、带“元”的销售、全角编号销售。
    # 净额恰好抵消，退款为 8+52，订单为原 7 单加两笔销售和拆开的匿名单。
    for expected in ("1502.00", "10 单", "150.20", "12 件", "60.00"):
        assert expected in answer, "%s 不在答案里：%s" % (expected, answer)


def test_product_month_numbers(shop):
    body = chat(shop, "招牌米线9月卖了多少份")
    answer = body["answer"]
    # 同一批恢复的交易均属 P21。独立核对退款和客单价，防止只看净额漏报。
    for expected in ("11 件", "1494.00", "9 单", "166.00", "52.00"):
        assert expected in answer, "%s 不在答案里：%s" % (expected, answer)


def test_refund_only_product_reports_negative_qty(shop):
    """只有退款、没有销售的商品：销量为负、订单数为 0、客单价为空。"""
    body = chat(shop, "酸梅汤9月卖了多少份")
    answer = body["answer"]
    assert "-1 件" in answer and "0 单" in answer and "8.00" in answer, answer


def test_range_question_uses_both_bounds(shop):
    body = chat(shop, "面线大王9月到10月的净营业额")
    answer = body["answer"]
    assert "2026-09-01" in answer and "2026-10-31" in answer, answer
    assert "1606.00" in answer


def test_all_stores_question_gives_a_breakdown(shop):
    body = chat(shop, "全部门店9月的净营业额")
    answer = body["answer"]
    for expected in ("S11", "S12", "S13", "1502.00", "62.00", "60.02"):
        assert expected in answer, "%s 不在答案里：%s" % (expected, answer)


def test_top_product_question_ranks_by_revenue(shop):
    body = chat(shop, "9月卖得最好的商品")
    answer = body["answer"]
    assert "招牌米线" in answer and "1494.00" in answer, answer


def test_period_without_data_is_refused(shop):
    body = chat(shop, "7月的净营业额")
    assert "2026-07" in body["answer"] or "没有任何数据" in body["answer"], body["answer"]


def test_time_window_question_uses_the_current_version(shop):
    """回归保护：“过去三个月的退货政策”是时间窗口，不是问旧版。"""
    body = chat(shop, "过去三个月的退货政策是多少天")
    assert "KB-222" in cited_ids(body)
    assert "14 天" in body["answer"]


def test_historical_word_without_business_name_works(shop):
    """回归保护：“过去的退货政策”这种没有业务名的写法仍然能回到旧版。"""
    body = chat(shop, "过去的退货政策是多少天")
    assert "KB-221" in cited_ids(body)
    assert "7 天" in body["answer"]
