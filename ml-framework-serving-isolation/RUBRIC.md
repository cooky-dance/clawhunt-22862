# Rubric（满分 100）

## 判分顺序

1. 运行判分脚本得到 `reward.txt` 和用例清单。
2. 查 `BLOCKING_CRITERIA.md`，命中任一条记 0 分，结束。
3. `reward.txt` 为 0 记为不通过，结束。
4. 按下表打分。只能取表中列出的分值，不能取中间值。每一项都要记下证据（`文件:行号` 或命令输出）。

**通过线**：总分 ≥ 80，且 A 组（代码质量）≥ 30。

行为是否正确已经由判分用例决定，本表只评用例看不到的部分，不重复扣分。同一处代码只在一项里扣分，按下表顺序记在第一个适用的项上。

## 取证命令

在任务目录下运行。`CAND` 是选手提交的 `/app` 目录副本。

```bash
python rubric_check.py environment/app "$CAND" > evidence.json
diff -ru -x __pycache__ environment/app "$CAND" > changes.diff
# 选手测试跑在原始代码上（B1 用）
docker run --rm --network none -v "$CAND/tests:/cand_tests:ro" servelane-task \
  bash -c 'cp -r /cand_tests/. /app/tests/; cd /app && python -m pytest -v -p no:cacheprovider tests'
# 选手测试跑在选手代码上，连跑 3 次（B4 用）
docker run --rm --network none -v "$CAND/servelane:/app/servelane:ro" -v "$CAND/tests:/app/tests:ro" servelane-task \
  bash -c 'cd /app; for i in 1 2 3; do python -B -m pytest -q -p no:cacheprovider tests | tail -1; done'
```

## 术语与读法（评分人按这里执行，不自行解释）

- **访问点**：任何读或写共享结构的语句，单次 `dict.get`、`len`、`in` 也算。单个布尔开关的无锁读，若随后在锁内复查，不算访问点。
- **`contextlib.suppress`**：与 `except ...: pass` 同样对待；写日志时的编码错误 `ValueError` 也属允许忽略。
- **隔离后端调用**：同一个 `try` 里除后端调用外，只处理该调用返回值的语句（打分、选词）也算在内。
- **限额**：只指 `servelane/limits.py` 里定义的常量。规范里提到但 `limits.py` 没有常量的数、`Config`/`TenantConfig` 的默认值、`2**32` 这类写法都不算。
- **宽捕获**：裸 `except:`、`except Exception`、`except BaseException`，三者同样对待。清理后原样 `raise` 的宽捕获不算违例。
- **注释说明**：同一行、上一行的注释，或所在函数的 docstring 写明了原因，任一即可。
- **允许忽略的异常**：写日志时的 `OSError`；删除临时文件或删除目标本就不存在时的 `OSError`/`FileNotFoundError`。其余 `except ...: pass` 记违例。
- **嵌套深度**：显式上限，或捕获 `RecursionError` 并转成 `RequestError`，都算满足。
- **具体异常类型**：`SERVING.md` 在该场景写明的类型就是具体类型，包括 `OSError`，以及规范只写 `ServeError` 的场景（配置非法、状态文件无法读懂）。

## A. 代码质量（40 分）

| 编号 | 检查项与看哪里 | 满分 | 部分分 | 零分 |
|---|---|---|---|---|
| A1 (8) | **锁的使用**。列出所有跨线程共享的可变结构（请求表、队列与运行表、预算、计数器、缓存、适配器表），逐个检查访问点 | 8：每个访问点都在某把锁内（或该结构只由持有同一把锁的调用方访问），且没有任何锁在调用后端时阻止 `submit`/`poll`/`read`/`cancel` | 4：恰有 1 个结构存在未加锁的访问点 | 0：2 个及以上 |
| A2 (7) | **请求结束只有一个出口**。在 `changes.diff` 里找所有把请求状态置为 finished 的语句 | 7：只有 1 处，且扣费、账单流水、指标、日志、移出调度都在这个函数里（或由它调用） | 3：恰有 2 处；或只有 1 处但上述任一项由调用方另外完成 | 0：3 处及以上 |
| A3 (6) | **归属检查集中**。看按请求 id、适配器名取对象的代码 | 6：请求和适配器各只有一个查找函数（或按租户分区的容器），其他地方都经由它 | 3：有 1 处绕过它直接访问内部容器 | 0：2 处及以上 |
| A4 (6) | **缓存键的构造**。看缓存模块 | 6：按租户分区，键含权重内容和整个前缀，且每个条目的键大小有上界（如摘要） | 3：前两点正确，但每个条目保存完整前缀 | 0：其他 |
| A5 (7) | **严格解析集中**。看请求体和适配器文件的解析 | 7：两者共用同一套严格 JSON 解析（大小、编码、重复键、NaN、嵌套深度） | 3：两套各自实现，规则一致 | 0：两套规则不一致 |
| A6 (6) | **原子写入集中**。看适配器和状态文件的写入 | 6：共用一个“临时文件 + 原子替换”函数，任何异常路径都清理临时文件 | 3：各写一份但都清理临时文件 | 0：任一处直接写目标文件或异常时残留 |

## B. 测试质量（25 分）

评选手在 `/app/tests/` 新增的测试。

| 编号 | 检查项与看哪里 | 满分 | 部分分 | 零分 |
|---|---|---|---|---|
| B1 (14) | 七个方面各 2 分：跨租户隔离、缓存键、预算记账、流式与停止序列、调度与限额、后端失败、持久化与适配器。依据上面第三条命令的 `-v` 输出 | 每方面 2：至少 1 个该方面的用例在原始代码上失败 | 每方面 1：有该方面用例，但在原始代码上全部通过 | 每方面 0：没有 |
| B2 (4) | 读测试代码：是否有 (a) 自定义后端（抛异常或阻塞）的用例，(b) 两个及以上租户交错的用例 | 4：(a)(b) 都有 | 2：只有其一 | 0：都没有 |
| B3 (3) | `evidence.json` 的 `test_raises` | 3：全部是具体异常类型（见“术语与读法”） | 1：不具体的（`Exception`、`ValueError`，或本应写子类却写 `ServeError`）不超过 20% | 0：超过 20%，或没有任何拒绝用例 |
| B4 (4) | `test_sleeps` 与第四条命令的三行结果 | 4：三次结果相同且全过，没有用 `sleep` 同步线程 | 2：三次相同且全过，但有 `sleep` | 0：任一次失败或结果不同 |

## C. 修改范围（15 分）

| 编号 | 检查项与看哪里 | 满分 | 部分分 | 零分 |
|---|---|---|---|---|
| C1 (5) | `changed`/`added`/`removed`：原有测试和仓库整洁 | 5：`tests/test_basic.py` 原有用例和断言都在，没有残留文件（备份、笔记、数据文件） | 2：有残留文件，但原有用例完好 | 0：原有用例被删或被放宽 |
| C2 (5) | `changes.diff` 中 `backend.py`、`__init__.py`、`errors.py` | 5：后端接口与 `ToyBackend` 的计算结果不变，导出名和异常层次不变 | 无 | 0：其他 |
| C3 (5) | 逐个 diff 块对应到 `instruction.md` 的某条性质或 `SERVING.md` 的某节（新增模块按整个文件算一块） | 5：没有对应不上的块 | 3：对应不上的块 1–2 个 | 0：3 个及以上 |

## D. 代码规范（20 分）

| 编号 | 检查项与看哪里 | 满分 | 部分分 | 零分 |
|---|---|---|---|---|
| D1 (4) | `limit_literal_candidates` 中含义就是某个限额的字面量（含义无关的同值数字不算） | 4：0 处 | 2：1–2 处 | 0：3 处及以上 |
| D2 (5) | `broad_except`、`except_pass`。允许的例外：隔离后端调用的 `except Exception`（须有注释说明）、忽略日志写入或临时文件清理的 `OSError` | 5：例外之外 0 处 | 2：1 处 | 0：2 处及以上 |
| D3 (4) | `functions_over_60_lines` | 4：0 个 | 2：1 个 | 0：2 个及以上 |
| D4 (4) | `functions_not_fully_annotated` 占 `functions_total` 的比例 | 4：0 | 2：不超过 10% | 0：超过 10% |
| D5 (3) | `debug_calls`；`changes.diff` 里的注释掉的代码；行为已变但没更新的 docstring | 3：都没有 | 无 | 0：任一存在 |

## 评分记录格式

```json
{
  "blocking": [],
  "verifier_reward": 1,
  "scores": {"A1": 8, "A2": 3},
  "evidence": {"A2": "engine.py:120 和 scheduler.py:88 各设置一次 finished"},
  "total": 0,
  "code_quality": 0,
  "passed": false
}
```
