"""第三轮独立探针的原始数据和知识库，用临时目录启动实际服务。"""

import pytest
from review2_support import fresh_client, make_kb, make_pos_db

STORES = [
    ("S31", "蜀香小馆", "川菜", "城西"),
    ("S32", "江南点心铺", "点心", "城东"),
    ("S33", "北方面坊", "面食", "城北"),
    ("S34", "潮汕牛肉档", "牛肉", "城南"),
]
PRODUCTS = [
    ("P31", "红油抄手", "川菜", 15.0),
    ("P32", "鲜肉小笼", "点心", 12.0),
    ("P33", "牛肉粿条", "牛肉", 22.0),
    ("P34", "桂花酸梅汤", "饮品", 6.0),
    ("P35", "山楂乌梅饮", "饮品", 7.0),
    ("P36", "牛肉拌面", "面食", 18.0),
]
# 每月 7 行；金额 = 基数 × 月份系数（7 月 ×1 … 11 月 ×5），数量固定
BASE = [
    ("m31", "S31", "P31", 10, 150),
    ("m32", "S32", "P32", 20, 240),
    ("m33", "S33", "P36", 15, 270),
    ("m34", "S34", "P33", 12, 264),
    ("m34", "S34", "P34", 5, 30),
    ("m31", "S31", "P34", 4, 24),
    ("m32", "S32", "P35", 6, 42),
]
SALES = []
for month in range(7, 12):
    k = month - 6
    for oid, store, product, qty, amount in BASE:
        SALES.append(
            (
                "o-%s-%d" % (oid, month),
                "2026-%02d-0%d" % (month, (len(oid) % 5) + 1),
                store,
                product,
                qty,
                "%.2f" % (amount * k),
                "微信",
            )
        )
# 两笔退款：10 月北方面坊退牛肉拌面，11 月潮汕牛肉档退牛肉粿条
SALES.append(("o-r1", "2026-10-15", "S33", "P36", 1, "-18.00", "微信"))
SALES.append(("o-r2", "2026-11-10", "S34", "P33", 1, "-22.00", "微信"))

KB = {
    "KB-301_红油抄手赔付.md": (
        "---\ndoc_id: KB-301\ntitle: 红油抄手赔付标准\ntype: 规范\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 红油抄手赔付标准\n\n"
        "红油抄手供应商短装时，每箱赔付 120 元。\n"
    ),
    "KB-302_鲜肉小笼赔付.md": (
        "---\ndoc_id: KB-302\ntitle: 鲜肉小笼赔付标准\ntype: 规范\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 鲜肉小笼赔付标准\n\n"
        "鲜肉小笼供应商短装时，每箱赔付 90 元。\n"
    ),
    "KB-303_Supplier_Email.txt": (
        "From: claims@supplier.example\nTo: ops@shop.example\n"
        "Subject: Beef Kway Teow delivery of 2026-10-12 - short weight\n"
        "Date: Mon, 12 Oct 2026 09:30:00 +0800\n\n"
        "Three crates of Beef Kway Teow were short by 12 kg in total.\n"
        "We will issue a credit note of CNY 3,600 against your November account.\n"
    ),
    "KB-304_牛肉拌面赔付.md": (
        "---\ndoc_id: KB-304\ntitle: 牛肉拌面赔付标准\ntype: 规范\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 牛肉拌面赔付标准\n\n"
        "牛肉拌面供应商短装时，每箱赔付 150 元。\n"
    ),
    "KB-305_桂花酸梅汤.md": (
        "---\ndoc_id: KB-305\ntitle: 桂花酸梅汤说明\ntype: 规范\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 桂花酸梅汤说明\n\n"
        "桂花酸梅汤以乌梅、桂花和山楂熬制，保质期为 9 天，开封后须在 24 小时内售完。\n"
    ),
    "KB-306_山楂乌梅饮.md": (
        "---\ndoc_id: KB-306\ntitle: 山楂乌梅饮说明\ntype: 规范\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 山楂乌梅饮说明\n\n"
        "山楂乌梅饮以乌梅和山楂调配，保质期为 21 天，开封后须冷藏并在 3 天内售完。\n"
    ),
    "KB-307_别名词典.md": (
        "---\ndoc_id: KB-307\ntitle: 别名词典\ntype: 参考表\n---\n"
        "| 数据库写法 | 别名 |\n|---|---|\n"
        "| 红油抄手 | 抄手 |\n"
        "| 鲜肉小笼 | 小笼包 |\n"
        "| 牛肉粿条 | 粿条、Beef Kway Teow |\n"
        "| 桂花酸梅汤 | 酸梅汤 |\n"
        "| 山楂乌梅饮 | 乌梅饮 |\n"
        "| 蜀香小馆 | 蜀香 |\n"
        "| 江南点心铺 | 江南点心 |\n"
        "| 潮汕牛肉档 | 潮汕牛肉 |\n"
    ),
    "KB-308_门店营业时间.html": (
        "<html><body><h1>门店营业时间</h1>"
        "<table><tr><th>门店编号</th><th>门店</th><th>营业时间</th></tr>"
        "<tr><td>S31</td><td>蜀香小馆</td><td>10:30-21:30</td></tr>"
        "<tr><td>S32</td><td>江南点心铺</td><td>06:30-19:30</td></tr>"
        "<tr><td>S33</td><td>北方面坊</td><td>09:00-21:00</td></tr>"
        "<tr><td>S34</td><td>潮汕牛肉档</td><td>10:00-22:00</td></tr></table></body></html>"
    ),
    "KB-309_盘点时间.md": (
        "---\ndoc_id: KB-309\ntitle: 门店盘点时间\ntype: 规范\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 门店盘点时间\n\n"
        "| 门店 | 盘点时间 |\n|---|---|\n"
        "| 蜀香小馆 | 22:30 |\n"
        "| 江南点心铺 | 23:00 |\n"
        "| 北方面坊 | 23:30 |\n"
        "| 潮汕牛肉档 | 21:30 |\n"
    ),
    "KB-310_会员折扣.md": (
        "---\ndoc_id: KB-310\ntitle: 会员折扣\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 会员折扣\n\n金卡会员全场 8.8 折。\n"
    ),
    "KB-311_优惠叠加.md": (
        "---\ndoc_id: KB-311\ntitle: 优惠叠加\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-07-01\n---\n# 优惠叠加\n\n会员折扣不能与满减活动叠加使用。\n"
    ),
}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("review3")
    make_pos_db(root / "data" / "pos.db", stores=STORES, products=PRODUCTS, sales=SALES)
    make_kb(root / "kb", KB, attachment=False)
    with fresh_client(root / "data", root / "kb", root / "var", "2026-12-01") as http:
        yield http
