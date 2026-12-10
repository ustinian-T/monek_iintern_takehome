# 第一轮交付 · 餐饮经营指标与知识库检索

服务使用 Python 3.12、FastAPI 和 SQLite。无需大模型、Key 或前端。系统日期默认为 2026-09-01。

[最终验证与明细](VERIFICATION.md) · [调试记录](DEBUG_LOG.md) · [排序与换库逐题复盘](RANKING.md) · [测试设计](docs/TEST_PLAN.md) · [接口契约](docs/API_CONTRACT.md)

## 启动与重建

从仓库根目录开始。请确认 python 指向 Python 3.12。创建环境时，Windows 也可用 py -3.12，Linux 或 macOS 可用 python3.12。

```sh
cd starter
python -m venv .venv
# Linux / macOS 激活
source .venv/bin/activate
# Windows PowerShell 改用 .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m kbqa.rebuild
python -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8000
```

健康检查在 http://localhost:8000/api/health 。替换根目录 data 和 knowledge_base 后，先停服务，在 starter 中执行 **python -m kbqa.rebuild**，再重启。这样进程会重新打开数据库并载入新索引。Linux 也可用 make rebuild。自定义目录可设置 DATA_DIR、KB_DIR 和 VAR_DIR，重建与运行时保持一致。清洗表和索引默认写入 starter/var。旧交接文档中的 .cache 路径已停用。

## 验证

另开终端，在仓库根目录激活同一环境后执行。

```sh
python -m compileall -q starter/kbqa starter/tests
python -m pytest starter/tests -q
python eval/run_eval.py --base-url http://localhost:8000 --questions eval/public_questions.jsonl --out starter/var/eval
```

## 第一轮结果

使用 Python 3.12.14 从 Git 导出的干净副本重建，得到 18,168 条有效明细、35 篇文档和 186 个片段。**全仓 292 项测试及 36 个子测试通过**，其中服务 186 项、评测器 106 项。独立环境首次运行曾遇到一次评测器模拟连接中止，单项和全仓复跑均通过。测试客户端还有一条依赖弃用警告，详见[重跑记录](VERIFICATION.md)。

| 检查 | 接手原版 | 首次修复 | 最终验证 |
|---|---:|---:|---:|
| 官方指标 | 2/6 | 6/6 | 6/6 |
| 官方检索 | 5/15 | 15/15 | 15/15 |
| 官方健康 | 0/1 | 1/1 | 1/1 |
| 官方总分 | 7/22 | 22/22 | **22/22** |
| 公开检索首条文档命中 | 未单独统计 | 12/15 | 15/15 |
| 追加 12 题首条文档命中 | 未测 | 9/12 | 12/12 |

第一次满分后继续检查正文，发现检索能找到正确邮件却只给出免责声明。最后一次复核改用片段验收，要求首条能提供证据，前五包含全部人工标注的必要片段。15 个原问、15 个改写和 12 个追加问题从 35/42 提升到 **42/42**。复合问题仍需合读多个片段。追加题已经参与修复，只能作为回归测试。

### 验证范围

- **账本**。真实 CSV 独立逐列对账，另生成 64 套随机账本。合计核对 50,352 次汇总和 63,805 条日记录。
- **换库**。三份重编号副本通过 126 次片段检查。另生成 32 套资料，192 次检查同时核对首条来源和数值。
- **运行稳定性**。12 线程本机 HTTP 实验共 585 次请求，正常和错误响应均符合预期。另测并发启动、重建中断、缓存损坏、整数溢出、重复参数和长日期区间。

### 文档与复现

1. [VERIFICATION.md](VERIFICATION.md) 汇总当前结果、验证命令、适用范围和已知限制。[官方评测原始检查明细](docs/verification/official.json)仅将两个本机路径改成仓库相对路径。
2. [DEBUG_LOG.md](DEBUG_LOG.md) 按时间记录假设、失败证据、原始行号、提交、回归和 AI 使用方式。
3. [RANKING.md](RANKING.md) 保留各次排序实验、实际回退和纠正过程。早期成绩按当时版本记录。
4. [测试设计](docs/TEST_PLAN.md)、[最终实验明细](docs/verification/)和[历次检索输出](docs/ranking/)可用于复查。

### 接口约定与限制

重复或显式空筛选、倒序日期、空查询和非法条数返回 JSON 4xx。未知编号按无数据处理。检索先选有效版本，只有条数不足时才用被过滤版本以零分补齐。零分片段不宜作为回答依据。

以下保留原始作业说明。第二轮收到反馈后再写 LEARNING.md。

---

# Moneki.ai 全栈开发实习生（AI 产品）：实操小任务

## 时间

任务分两轮。

- 第一轮 **48 小时**，从收到本作业包起算。
- 第二轮 **24 小时**，从收到我们的反馈起算。

两轮的截止时间都以我们发给你的消息里写明的时间（北京时间）为准。
到点交，做到哪算哪；我们以截止前的最后一个提交为准。

## 背景

这份作业是一个模拟场景：一家有 5 家门店的连锁餐饮品牌，下文的“公司”都指它。
公司的运营每天要查两类东西：数字是多少（查数据库），以及按规定该怎么办（查公司文档）。

你接手的是前同事留下的一个 Python 服务。
它能启动，自带的测试也是绿的，但运营的反馈是“该搜到的文档搜不到，数字也对不上”。
你的任务是找出原因并修好它。

系统的“今天”固定为 2026-09-01，所有“现在”“最近”都以这一天为准。

## 范围

只看四个接口，定义见 `docs/API_CONTRACT.md`：

- `GET /api/health`
- `GET /api/metrics/summary`
- `GET /api/metrics/daily`
- `POST /api/retrieve`

这次不需要大模型，不需要任何 Key，也不需要做前端。
服务里还有别的接口，不在这次范围内，不用管。

## 你拿到了什么

| 目录 | 内容 |
|---|---|
| `data/` | POS 导出的数据库 `pos.db`（SQLite），以及同内容的 `sales.csv`、`stores.csv`、`products.csv` |
| `knowledge_base/` | 公司内部文档：口径手册、制度、通知、门店档案、店长周报、参考表，格式有 `.md`、`.txt`、`.html` |
| `starter/` | 前同事留下的服务，附交接文档 |
| `eval/` | 公开题库 `public_questions.jsonl` 和评测脚本 `run_eval.py` |
| `docs/API_CONTRACT.md` | **必须遵守的 API 契约**，我们用同一个脚本评测所有人 |

`sales` 表：

| order_id | date | store_id | product_id | qty | amount | payment |
|---|---|---|---|---|---|---|
| 订单号 | 日期 | 门店外键 | 商品外键 | 数量 | 金额 | 支付方式 |

`stores`：store_id / store_name / category / district。
`products`：product_id / product_name / product_category / unit_price。

数据按真实 POS 导出的样子生成，有重复、缺失、格式不一和脏外键。
怎么清洗、营业额怎么算、退款算不算，公司有成文口径，就在知识库里。
知识库也和真实情况一样：有过期的旧版本，有互相矛盾的说法，有估算的数字，不是每份文档都可信。

## 开始之前：把服务和评测跑起来

需要 Python 3.12，开两个终端。

终端 A，从作业包根目录（也就是这份 README 所在的目录）开始：

```bash
cd starter
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt   # 装了 uv 的，也可以用 make setup 代替这两行
make rebuild                                  # 从 ../data 和 ../knowledge_base 生成清洗表和检索索引
make run                                      # 服务起在 http://localhost:8000
```

终端 B，在作业包根目录：

```bash
python3 eval/run_eval.py --base-url http://localhost:8000 --questions eval/public_questions.jsonl
```

第一次跑分很低是正常的。
评测脚本只依赖 Python 标准库，更多用法见 `eval/README.md`。

## 第一轮：找出原因并修好

1. 先跑一遍公开评测，记下初始得分。
2. 找出它答错的根因并修好。
   问题不止一处，而且会互相遮挡：修掉一处之后分数可能纹丝不动，因为下一处还坏着。
3. 写 `DEBUG_LOG.md`，每个问题一条，格式如下：

   | 项 | 写什么 |
   |---|---|
   | 现象 | 你是怎么注意到的（哪道题、哪个输出、哪条日志） |
   | 假设 | 你当时的猜测，包括猜错后排除掉的 |
   | 验证 | 你做了什么实验来证实或排除，贴关键输出 |
   | 根因 | 具体到文件和行 |
   | 修复 | 对应的 commit |
   | 回归测试 | 测试名，以及它在修复前确实是红的证据 |

4. 在 `DEBUG_LOG.md` 末尾加一节“AI 用法”：用了哪些工具；AI 给过你哪些错误的诊断或错误的修复，你是怎么发现的。
   没用 AI 的，写明没用即可。

你可以在 starter 上直接改，也可以用别的技术栈重写。
即使重写，对 starter 里这些问题的根因分析仍然要交。

## 第二轮：根据反馈改进

第一轮截止后，我们会把你的服务接到另一份数据和知识库上（结构相同，数字不同，文档有增有改），用另一套题跑一遍。
然后把评测报告、那份数据、那份知识库和那套题一起发给你。

收到后你有 24 小时：

1. 根据报告继续改进。
2. 写 `LEARNING.md`，一页以内，回答三个问题：
   - 做这个任务之前你不会、现在会了的是什么，你是怎么学会的。
   - 第一轮里你哪个判断是错的，后来是怎么发现的。
   - 如果再给你一周，你会接着做什么，为什么。

这一页请用你自己的话写，写具体的事。

## 硬性要求

- **不要修改 `eval/`、`data/`、`knowledge_base/` 里的任何文件**。
  评测时我们会把这三个目录换成自己的版本。
- **不要把题目的答案、数字或文档内容写死在代码里**。
  换了数据和知识库之后，执行你的重建命令，服务应当照常工作。
- **按过程分次提交**。
  只有一个提交的仓库不看。
- 需求有模糊的地方，自己拍板，把假设和理由写进 `DEBUG_LOG.md` 或 README，然后继续往下做。

## 提交什么

1. 代码托管在 GitHub，完成后把仓库链接发给我们。
   默认 public；如果你希望 private，先告诉我们。
2. 仓库根目录的 `README.md`：跑起来的步骤，包含重建命令。
3. 仓库根目录的 `DEBUG_LOG.md`（第一轮）。
4. 仓库根目录的 `LEARNING.md`（第二轮）。

## 我们怎么看

- 我们按你的 README 在干净环境里把服务跑起来，用评测脚本打分。
  分数只是门槛，不是排名。
- 我们更看重三件事：你怎么定位问题，你怎么确认修好了，你从反馈里学到了什么。
- 题目之外你觉得该做的事，做了就写进 README，我们会看。
- 可以使用任何 AI 编程工具，这也是我们团队日常的开发方式。
  用 AI 不减分；说不清哪些是自己的判断才减分。

## 线上面试

两轮都完成后，我们会邀请一部分同学参加 30 分钟的线上面试，屏幕共享，用你自己的作品。
不考八股。
内容是讲你自己的调试过程、现场学一样新东西并用上、现场定位一个小问题。
现场同样可以用 AI 工具。

## 最后

不要默认任何人说的都是对的，包括前同事的交接文档。
