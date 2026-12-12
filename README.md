# Moneki 实习作业 · 餐饮经营指标与知识库检索

服务使用 Python 3.12、FastAPI 和 SQLite，从 POS 明细计算经营指标，并从公司制度和通知中检索带出处的原文。默认在本地运行，无需大模型 Key。随包数据的业务基准日为 2026-09-01。

**第二轮集中修复了按月份查询历史制度的问题。** 第一轮出题方三次评测为 22/22、29/29、39/42。按反馈在临时知识库复现后，三道题所需的条款均从前五缺失提升到首位。独立复查又补上了无版本链未来制度的生效日过滤，避免它在指定过去月份或“现在”时提前返回。出题方未提供第三份数据，最终成绩待复测。[调试过程与前五对照](DEBUG_LOG.md#round-two) · [专项测试](starter/tests/test_policy_versions.py)

服务提交 `b951dad` 在干净副本上完成公开评测 **22/22**，全仓 **1,010 项测试及 36 个子测试通过**。其中版本专项 76 项，覆盖直接检索、问答引用和跨月发布的回顾资料。[三题前五与引用](docs/verification/round2/acceptance.json) · [公开逐题报告](docs/verification/round2/official/report.md) · [全仓输出](docs/verification/round2/pytest.txt)

## 启动服务

终端 A 从仓库根目录开始，按平台创建并激活 Python 3.12 虚拟环境。

**Linux / macOS**

```sh
cd starter
python3.12 -m venv .venv
. .venv/bin/activate
```

**Windows PowerShell**

```powershell
cd starter
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

接下来在同一终端的 `starter/` 目录安装依赖、重建并启动。

```sh
python -m pip install -r requirements.txt
python -m kbqa.rebuild
python -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8000
```

打开健康检查，随包数据应返回 `status: ok`、`valid_sales_rows: 18168`、`kb_docs: 35`、`kb_chunks: 186`。换用其他数据后，这些计数随输入变化。[本机健康检查](http://127.0.0.1:8000/api/health)

## 复跑评测与测试

保持服务运行。终端 B 从仓库根目录执行公开评测。脚本只依赖 Python 标准库，逐题结果写入 `starter/var/public-report/report.md` 和 `report.json`。

```sh
python eval/run_eval.py --base-url http://127.0.0.1:8000 --questions eval/public_questions.jsonl --out starter/var/public-report
```

全仓测试同时覆盖服务和评测器。从仓库根目录，在 Linux / macOS 执行 `. starter/.venv/bin/activate`，在 PowerShell 执行 `.\starter\.venv\Scripts\Activate.ps1`，然后运行：

```sh
python -m pytest -q starter/tests eval/tests
```

## 换数据后重建

先停止服务，将新 POS 库放在 `data/pos.db`，将新文档放在 `knowledge_base/`。在已激活环境的 `starter/` 目录执行下列命令，再按上面的 uvicorn 命令启动。重建会从输入生成 `starter/var/clean.db` 和 `starter/var/index.json`。若使用自定义目录，重建与启动时应使用相同的 `DATA_DIR`、`KB_DIR` 和 `VAR_DIR`。

```sh
python -m kbqa.rebuild
```

## 接口与业务口径

| 作业接口 | 主要行为 |
|---|---|
| `GET /api/health` | 返回实际入库行数、索引文档数和片段数，以及清洗和文档加载告警。 |
| `GET /api/metrics/summary` | 在 `start` 至 `end` 的闭区间汇总净营业额、退款、有效订单数、客单价和净销量，可按门店或商品筛选。 |
| `GET /api/metrics/daily` | 逐日返回净营业额、有效订单数和客单价；区间内没有成交的日期也会保留。 |
| `POST /api/retrieve` | 接收 `query` 和 `top_k`，返回文档编号、片段编号、分数、原文和状态。零分补位带 `padded: true`。 |

销售明细按七列去重，金额逐行舍入到分。退款冲减净营业额，退款金额按正值展示；有效订单只在正销售行中按订单号去重，客单价以有效订单数为分母。文档注明适用门店和版本时，检索按查询范围及有效期筛选。[指标口径手册](knowledge_base/handbook/KB-001_指标口径手册_v3.md) · [完整接口契约与示例](docs/API_CONTRACT.md)

## 按时间检索制度

问“现在”时使用服务的业务基准日。指定日期时，旧版适用到新版生效的前一天。只指定月份时，以月末为准，尚未结束的月份最多取到业务基准日。例如随包退款政策在 6 月 15 日切换，问 6 月 14 日会找到旧版，问 6 月 15 日或只问 6 月则找到新版。跨越换版日的业务请写明日期。返回的 `status` 保留文档目前的状态，历史时点的有效条款可能标为“已废止”。

从根目录运行以下命令可以复现换版检查。第三版退款政策由测试在临时目录构造，原始文档保持不变。

```sh
python -m pytest -q starter/tests/test_policy_versions.py starter/tests/test_policy_acceptance.py
python docs/verification/verify_policy_dates.py starter/var/policy-dates.json
```

## 修复过程与交付材料

接手时，原有 17 项测试全绿，公开 HTTP 评测却只有 7/22。先将退款、同单多条明细、版本切换和片段缺失写成失败用例，再逐项修改清洗、聚合和索引。达到 22/22 后继续核对检索原文，发现命中正确文档时仍可能只返回邮件免责声明，于是把“片段是否支持答案”也加入验收。[基线与逐项调试记录](DEBUG_LOG.md) · [检索排序复盘](RANKING.md)

额外验证覆盖 64 套生成账本、32 套合成知识库和 585 次本机 HTTP 请求。公开题之外，本地 `/api/chat` 还复查了报价、目标和异常解释。例如，通知售价为 22 元时，两家门店最近实收分别为 20 元和 25 元，回答和工具证据都保留各自的门店筛选。[验证范围与复跑命令](VERIFICATION.md) · [第五次复查的 50 次问答对照](docs/verification/fifth/replay.json)

| 材料 | 阅读内容 |
|---|---|
| [DEBUG_LOG.md](DEBUG_LOG.md) | 现象、假设、验证、根因、修复提交、回归用例，以及 AI 误判的纠正过程。 |
| [VERIFICATION.md](VERIFICATION.md) | 最新结果、各阶段独立夹具、账本对账、换库和并发检查的原始明细。 |
| [测试设计](docs/TEST_PLAN.md) · [服务测试源码](starter/tests/) | 业务预期如何从原始交易或制度条款推出，以及异常输入和边界的断言。 |
| [LEARNING.md](LEARNING.md) | 一页学习记录，说明如何定位问题、修正判断和安排后续验证。 |
| [原始作业说明](https://github.com/ustinian-T/monek_iintern_takehome/blob/ead68f91b92281fbdeb92c0a5446d1f75dc27d50/README.md) | 两轮任务、提交要求和评分方式的原文。 |
