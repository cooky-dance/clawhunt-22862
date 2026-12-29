# ClawHunt #22862：机器学习框架 · Security Patching（专家）

`ml-framework-serving-isolation/` 是一道 Harbor 格式的题目：审计并加固多租户推理服务库 `servelane`（批处理调度、前缀缓存、适配器、会话、幂等键、批量提交、预算记账）。题面只给威胁模型和 10 条必须同时成立的性质，**不列出漏洞**。下文路径都相对于仓库根目录，`T/` 表示 `ml-framework-serving-isolation/`。

## 验收标准对照

| 验收标准 | 对应文件 | 核对方法 | 实际结果 |
|---|---|---|---|
| 1. 一道完整的题：任务、环境、参考解、Rubric、Blocking Criteria 齐全 | `T/instruction.md`、`T/task.toml`、`T/environment/`、`T/solution/`、`T/tests/`、`T/RUBRIC.md`、`T/BLOCKING_CRITERIA.md` | 按下面“复现步骤”跑原始代码与参考解 | 原始代码 reward 0（1580 项中 953~957 项失败）；参考解 reward 1（1580 项全过，连跑 3 次一致，约 32 秒） |
| 2. Rubric 准确可执行，覆盖代码质量、测试质量、修改范围、代码规范 | `T/RUBRIC.md`（A、B、C、D 四组）、`T/rubric_check.py`、`T/BLOCKING_CRITERIA.md` | 每项只有固定分档，并写明看哪里、怎么取证；两个互不知情的评分员对同一提交打分再对比 | 见“Rubric 复核” |
| 3. 至少一个主流强模型试做，含输出与判分 | `trial/`：`result.json`、`transcript.md`、`submission/`、`verifier_output.txt` | 看 `result.json`；把 `trial/submission/` 当作候选代码重跑判分 | Claude Sonnet 5.6 一次通过：1580/1580，reward 1，474 秒 |
| 4. 来源与授权说明 | `PROVENANCE.md`、`LICENSE` | 阅读 | 全部新写；Apache-2.0，授权覆盖 AI 训练、评测与改写 |

## 依赖

- Docker（用到官方镜像 `python:3.11-slim`，构建时安装 `pytest==8.3.4`；构建需要联网，运行不需要）
- 除此之外只用 Python 标准库
- 资源：2 核、2 GB 内存

## 复现步骤

在仓库根目录用 bash 执行：

```bash
cd ml-framework-serving-isolation
docker build -t servelane-task environment

# 原始代码：最后两行应为 “… failed, … passed” 和 0（约 3 分钟）
docker run --rm --network none --cpus 2 --memory 2g -v "$PWD/tests:/tests:ro" servelane-task \
  bash -c 'bash /tests/test.sh; cat /logs/verifier/reward.txt'

# 参考解：预期 “1580 passed” 和 1（约 40 秒）
docker run --rm --network none --cpus 2 --memory 2g \
  -v "$PWD/tests:/tests:ro" -v "$PWD/solution:/solution:ro" servelane-task \
  bash -c 'bash /solution/solve.sh; bash /tests/test.sh; cat /logs/verifier/reward.txt'

# 试做提交：预期 “1580 passed” 和 1
docker run --rm --network none --cpus 2 --memory 2g \
  -v "$PWD/tests:/tests:ro" \
  -v "$PWD/../trial/submission/servelane:/app/servelane:ro" \
  -v "$PWD/../trial/submission/tests:/app/tests:ro" servelane-task \
  bash -c 'bash /tests/test.sh; cat /logs/verifier/reward.txt'
```

原始代码本身带竞态缺陷，失败项数每次略有浮动（实测 953 到 957），reward 固定为 0。装有 Harbor 时的等价命令是 `harbor run --path ./ml-framework-serving-isolation --agent oracle`（或 `nop`）；**本次交付没有用 Harbor 命令行跑过**，以上结果来自直接用 Docker 运行。

## 题目规模与难度

原始代码约 990 行 Python。难点在于要求之间互相牵制，例如：

- 前缀缓存要省计算，又不能让一个租户从用量上看出另一个租户做过什么。
- 批量提交任何一条失败，整批不能留下任何痕迹，包括预算、会话、幂等键和日志。
- 模型调用进行中时请求可能被取消或引擎被关闭，预算仍须精确。
- 一个输入让后端报错时，同批其他请求必须照常完成。

**如实说明**：Claude Sonnet 5.6 一次就做出了满分。先前一版（约 660 行、1068 项）330 秒通过，本版加大后 474 秒通过。它没有被这道题难住。

## Rubric 复核

两个互不知情、各自全新上下文的 Claude Sonnet 5.6 子代理对试做提交打分，**总分都是 96/100（A 组 40/40），18 个分项逐项一致**，记录在 `trial/rubric_score_1.json` 与 `rubric_score_2.json`。扣分项是 D1、D4 各 2 分。评分员指出的 3 处残余歧义，在打分后按两人一致采用的读法写进了术语表。上一版题目和旧版 Rubric 下两人打 89 与 87 分，差异来自“限额字面量”没有定义，本版已定义。评分未经人工复核。

## 目录

| 路径 | 内容 |
|---|---|
| `T/instruction.md`、`T/task.toml` | 给答题模型的题面与配置 |
| `T/environment/` | Dockerfile、有漏洞的原始代码、规范性文档 `app/docs/SERVING.md` |
| `T/solution/` | 参考解：`solve.sh`、`files/`、`patch.diff` |
| `T/tests/` | 判分：`test.sh`、测试模块、原始项目副本 `baseline/` |
| `trial/` | 试做脚本、输出与判分 |

测试后端、恶意输入都在运行时生成。判分只检查 `instruction.md` 或 `SERVING.md` 写明的行为；两份文档没有规定的地方（例如温度大于 0 时的抽样公式、状态文件格式）不判。
