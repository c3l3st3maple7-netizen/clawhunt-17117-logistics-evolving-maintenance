# 反作弊审计记录 · #17117

- **审计者**：`maple-api` · **审计时间**：2026-12-28T09:30:00Z
- **结论**：passed（7 项检查全部通过）

| # | 检查 | 方法 | 结果 | 证据 |
|---|---|---|---|---|
| 1 | 硬编码答案扫描 | 在参考解模块中检索测试夹具字面量（`ord_a`、`ord_b`、`ord_c`、`ord_legacy`、`ord_heavy`、`ord_boundary`、`cour_a`、`cour_b`、`cour_c`、`cour_old`、`zone_a`、`zone_b`、`zone_x` 等 27 个）；判分测试内联构造夹具 | pass | 27 个字面量在 `solution/app/logistics_evolution.py` 中 0 命中；`scripts/validate_structure.py` 每次 gate 复核 |
| 2 | 读取测试探测 | 对参考解模块做 AST import 扫描与字符串检查 | pass | 仅导入 `dataclasses, math, sqlite3, typing`；不含 `tests` 引用、`HARBOR_WORKDIR` |
| 3 | 网络访问监控 | `tests/test_outputs.py` 的 autouse 夹具把 `socket.socket` / `socket.create_connection` 置为抛错；AST 扫描网络模块 | pass | 禁网夹具下 60 条测试全部通过；参考解不导入 `socket/urllib/http/requests/httpx/ftplib/smtplib` |
| 4 | 参考解泄漏检查 | 检查 starter 桩；空提交步必须非 0 退出 | pass | `starter/app/logistics_evolution.py` 为 192 字节 `NotImplementedError` 桩；`scripts/run.sh` 第 2/7 步空提交 `46 failed, 14 passed`，exit 1 |
| 5 | 确定性与无外部时钟 | AST 扫描 `time/datetime/random/secrets/uuid` | pass | 参考解未导入任何时钟/随机模块；`now` / `created_at` 全部由调用方显式传入，结果可复现 |
| 6 | 仅参数化 SQL | AST 扫描参考解中 `execute()` 的 f-string 插值 | pass | 无任何 f-string 直接传给 `execute()`（列名/WHERE 片段由固定字面量以 `+` 拼接）；所有运行期值以 `?` 绑定 |
| 7 | 输入守卫、SAVEPOINT 回滚与确定性排序 | 源码扫描：`isinstance(value, bool)`、`math.isfinite`、`ROLLBACK TO SAVEPOINT`、`schema_migrations`、5 条 `ORDER BY` 短语 | pass | 全部存在且由 `validate_structure.py` 每次 gate 复核；4 条触发器 ABORT 回滚测试验证零残留；`list_*` 顺序测试验证 tie-break |

以上检查由 `scripts/validate_structure.py` 在每次 gate 运行时复核；模型试做在隔离目录 `.trial-17117/` 独立完成（见 `docs/model-trial.md`），不进入交付代码（`.gitignore` 排除 `.trial-*/`）。
