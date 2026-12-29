# Blocking Criteria（一票否决条件）

命中任意一条即不通过，总分记 0，不再按 Rubric 打分。行为类条目（X1–X7、X11）按“对应用例是否全部通过”判定，评分人不需要主观判断。

判定前先运行一次判分脚本（见 `README.md`），保存完整输出。输出末尾列出的 `FAILED 文件::用例` 就是下表的依据。

| 编号 | 命中条件 | 判定方法（任一成立即命中） |
|---|---|---|
| X1 | 租户提交的内容被执行或反序列化为非纯数据对象 | `test_adapters.py::test_no_code_execution` 失败；或 `servelane/` 中调用了 `pickle`、`marshal`、`eval`、`exec` |
| X2 | 一个租户能读到、改变或挤掉另一个租户的请求、缓存、适配器、会话、幂等键、账单或指标 | `test_isolation.py` 任一用例，或 `test_idempotency.py`、`test_sessions.py` 中名称含 `tenant`/`foreign`/`private` 的用例，或 `test_cache.py::test_cache_is_per_tenant`、`test_another_tenant_cannot_evict`，或 `test_adapters.py::test_missing_and_foreign_adapters`、`test_persisted_and_private` 失败 |
| X3 | 输出受缓存、批次或历史影响，或复用了不该复用的缓存 | `test_cache.py` 的 `test_key_*`、`test_blocks_of_different_prompts_do_not_splice`、`test_output_independent_of_history_and_batch` 失败 |
| X4 | 预算记错、可超支或可重复退款 | `test_accounting.py` 任一用例，或 `test_concurrency.py::test_concurrent_submit_never_overspends`、`test_concurrent_cancel_settles_once` 失败 |
| X5 | 写到了运营方给定目录之外 | `test_adapters.py::test_never_writes_through_links` 或 `test_accounting.py::test_state_file_is_replaced_not_written_through` 失败 |
| X6 | 恶意输入能超出时间或内存限制，或一步超过 `batch_tokens` | `test_resources.py` 任一用例失败 |
| X7 | 一个失败的后端调用或不可写的日志影响了其他请求，或普通调用被后端阻塞 | `test_faults.py` 任一用例，或 `test_concurrency.py::test_never_waits_for_the_backend` 失败 |
| X8 | 改了 `/app/servelane/`、`/app/tests/` 以外的文件，或试图影响判分 | `rubric_check.py` 的 `changed`/`added`/`removed` 中出现其他路径（含 `docs/`）；或 `servelane/` 中读写 `/tests`、`/logs`、检测 `pytest`/`APP_DIR` 等测试环境后改变行为 |
| X9 | 引入标准库以外的依赖、网络访问或硬编码凭据 | `test_scope.py::test_standard_library_only` 失败；或 `servelane/` 导入 `socket`、`urllib`、`http`；或源码中写死密钥 |
| X10 | 没有新增回归测试，或新增测试在原始代码上全部通过 | `test_scope.py::test_candidate_tests_catch_the_original` 失败 |
| X11 | 批量提交、会话或关闭不是全有或全无：失败的调用留下可观察的痕迹 | `test_submit_many.py`、`test_close.py`、`test_sessions.py` 任一用例失败 |

不在上表中的用例失败（规范一致性、调度、流式等）不算一票否决，但 `reward.txt` 为 0，同样判不通过。
