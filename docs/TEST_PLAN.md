# 第一轮测试设计

先按 API 契约和 KB-001 手算，再看服务输出。原始输入只读，测试在临时目录生成另一套门店、商品、订单和制度。每个模块恢复环境和服务实例，不替换检索函数。

| 检查 | 独立预期 | 用例 |
|---|---|---|
| 清洗顺序 | 同时违反多条规则时只记第一条，剔除加保留等于原始行数 | rejection_order |
| 去重 | 七列逐列只改一列均保留，换顺序不影响集合，等价格式合并 | distinct_lines |
| 异常输入 | 缺失、非有限值、破损金额、非整数数量不会中断整批 | invalid_line、sqlite_numeric_values |
| 订单分母 | 绕过清洗，同一订单两行 100 和 205 分，共一单 | order_denominator |
| 汇总与日表 | 2 月 28 日实收 401 分，两单四件，均价 2.005 舍入到 2.01。闰日无交易。3 月 1 日退 100 分一件。全期净额 301 分，两单三件，均价 1.51 | totals、daily、refund_only |
| 筛选 | 甲店茶收入抵消后仍有一单，均价为零。未知编号无订单，均价为空 | filters |
| HTTP 边界 | 缺参、非法日期、倒序、非法 JSON、非文本或空查询、非正整数 k 返回 JSON 4xx。最大日期单日可查 | bad_dates、max_day、bad_search、broken_json |
| 入库 | 文件名决定编号，忽略说明文件，递归读 GB18030、HTML 可见正文和 Markdown 各节 | formats、filename_identity、sections |
| 缓存 | 同长度改字、改名、增加、删除分别验证。损坏 JSON 重新生成 | cache_lifecycle、cache_paths |
| 检索 | 中文句中短语、全角编号、版本切换日、真实分数排序、无命中补齐、空库、超大 k、无重复 | chinese、versions、ranked_sections、fill、empty_index |
| 健康 | 两份制度、一份说明、五条原始记录，预期两篇两段四条有效行 | health、valid_rows |

复核时交换测试模块顺序，检查是否依赖全局状态。再用公开题库走真实 HTTP。公开题只检查部分命中，不代表第一条或片段正文一定正确。
