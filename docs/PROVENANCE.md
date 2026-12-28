# 可追溯性 / Provenance · #17117

| 项 | 内容 |
|---|---|
| 任务 ID | 17117 |
| 标题 | 物流调度服务多轮需求演进：版本化迁移、重量上限调整兼容旧单、分区分级 SLA、超时改派与容量护栏 |
| 类型 / 领域 | 多轮需求演进的持续维护 · 物流调度 · expert · Ultra Long Horizon（估算 18h / 72h 窗口） |
| 作者 | maple-api（原创，2026-12-25 初版；2026-12-28 第三方对抗性 QA 加固） |
| 初版位置 | 本地 PoC `bids-20261225/17117`（归档，不改动） |
| 加固版本 | `poc-17117`（本仓库，公开 GitHub 仓库交付） |
| 构造方式 | 依据题面规格从零编写参考解、判分测试、变异体、遥测回放与审计记录；未使用任何第三方代码、题面或数据集 |
| 外部素材 | 无。所有订单号、骑手号、区域名、重量、优先级与时间戳均为测试内联生成的虚构夹具 |
| 真实数据 / 凭证 / 隐私 | 无（审计脚本对夹具字面量与凭证形态做静态扫描，0 命中） |
| 运行期依赖 | Python 3.12 标准库 + sqlite3（PSF License / Public Domain） |
| 判分工具依赖 | pytest、ruff、mypy、PyYAML（MIT 系许可，仅开发/判分） |
| 授权 | 见根目录 `LICENSE` 与 `docs/SOURCES.md`：允许买方用于 AI 模型训练与评测、改写加工与再分发 |
| 复现产物 | `docs/test-results.txt`（`sh scripts/run.sh` 原样输出，绝对路径已脱敏）、`docs/mutation_report.json`、`docs/run-telemetry.jsonl`、`docs/audit_record.json` |
| 提交历史 | 公开仓库 `clawhunt-17117-logistics-evolving-maintenance` 的 Git 提交保留每一步构造记录 |

## 对抗性 QA 加固记录（2026-12-28）

| # | 发现 | 处置 |
|---|---|---|
| 1 | 初版 `instruction.md`（3,481 字节，21 行）只有 6 条目标概述：未列 27 个公共常量取值、15 个异常与基类、`ReassignResult` 字段、v1–v4 表 DDL 列序与索引、旗标名、`detail` 逐字格式、`dispatch_log.round` 语义、校验通则、18 个函数签名与判定顺序、排序/tie-break 规则、等号边界 → 仅依据题面的模型必然漏实现或口径不一致 | 重写 `instruction.md`（18,811 字符，395 行）：逐字列全上述规格与顺序；`test_instruction_documents_public_api` 校验 100+ 符号与 33 个短语，`validate_structure.py` 每次 gate 复核 |
| 2 | **v3 改派直接崩溃**：`reassign_overdue` 在 schema v3 也执行 `SELECT courier_id, capacity FROM couriers`，而 `capacity` 列 v4 才存在 → `OperationalError: no such column: capacity`；初版测试只用 `_fresh()`(v4)，从未跑 v3 分支 | 按版本分支：v3 只选 `courier_id`；`test_reassign_overdue_works_on_v3_without_capacity_column` 锁 v3 改派 + 事件 + 历史；变异 `reassign_v3_selects_capacity` 复核 |
| 3 | `reassign_history` 不查 schema 版本：v1/v2 直接 `SELECT ... FROM reassign_events` → `OperationalError: no such table`（应为 `FeatureUnavailable`）；也不校验未知订单 | 先 `FeatureUnavailable`（<v3），再校验 `order_id` 与 `UnknownOrder`；测试覆盖 v1/v2/v4 未知订单/空白 ID |
| 4 | `bool` 冒充数值全面通过：`weight_kg=True` 满足 `0 < True <= 30`；`capacity=True` 满足 1..10；`created_at=True`/`now=True`/迁移 `now=True` 入库；`active="yes"` 被 `1 if active else 0` 当 True | `_require_non_empty_str` / `_require_int` / `_require_number` / `_require_flag` / `_require_weight` 全部拒绝 `bool`；参数化测试覆盖 `True/False` |
| 5 | `NaN`/`Inf` 绕过比较：`weight_kg=NaN` 使 `NaN <= 0` 与 `NaN > limit` 同为假 → NaN 入库；`now=NaN` 使 `at > sla` 恒假 → 静默跳过超时改派/迟到判定；`migrate(now=NaN)` 写入 `applied_at` | `math.isfinite` 守卫（重量→`InvalidWeight`，时间→`ValueError`）；测试覆盖 `NaN/Inf/-Inf` |
| 6 | 非字符串/空白 ID 未校验：`order_id=""`/`"   "`/`5`/`None`、`zone`/`courier_id` 同理可入库或抛 `TypeError` | 统一非空字符串校验（`strip()` 判定空白，不裁剪存原值），违反 `ValueError`；测试覆盖空串/全空白/数字/None |
| 7 | `priority` 传列表/字典 → `TypeError: unhashable type` 泄漏；大小写/空串/数字口径不一 | `isinstance(priority, str)` 且属于 `PRIORITIES` 否则 `UnknownPriority`；`"normal"`/`""`/`1`/`None`/`["VIP"]`/`True` 全测 |
| 8 | `create_order(weight_kg="5")` 在 `<= 0` 比较处抛 `TypeError` 泄漏而非 `InvalidWeight`；`weight` 原样存 int/float 混存 | 重量先判类型（非 bool 的 int/float）→ `InvalidWeight`；统一 `float` 存储与返回 |
| 9 | `add_courier(capacity=1.5)` 通过 `1 <= 1.5 <= 10` 并写入 INTEGER 列；`set_capacity(capacity=1.5)` 同理；容量校验只在 v4 生效的误解 | capacity 必须为非 `bool` `int` 且 1..10 → `InvalidCapacity`；v1–v3 也校验但不存列（文档写明）；测试覆盖 `0/11/-1/True/False/1.5/"3"` |
| 10 | `set_courier_active` 接受任意真值（`2`、`"yes"`、`None`）；未做开关校验 | 开关接受 `bool`/`0`/`1`，其他 `ValueError`；unknown `UnknownCourier`；测试覆盖 9 类非法值 |
| 11 | **多步写入无回滚**：`create_order`（orders→dispatch_log）、`assign`（update→log）、`mark_delivered`（update→log）、`reassign_overdue`（循环 update→event→log）任一中途失败（如触发器 ABORT）时前三行留在未提交事务中，调用方一旦 commit 就留下"有单无日志/已改派无事件"的半完成状态 | 每个写路径包 `SAVEPOINT` + `except BaseException: ROLLBACK TO SAVEPOINT + RELEASE + raise`；`reassign_overdue` 整批一个 savepoint；4 条触发器 ABORT 回滚测试验证零残留、既有行完好、移除触发器后可重试 |
| 12 | `migrate` 参数与 current 校验缺失：`target=True` 被当 1 接受；`target="4"` 抛 `TypeError`；`now=NaN` 入库；current 为 7 时 `target=4` 报 `MigrationRegression` 而非 `UnknownVersion`，current 为 0 时会重新执行建表 → `OperationalError` | `target` 必须非 bool int 且在 1..4（否则 `UnknownVersion`）→ `now` 有限数值（`ValueError`）→ current 不在 1..4 → `UnknownVersion` → `target < current` → `MigrationRegression`；测试覆盖 0/5/-1/99/True/False/4.0/"4"/None 与 current 0/7 |
| 13 | **迁移步骤非原子**：v2 中途失败（如库中已有同名 `feature_flags` 表）时 `ALTER TABLE orders ADD COLUMN priority` 已生效（旧代码 `executescript` 还会隐式提交），`schema_migrations` 仍为 1 → 再次迁移报 `duplicate column name`，库卡死 | `_migration_v1` 改用逐条 `execute()`（不用 `executescript`）；每版本整体包 `SAVEPOINT migrate_step`，失败 `ROLLBACK TO` 撤销 DDL 与回填后重抛，之前版本保持已提交；`test_migrate_atomic_step_rollback` 验证列未加、版本停在 1、清障后可重迁 |
| 14 | `detail` 格式与 `round` 语义未文档化且实现脆弱：`f"weight={weight_kg}"` 随 int/float 变化（20 → "weight=20"，20.0 → "weight=20.0"）；`late_by` 精度未定义；`dispatch_log.round` 是否记录当前版本未定义 | 重量统一 float 后 `detail = "weight=" + str(float(weight_kg))`；`late_by` 固定 `".1f"`；`round = 写入当时的 schema 版本`；全部写入 instruction 的表格并由测试锁定（含 v1 建单 round=1、升级后改派 round=3） |
| 15 | 缺少确定性列表接口与 tie-break 约定：只有 `reassign_overdue` 内部带 `ORDER BY`，无 `list_*`；改派顺序、候选顺序、旗标顺序未定义 | 新增 `list_orders`（`ORDER BY created_at ASC, order_id ASC`）、`list_couriers`（`ORDER BY courier_id ASC`）、`list_dispatch_log`（`ORDER BY id ASC`）；明确超时单 `(sla_deadline ASC, order_id ASC)`、候选 `(load, courier_id)` 最小且 `courier_id ASC` 排除当前骑手、`compat_report.flags` `ORDER BY flag ASC`；测试逐条锁定 |
| 16 | 无 `init_db` 幂等入口：空库初始化须手动 `migrate(4)`；重复 `migrate(4)` 行为未测 | 新增 `init_db(conn, now=0.0)` ≡ `migrate(conn, CURRENT_VERSION, now)`；`test_init_db_idempotent_and_full_schema` 连续调用 3 次验证不报错、不新增 `schema_migrations` 行、不改 `applied_at`、保留数据 |
| 17 | 空提交/参考解门禁不足：初版仅 22 条测试、3 个变异体（均只覆盖 3 个点）、`audit_record.json` 为 `pending`、无模型试做/反作弊审计/环境清单/许可/依赖图/遥测/CI/README AC 对照 | 扩充为 **60 条测试**（15 条包级 + 45 条行为/边界/对抗，autouse 禁网夹具）、**75 个语义变异体**全部被杀（`docs/mutation_report.json` 记录每个变异体失败用例）、7 项反作弊审计（`docs/anti-cheat-audit.md`）、洁净室模型试做（621 行 / 60 passed，`docs/model-trial.md`）、`environment/`、`LICENSE`、`docs/{PROVENANCE,model-trial,anti-cheat-audit,dag}.md`、`docs/run-telemetry.jsonl`、`.github/workflows/ci.yml`、README AC 1:1 对照全量补齐 |
| 18 | `migrate` 幂等与 `schema_version` 边界：`schema_migrations` 表存在但为空、或 `version=0` 行的行为未定义；`target == current` 时 `now` 是否校验未定义 | `schema_version` 空表返回 `None`；version 0/7 均 `UnknownVersion`；`target == current` 时仍校验 `now` 但零副作用；测试覆盖 |

## 评测维度加固（新增覆盖）

- **边界值**：v1 重量 `30.0` 允许、`30.01` 拒绝；v2 `20.0` 允许、`20.01` 拒绝；`now == sla_deadline` 不算超时（签收按时、不改派）；`at == sla_deadline + 0.5` → `late_by=0.5`；容量 `1` 与 `10` 允许、`0` 与 `11` 拒绝；`load == capacity` 即 `CourierOverload`；`now == 1600.0` 不改派、`1600.01` 改派。
- **事务 / 幂等**：`init_db` 重复调用保留数据；`migrate` 按版本原子回滚；4 条写路径触发器 ABORT 回滚（create_order / assign / mark_delivered / reassign_overdue 整批）；失败零写入（`orders`、`dispatch_log`、`reassign_events` 计数不变）。
- **多轮演进兼容**：v1 25kg/28kg/30kg 旧单在 v2 回填后仍可读可签收；v1 建单/派单的 `round=1` 保留；v2 建单/派单 `round=2`、v3 改派 `round=3`；v3→v4 升级保留 `reassign_count` 与已改派历史；v4 旧骑手 `capacity` 回填 3。
- **隔离性**：`test_isolated_file_connections` 用同一 SQLite 文件的两个连接验证提交对另一连接可见（orders/couriers/dispatch_log）。
- **确定性**：无时钟/随机导入；所有时间由 `now`/`created_at` 传入；`list_orders`/`list_couriers`/`list_dispatch_log`/`compat_report.flags`/`order_history`/`reassign_history` 全部 `ORDER BY` 固定，测试断言顺序与 tie-break。
