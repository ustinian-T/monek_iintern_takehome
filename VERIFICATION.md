# 验证记录

## 第二轮 · 按时点选择制度版本

出题方第一轮第三套题的反馈为 39/42。本轮只收到三道未通过的问句和构造条件。下表区分公开评测、本地回放和额外生成的用例。服务从 `git archive b951dad` 导出，使用 Python 3.12.14 编译和重建。原库 18,506 条交易保留 18,168 条，索引 35 篇、186 个片段。所有版本变体只写在临时目录。

| 检查 | 实测结果 |
|---|---|
| 反馈三题 | HTTP 接口修前 0/3，修后 3/3。包含对应退款期限或赠送金额的原文均排在第一，且为正分、非补位。[修前](docs/verification/round2/before.json) · [初次修复](docs/verification/round2/after.json) · [最终检索与问答](docs/verification/round2/acceptance.json) |
| 版本专项 | 首批 42 项从 23 项失败缩减至 2 项失败。继续增加切换日前、月初、短问句和同名事件等 10 项，原第二轮最终 52/52；独立复查增加无版本链未来制度用例后为 53/53。最终增加 [23 项跨接口和换库用例](starter/tests/test_policy_acceptance.py)，共 [76/76 通过](docs/verification/round2/focused.txt)。这些测试已计入全仓总数。[定位过程](DEBUG_LOG.md#round-two) · [专项源码](starter/tests/test_policy_versions.py) |
| 独立生效日边界 | 新建不参与修复的 KB-901/KB-902 临时库，修复前未来版本在五月和“现在”均为正分命中；`2ff6f6a` 后仅 KB-901 真实命中，KB-902 被过滤，补位则为零分且带 `padded: true`。 |
| 逐日检索 | 在三版退款库及三份打乱编号、加入干扰文档的副本上，逐日检查 2026-01-01 到 2026-09-01。244 天 × 3 种日期写法 × 4 个问法 × 4 份库，共 11,712 次检索。有效条款在首位 11,041 次、第二位 667 次、第三位 4 次。同链其他版本没有正分命中。[脚本](docs/verification/verify_policy_dates.py) · [逐版本名次统计](docs/verification/round2/calendar.json) |
| 全仓测试 | 本次完整复跑 **1,010 项通过，另有 36 个子测试通过**。FastAPI TestClient 输出 1 条依赖弃用警告。[复跑输出](docs/verification/round2/pytest.txt) |
| 公开评测 | HTTP 共 22/22。指标 6/6、检索 15/15、健康检查 1/1。[逐题报告](docs/verification/round2/official/report.md) · [原始计分项](docs/verification/round2/official/report.json) |
| 排序与换库 | 公开检索 [15/15 首位](docs/verification/round2/ranking.json)，原问及改写 [120/120 首位](docs/verification/round2/sensitivity.json)，[片段依据 42/42](docs/verification/round2/support.json)。另测 [126 次重编号及 192 次合成库查询](docs/verification/round2/corpora.json)，均通过。 |
| 交易及并发 | 原库和 64 套生成账本共 [50,352 次汇总、63,805 条逐日记录](docs/verification/round2/sales.json)通过对账。冷启动、串行与并发合计 [585 次 HTTP 请求](docs/verification/round2/http.json)符合预期。 |

**早期版本首次运行异常。** [首次全仓输出](docs/verification/round2/pytest-first.txt)记录 985 项通过、1 项失败。评测器的 `TestAdversarialResponses.test_huge_response_body` 使用自建 HTTP 服务返回超大正文，断言期待含 MB 的拒绝原因，实际遇到 Windows 连接重置 10054。单独连跑五次，首次再次出现重置，其后四次通过。在同一份代码上完整复跑通过。该项没有调用业务服务，未修改评测器、屏蔽用例或放宽断言。输出中的本机绝对路径已整理为相对路径。

**复跑。** 在根目录按下列顺序执行。运行公开评测前按 [README](README.md) 启动服务。日历扫描直接调用检索器，反馈三题则由 TestClient 调用公开接口。

```sh
python -m compileall -q starter eval docs
python -m pytest -q starter/tests/test_policy_versions.py starter/tests/test_policy_acceptance.py
python -m pytest -q starter/tests eval/tests
python docs/verification/verify_policy_dates.py starter/var/calendar.json
python docs/ranking/audit.py starter/var/ranking.json
python docs/ranking/sensitivity.py starter/var/sensitivity.json
python docs/ranking/check_support.py starter/var/support.json
python docs/verification/verify_corpora.py starter/var/corpora.json
python docs/verification/verify_sales.py starter/var/sales.json
python docs/verification/verify_http.py starter/var/http.json
python eval/run_eval.py --base-url http://127.0.0.1:8000 --questions eval/public_questions.jsonl --out starter/var/public-report
```

## 第一轮验证存档

## 第五轮复查

从服务提交 `0def123` 导出干净副本，在独立 Python 3.12 环境编译、重建并运行。作业原库重建保留 18,168 条交易，生成 35 篇文档的 186 个片段。专项夹具独立设置自己的账本、文档和业务日期。

| 检查 | 实测结果 |
|---|---|
| 第五轮专项 | 130/130。包含四家门店逐一与原始账本对照，以及四店和全店口径 × 六商品的 30 种现价范围。跨闰日及跨年检查比较周的每一天。这些断言计入全仓总数。[测试源码](starter/tests/test_review5.py) |
| 全仓测试 | 934 passed，另有 36 个子测试通过。FastAPI TestClient 输出一条依赖弃用警告。[完整输出](docs/verification/fifth/pytest.txt) |
| 原探针回放 | 主探针 35 问、变体 13 问、价格范围 2 问。在修前和修后使用相同账本及业务日期；保留原探针的文本输出和工具参数。[50 次问答对照](docs/verification/fifth/replay.json) |
| 官方公开评测 | 真实 HTTP，22/22。包括 6 道指标题、15 道检索题和健康检查，chat 由专项及全仓测试另验。[逐题报告](docs/verification/fifth/official/report.md) |
| 排序与替换知识库 | 15 道公开检索首位命中 15 道；原库和三份重编号库的原问与改写共 120 次首位命中。片段证据 42/42，重编号检查 126/126，32 套合成库 192/192。[名次](docs/verification/fifth/ranking.json) · [改写敏感性](docs/verification/fifth/sensitivity.json) · [片段证据](docs/verification/fifth/support.json) · [换库](docs/verification/fifth/corpora.json) |
| 全账本与并发 | 原 POS 与 64 套生成账本合计核对 50,352 次汇总、63,805 条日记录；12 线程等场景共 585 次 HTTP 请求符合预期。[账本明细](docs/verification/fifth/sales.json) · [HTTP 统计](docs/verification/fifth/http.json) |

在已装好项目依赖的 Python 3.12 环境中，从根目录执行下列命令可以复跑。官方评测前先按 README 的说明启动 HTTP 服务。历史记录中的各阶段结果保留在下方。

```sh
python -m compileall -q starter eval docs
python -m pytest -q starter/tests/test_review5.py
python -m pytest -q starter/tests eval/tests
python eval/run_eval.py --base-url http://127.0.0.1:8000 --questions eval/public_questions.jsonl --out starter/var/public-report
```

## 第四轮复查

验证对象为服务提交 `68556d9`。从 Git archive 导出到空目录，使用 Python 3.12 执行 compileall 和重建。原始 18,506 条记录中保留 18,168 条，索引为 35 篇文档、186 个片段。复查夹具的业务日期为 2026-06-15，公开数据沿用 2026-09-01，两套数据分开加载。

| 检查 | 结果 |
|---|---|
| 首批专项与扩充 | 原版本首批 36 项全部失败，扩到 59 项后 51 失败、8 通过。修复版 59 项全部通过，含跨店订单去重、闰日、时间覆盖、并列、负销量、撤销筛选及工具证据回放。[专项源码](starter/tests/test_review4_combinations.py) |
| 全仓 | 804 项通过，另有 36 个子测试通过。FastAPI TestClient 提示一条依赖弃用警告。[pytest 输出](docs/verification/fourth/pytest.txt) |
| 原探针 | 主探针 45 次问答，边界 9 次，品类 7 次，支付 8 次，变体 36 次。共 105 次，包含重复问句和多轮会话。逐题对照与自动断言分别留存。[修前与修后输出](docs/verification/fourth/probe-replay.json) |
| 公开 HTTP 评测 | 22/22，含 6 个指标题、15 个检索题和 1 个健康检查。公开集不含 chat 题。[官方逐题报告](docs/verification/fourth/official/report.md) |
| 证据与换库检索 | 42/42、126/126、192/192。[证据检查](docs/verification/fourth/support.json) · [换库结果](docs/verification/fourth/corpora.json) |
| 独立账本与并发 | 50,352 次汇总与 63,805 条日记录核对通过；585 次 HTTP 请求符合预期。[账本对照](docs/verification/fourth/sales.json) · [并发记录](docs/verification/fourth/http.json) |

以下命令在装好项目依赖的 Python 3.12 环境中，从仓库根目录执行。专项用例自动创建临时账本、知识库和会话，不需要大模型 Key。

```sh
python -m compileall -q starter/kbqa starter/tests
python -m pytest -q starter/tests/test_review4_combinations.py
python -m pytest -q starter/tests eval/tests
```

## 第三轮复查

代码 e89c538 从 Git 导出到空目录，在独立 Python 3.12 环境运行编译、重建和全仓测试。第三轮测试使用原探针里的独立门店、商品、销售和知识库，日期固定为 2026-12-01。下方早期表格保留当时运行的历史数字。

| 验证 | 结果 |
|---|---|
| 第三轮专项 | 45 项通过，覆盖指标顺序、多维度、日历区间、基期和差额、条件清除、逐对象证据、缺失和歧义。可在 starter 执行 python -m pytest tests/test_review3.py -q |
| 全仓测试 | 639 项服务测试与 106 项评测器测试通过，另有 36 个子测试通过。[pytest 输出](docs/verification/third/pytest.txt) |
| 原探针回放 | 按原会话顺序分别回放 72 和 78 次提问，保存题面、答复类型、引用文档和答案的前后对照。[probe30](docs/verification/third/probe30.json)、[probe31](docs/verification/third/probe31.json) |
| 官方 HTTP | 22/22。[逐题结果](docs/verification/third/official/report.md) |
| 检索和换库 | 42/42、126/126、192/192。[证据](docs/verification/third/support.json)、[换库](docs/verification/third/corpora.json) |
| 账本与并发 | 独立汇总 50,352 次，日记录 63,805 条。HTTP 585 次请求符合预期。[账本](docs/verification/third/sales.json)、[HTTP](docs/verification/third/http.json) |

## 上一轮独立夹具反馈后的验收

使用独立 Python 3.12 虚拟环境，从提交 893b999 导出空目录，先编译并重建，再运行 pytest 和真实 HTTP 评测。业务日期按各套夹具固定。以下结果均来自这份源码。

| 项目 | 结果 |
|---|---|
| 服务与评测器 | 服务 594 项，包括独立夹具 200 项。加上评测器共 700 项通过，另有 36 个子测试通过。测试客户端有一条弃用警告。[pytest 输出](docs/verification/independent/pytest.txt) |
| 官方题库 | 22/22。[逐题报告](docs/verification/independent/official/report.md) |
| 检索及换库 | 人工证据核对 42/42，重编号 126/126，合成库 192/192。[证据明细](docs/verification/independent/support.json)、[换库明细](docs/verification/independent/corpora.json) |
| 经营数据 | 独立 CSV 对账和 64 套生成账本覆盖 50,352 次汇总、63,805 条日记录。[对账明细](docs/verification/independent/sales.json) |
| HTTP 并发 | 585 次请求均符合预期状态。[请求统计](docs/verification/independent/http.json) |

## 前次复查，代码 818db08

从 Git 导出到空目录，使用独立 Python 3.12 环境，清空 PYTHONPATH，编译 starter、eval 和 docs，重建后使用真实 HTTP 运行官方评测。保留[本次完整明细](docs/verification/review/)和下方早期结果。报告中的机器绝对路径已替换为相对路径或环境标记。

| 单独核验 | 结果 |
|---|---|
| [复查、服务、全仓三次 pytest 输出](docs/verification/review/pytest.txt) | 复查 172/172，服务 394/394，全仓 500/500，另有 36 个子测试通过。三个集合有包含关系。仅见测试客户端弃用警告 |
| [官方 HTTP](docs/verification/review/official/report.md) | 22/22，健康检查 18,168 行、35 篇、186 段 |
| [片段证据](docs/verification/review/support.json) | 42/42，另存原问、追加问法和敏感性实验 |
| [换库](docs/verification/review/corpora.json) | 重编号 126/126，合成 192/192。中途有 [32 个失败](docs/verification/review/history-regression.json) |
| [独立对账](docs/verification/review/sales.json) | 真实数据加 64 套生成账本，50,352 次汇总和 63,805 条日记录全部相符 |
| [真实 HTTP 并发](docs/verification/review/http.json) | 585 次请求符合预期，包括预期的 400 和 422 |

复现命令沿用下方步骤。仅跑复查可在 starter 执行 python -m pytest tests -q -k test_review_ 。敏感性实验在根目录执行 python docs/ranking/sensitivity.py starter/var/sensitivity.json 。若需核对首次失败，使用提交 620e2bc 的独立副本，见[原始清单](docs/verification/review-before.txt)。新增测试不要求大模型凭据。当前结果不能估计未知数据上的通过率。

## 早期基线与可复现实验

以下历史记录对应服务提交 c738dcd 和验证脚本提交 a7780ce。早期结果保留在 [DEBUG_LOG.md](DEBUG_LOG.md) 和 [RANKING.md](RANKING.md)。从 Git 导出源码后，在没有旧清洗库和索引的目录重新编译、重建、启动和评测。系统业务日期固定为 2026-09-01。

另建独立虚拟环境，清空 PYTHONPATH，仅按 starter/requirements.txt 安装。pip check 未发现依赖冲突。实际版本见 [tested-versions.txt](docs/verification/tested-versions.txt)。该文件用于复现实验，不要求其他环境一律采用 Windows 上的同一组依赖。

## 一眼看结果

| 检查对象 | 实际运行范围 | 结果与明细 |
|---|---|---|
| 全仓自动测试 | 服务 186 项，评测器 106 项，另有 36 个子测试 | 全部通过。有一条测试客户端依赖弃用警告 |
| 官方 HTTP 评测 | 指标 6、检索 15、健康 1 | [22/22](docs/verification/official.json) |
| 原题与额外问法 | 15 原问、15 改写、12 追加 | [证据检查 42/42](docs/ranking/support-final.json)，修复前为 [35/42](docs/ranking/support-before.json) |
| 真实 POS | 18,506 条输入，18,168 条有效明细，161 种筛选组合 | [逐行及区间全部相符](docs/verification/sales.json) |
| 64 套随机账本 | 44,800 条输入，19,200 条有效明细 | [每个种子的核对计数](docs/verification/sales.json)均通过 |
| 替换知识库 | 3 份重编号副本各 42 问，32 份新合成库各 6 问 | [126/126 和 192/192](docs/verification/corpora.json)，首次构建与缓存回读一致 |
| 真实 HTTP 并发 | 12 个线程，585 次本机请求 | [全部符合预期](docs/verification/http.json)，没有 500 |

[重编号和改写的逐题名次](docs/verification/sensitivity.json)与[修复前换库回退样例](docs/verification/replacement-failures.json)均已保留。

这些数字有交叉。例如公开的 15 问也出现在 42 问里。重复换编号、回读缓存和并发重放用于检查一致性，不能合计为独立问题数。

## 重跑时出现过的异常

保留了[三次全仓输出](docs/verification/pytest-runs.txt)，其中警告的本机安装路径已简化。干净副本首次 292/292。独立虚拟环境第一次为 291 通过、1 失败。失败发生在评测器自身的 test_ten_thousand_nested_arrays，Windows 返回连接中止 10053，断言期待的“嵌套”错误没有出现。该用例在 eval/tests/test_run_eval.py 自建模拟服务器，未调用本项目服务。单项复跑通过，随后同一环境完整复跑为 292 通过和 36 个子测试通过。没有修改、跳过或屏蔽该测试。连接中止的底层原因未确定，仍可能偶发。

另直接向本服务发送一万层嵌套数组和五千位整数，均得到 JSON 400。非有限条数、孤立代理码和对象型条数返回 JSON 422。独立环境的公开评测仍为 22/22，片段检查 42/42。Starlette 对 TestClient 使用 httpx 发出弃用提示，当前版本可用，后续升级需再验证。

## 销售账本如何对账

服务从 pos.db 读数据。[独立脚本](docs/verification/verify_sales.py)从同包 CSV 重新计算预期值。它用 datetime.strptime 解析日期，以七列元组集合去重，直接比较每个保留字段及退款标记，并另查总行数。这样即使两次错误恰好抵消了营业额，也能发现缺行、多行和归属错误。两份输入来自同一次导出，无法发现源系统本来就记错的交易。

汇总预期用 Python 分开累加销售和退款，用订单集合计数。客单价用整数除法的余数判断半分，独立于服务的 Decimal 舍入。日表逐日检查日期顺序、净额、单量和均价。汇总另查退款金额与净销量。

- 真实库覆盖 5 家店、21 件商品，每个维度再加入“不筛选”和“不存在的编号”，共 7 × 23 = 161 种组合。日期从 4 月 30 日到 9 月 1 日，含两端无交易日。对每组做全期日表、单日汇总、月度、全期和随机窗口查询。共核对 22,860 次汇总、161 次日表、20,125 条日记录。
- 合成库使用种子 0 至 63。先生成预期账本，再变换导出格式，打乱顺序，混入规范化后重复行及坏行。退款比例参数轮换 0%、25%、50%、75%、100%，同时覆盖纯销售、纯退款、跨年、闰日、同单跨商品和负净额。每轮更换编号并复用清洗库路径。共核对 27,492 次汇总、2,184 次日表、43,680 条日记录。
- 合计核对 **50,352 次汇总、2,345 次日表和 63,805 条日记录**。这些是直接调用查询层的对账次数。网络请求另计。
- 另做极大值故障测试。四笔明细单独都能存进 SQLite，前两笔相加就溢出，全部相抵仅余一分。旧版抛 integer overflow。现在仅遇到这种异常时改用 Python 整数累计，汇总与日表均返回 0.01。这个极端案例来自专门构造，常规随机账本没有触发它。

## 检索如何判定通过

[人工标注](docs/ranking/support.txt)先于本次排序修复提交。每题要求首条命中一个支持片段，所有必需片段均出现在前五。只统计正分且有正文的结果。两道仅问“找哪份资料”的追加题允许该文档任一段。复合题仍可能要阅读多段。标注使用本包的片段编号，切块或资料改变后需要重新核对。服务运行时不读取标注、题库或实验输出。

| 旧版没通过的问法 | 原来的问题 | 最终核对 |
|---|---|---|
| 改写 R07 | 先给备货执行细则，价格段靠后 | 首条给活动价，目标销量段也在前五 |
| 改写 R08 | “五百”没有匹配对应数字档位，先给余额退回 | 首条为储值赠送档位 |
| 改写 R12 | 只有持续时间，缺停业原因 | 前两条分别给时长和整改背景 |
| 改写 R15 | 命中员工餐概述，缺折扣规则 | 首条有折扣与叠加限制 |
| H02 | 选到班表归档，没找到发布日期 | 首条给出次月排班的发布日期 |
| H06 | “迟到”把配送问题带到考勤 | 首条为供应商表，能查到叶菜雨天配送说明 |
| H07 | 现行规范化说明压过已替代规则 | 首条为旧版缺失金额处理，现行版仍可对照 |

[公开题最终排名](docs/verification/public.json)首条 15/15，[追加题最终排名](docs/verification/additional.json)首条 12/12。追加题第一次在固定版本 7178ec6 上只有 10/12，之后已用于定位问题。最终成绩属于已知回归集。本记录不声称它们仍是盲测。

[换库脚本](docs/verification/verify_corpora.py)分两种实验。第一种沿用三套重编号库，除了同步评测端标注外，查询端只收到问题。第二种每次生成八份合成文件，改变编号、门店、日期表述、金额、名额、时刻、引用目标、编码和换行。每套查新旧制度、跨文档金额、关门时刻、限额和发布日期。逐题要求首条编号和实际数值都对，且分数大于零。32 套共享模板，验证的是变量变化。

## 运行故障和用户误操作

[故障注入测试](starter/tests/test_resilience.py)只改临时副本。[真实 HTTP 脚本](docs/verification/verify_http.py)绑定本机随机端口，不需要用户事先开服务。

| 情形 | 旧风险 | 现在的行为 |
|---|---|---|
| 同时首次访问 | 八线程实验构造了八次服务 | 进程内只初始化一次，初始化异常后可以重试 |
| 输出误指原库 | 原数据可能被清洗结果覆盖 | 写入前拒绝同一文件，含硬链接 |
| 路径含井号或百分号 | SQLite URI 可能截断路径 | 使用转义后的只读文件 URI |
| 维表冲突、索引编码失败 | 先删旧库或截断旧索引 | 同目录完成暂存并关闭，成功才替换，失败保留原文件 |
| 缓存仍是合法 JSON 但片段缺失 | 只比较输入键，无法检测产物损坏 | 同时验证产物摘要，异常或旧格式自动重建 |
| 知识库路径拼错 | 可能把旧索引替换为空 | 明确失败，真实存在的空目录仍受支持 |
| 重复传门店或日期 | 框架静默取最后一个值 | 两个指标接口均返回 JSON 400 |
| 空白、控制字符、非法编码和错误类型 | 可能无意义检索或序列化异常 | 返回 JSON 4xx，保留合法中英文、换行和表情 |
| 超长日期范围 | 一次构造数百万空日字典 | 超过 366 天时分批输出同一 JSON。实测完整十一年，最大日历范围仅检查惰性迭代前两日 |

HTTP 实验包含 12 次并发冷启动健康请求、44 个串行样本、528 次并发重放和最后一次健康检查。并发重放中有 264 次 200、96 次 400、168 次 422。错误状态均为事先指定的非法输入预期。响应还检查 JSON、排序、条数、唯一性及串并行一致性。该实验没有测公网、持续高负载或多进程吞吐。

## 复现最终检查

使用 README 安装的 Python 3.12 环境，从根目录执行。以下命令将新输出写到 starter/var，保留提交中的历史明细。请使用普通模式运行，验证脚本依赖断言。

```sh
cd starter
python -m kbqa.rebuild
cd ..
python -m compileall -q starter/kbqa starter/tests docs/ranking docs/verification
python -B -m pytest -q starter/tests eval/tests
python docs/ranking/check_support.py starter/var/support.json
python docs/ranking/audit.py starter/var/public-ranking.json
python docs/ranking/audit.py starter/var/additional.json --questions docs/ranking/additional.jsonl
python docs/verification/verify_sales.py starter/var/sales.json
python docs/verification/verify_corpora.py starter/var/corpora.json
python docs/verification/verify_http.py starter/var/http.json
```

官方评测另按 README 启动服务并执行 eval/run_eval.py。完整测试建议在干净副本运行。Windows 若系统临时目录不可写，可将 TEMP 和 TMP 指向已有的可写目录。旧版回放见[失败明细](docs/verification/final-tests-on-old.txt)，把最终 starter/tests 放回 6b8659b 后为 26 失败、160 通过。其中包含新增接口的存在性检查，不能把失败条数当成独立缺陷数。

## 适用边界

- 重建仍按停服、替换输入、重建、确认成功、启动的顺序执行。数据库和索引分别原子替换，不构成跨文件事务。若第二个文件发布失败，应排除错误并重新完成整次重建后再启动。首次初始化锁只在单一服务进程内有效。
- 排序使用词项、资料元数据和有限的语义规则。无明确关联、跨多跳、版本链缺失、全新术语和复杂数字写法仍可能排错。零分补位不能作答。未收到第二轮真实数据。
- 官方评测覆盖四个约定接口，本次另测本地 chat。仓库自带的其他测试也已运行，未验证需外部大模型凭据的在线问答。对未来任意数据、机器故障和未知输入不作零缺陷承诺。
