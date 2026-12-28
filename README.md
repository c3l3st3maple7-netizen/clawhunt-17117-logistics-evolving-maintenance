# Harbor 任务环境 · #17117 物流调度服务多轮需求演进：版本化迁移、重量上限调整兼容旧单、分区分级 SLA、超时改派与容量护栏

- 类型：多轮需求演进的持续维护 · 领域：物流调度 · 难度：expert · 超长程（Ultra Long Horizon，估算 18h / 72h 窗口）
- 运行时：Python 3.12.16 + SQLite（标准库 `sqlite3` 单文件），**无网络、无第三方运行期依赖**
- 入口：`sh scripts/run.sh`（版本 → 结构校验 → 空提交必失败 → 参考解注入 → 变异测试 → 参考解 pytest -v → ruff → mypy）

## 目录（1:1 文件清单）

| 路径 | 说明 |
|---|---|
| `task.yaml` | Harbor 任务定义（id=17117、expert、harbor、grading 开关） |
| `instruction.md` | 完整任务说明（背景、逐字常量/异常/数据类/表结构/索引、校验通则、18 个公共函数签名与判定顺序、`detail` 格式、`round` 语义、排序与 tie-break、边界与判分） |
| `milestones.json` | 6 个里程碑拆解、`depends_on` + 显式 `edges`（7 条）、每里程碑检查点/检查命令、遥测字段与 `log_path` |
| `docs/dag.md` | 依赖图（Mermaid）+ 里程碑检查点表 + 遥测说明 |
| `environment/README.md` | 运行时/网络/依赖说明与复现步骤 |
| `environment/requirements-dev.txt` | 仅判分工具：`pytest>=8`、`ruff>=0.5`、`mypy>=1.10`、`PyYAML>=6.0` |
| `environment/check_env.py` | 运行时自检（Python ≥ 3.12、sqlite ≥ 3.35、关键文件与判分工具齐全） |
| `starter/app/{__init__,logistics_evolution}.py` | 空提交骨架（192 字节 `NotImplementedError` 桩） |
| `solution/solve.sh` + `solution/app/{__init__,logistics_evolution}.py` | 参考解注入脚本与完整参考实现（723 行） |
| `tests/test_outputs.py` | 判分测试（60 条：16 条包级检查 + 44 条行为/边界/对抗性用例，含禁网夹具） |
| `scripts/run.sh` | 一键 gates（`100755`），结果写入 `docs/test-results.txt`（已脱敏绝对路径） |
| `scripts/validate_structure.py` | 结构/DAG/遥测/审计/许可/变异/确定性/参数化 SQL/输入守卫/排序静态校验 |
| `scripts/mutation_check.py` | 变异测试：75 个语义变异体全部被杀 → `docs/mutation_report.json` |
| `scripts/run_milestones.py` | 按拓扑序回放里程碑检查并写 `docs/run-telemetry.jsonl` |
| `docs/SOURCES.md` / `docs/PROVENANCE.md` / `LICENSE` | 来源与授权说明、可追溯与对抗性 QA 加固记录、授权全文 |
| `docs/audit_record.json` / `docs/model-trial.md` / `docs/anti-cheat-audit.md` | 模型试做（completed/passed）与反作弊审计（7 项 pass） |
| `docs/test-results.txt` / `docs/mutation_report.json` / `docs/run-telemetry.jsonl` | 实测产物（每次 gate 重新生成） |
| `.github/workflows/ci.yml` | GitHub Actions：Python 3.12 上跑 `check_env.py` + `sh scripts/run.sh` + 遥测回放 |
| `.gitignore` | 排除缓存、venv、试做目录、临时 DB |

## 复现（干净环境）

```sh
python3 -m venv .venv && . .venv/bin/activate
python -m pip install -r environment/requirements-dev.txt
python environment/check_env.py
sh scripts/run.sh
python3 scripts/run_milestones.py
```

退出码 0 且最后一行输出 `ALL GATES PASSED` 表示环境可稳定复现（`docs/test-results.txt` 保存已脱敏原样输出）。

## 实测结果（Python 3.12.16，见 `docs/test-results.txt`）

- 结构校验：`ok: true`（6 milestones / 7 dag_edges / acyclic / telemetry_rows 6 / mutants 75）
- 空提交：退出码非 0 — `46 failed, 14 passed`（starter 桩全部行为用例报错）
- 参考解：`60 passed`
- 变异测试：**75/75 killed，kill_rate 1.0**
- `ruff`：`All checks passed!` · `mypy`：`Success: no issues found in 2 source files`
- 模型试做（洁净室，仅依据 `instruction.md` + `starter/`）：`60 passed`（621 行，tokens 估算 in 4751 / out 5722，见 `docs/audit_record.json`）

## 验收标准（AC）1:1 对照

| # | 验收标准 | 交付物 / 机制 | 测试 / 证据 |
|---|---|---|---|
| 1 | 一个 Harbor 任务环境「物流调度·多轮需求演进的持续维护」：任务说明、环境、参考解、判分测试齐全，环境可稳定复现 | `task.yaml`、`instruction.md`、`environment/`、`solution/`、`tests/`、`scripts/run.sh`（100755） | `test_task_yaml_and_layout`、`test_environment_manifest`、`test_environment_self_check`、`test_instruction_documents_public_api`；`sh scripts/run.sh` 退出 0 |
| 2 | 参考解通过判分，空提交不通过 | `solution/solve.sh` 注入参考实现；starter 为 `NotImplementedError` 桩 | `scripts/run.sh` 第 2/7 步（空提交 46 failed, 14 passed，exit 1）与第 5/7 步（参考解 60 passed） |
| 3 | 测试经变异测试验证并附结果 | `scripts/mutation_check.py` 75 个语义变异体 → `docs/mutation_report.json`（含每个变异体失败用例） | `test_mutation_report`（mutants 75, killed 75, kill_rate 1.0） |
| 4 | 附里程碑拆解、依赖图、各里程碑检查点 | `milestones.json`（6 里程碑 + 7 条显式 `edges`）、`docs/dag.md`（Mermaid）、`docs/run-telemetry.jsonl`（6 行 8 字段） | `test_milestones_dag`、`test_telemetry_records`、`scripts/run_milestones.py` 6/6 exit 0 |
| 5 | 交付前完成一次模型试做与反作弊审计并附记录 | `docs/audit_record.json`、`docs/model-trial.md`、`docs/anti-cheat-audit.md` | `test_audit_record_schema`（completed/passed、tokens、7 项检查全 pass） |
| 6 | 附来源与授权说明 | `docs/SOURCES.md`、`docs/PROVENANCE.md`、`LICENSE` | `test_sources_license`（原创/AI 训练/授权/许可/不含任何真实生产数据；LICENSE 含 AI training/evaluation/modify/redistribute） |

## 任务实现摘要（参考解 · `app/logistics_evolution.py`）

- **迁移**：`migrate(conn, target=4, now=0.0)` 按 v1→v4 顺序执行，每版本一个 `SAVEPOINT migrate_step`（迁移 + `schema_migrations` 插入一起提交，失败 `ROLLBACK TO` 撤销）；`target` 非 1..4 的 int（含 bool）→ `UnknownVersion`；current 不在 1..4 → `UnknownVersion`；`target < current` → `MigrationRegression`；`target == current` 零副作用；`init_db` ≡ `migrate(4)` 幂等。
- **表结构**：v1 `schema_migrations`、`couriers(courier_id, zone, active)`、`orders(order_id, zone, weight_kg, status, courier_id, created_at, updated_at)`、`dispatch_log(id, order_id, round, action, at, detail)` + `idx_dispatch_log_order`；v2 `orders` 加 `priority`/`sla_deadline`（旧单回填 `NORMAL` / `created_at+7200.0`）+ `feature_flags` + `zone_strict`；v3 加 `reassign_count` + `reassign_events` + `idx_reassign_events_order`、`idx_orders_status_sla` + `sla_auto_reassign`；v4 `couriers` 加 `capacity`（默认 3）+ `capacity_guard`。
- **校验**：`_require_non_empty_str` / `_require_int`（拒 `bool`）/ `_require_number`（`math.isfinite`）/ `_require_flag`（`bool`/`0`/`1`）/ `_require_weight`（有限、`0 < w <= limit`，否则 `InvalidWeight`）。
- **create_order**：`order_id`/`zone` 非空 → 重量（v1 30.0，v2+ 20.0，等号允许）→ `priority`（`NORMAL/HIGH/VIP`）→ `created_at` 有限 → `DuplicateOrder` → `SAVEPOINT` 写 `orders` + `dispatch_log(CREATE, round=ver, detail="weight="+str(float(w)))`。
- **assign**：`UnknownOrder → UnknownCourier → CourierUnavailable → OrderStateError → ZoneMismatch(v2+) → CourierOverload(v4+, load≥capacity, 计 ASSIGNED/IN_TRANSIT)` → 写 `ASSIGNED` + `dispatch_log(ASSIGN, detail="courier=<id>")`。
- **mark_delivered**：仅 `ASSIGNED`/`IN_TRANSIT`；`sla_deadline is not None and now > sla_deadline` 为迟到（等号按时，v1 永远按时）；`DELIVERED_LATE` 的 `detail="late_by="+format(now-sla, ".1f")`，按时 `detail=""`。
- **reassign_overdue**：v<3 → `FeatureUnavailable`；超时单 `sla_deadline < now` 且 `(sla_deadline ASC, order_id ASC)`；候选为同区 `active=1` 且 `courier_id != 当前` 的骑手（`courier_id ASC`），v4 跳过 `load >= capacity`，选 `(load, courier_id)` 最小；无候选记 `REASSIGN_NONE(detail="current=<id>")`；成功则 `reassign_count+1`、写 `reassign_events` 与 `REASSIGN(detail="<from>-><to>")`；整批一个 `SAVEPOINT reassign_batch`，中途异常整批回滚。
- **历史 / 列表 / 报告**：`order_history`、`reassign_history`（`ORDER BY id ASC`）、`list_orders`（`ORDER BY created_at ASC, order_id ASC`）、`list_couriers`（`ORDER BY courier_id ASC`）、`list_dispatch_log`（`ORDER BY id ASC`）、`compat_report`（`flags` 取自 `feature_flags` `ORDER BY flag ASC`；空库 `{schema_version: None, flags: {}, orders: 0}`）。

## 已知范围与限制

- 本任务为离线环境（SQLite 单文件、无网络），不考核多进程写竞争或分布式锁；并发安全依赖 SQLite 事务语义。
- 仅提供 Python 3.12 目标环境（CI 与本地均为 3.12.x）。
- `now` / `created_at` 由调用方传入，不校验单调递增；调用方须保证时间来源可信。
- `IN_TRANSIT` 状态没有公开迁移函数，只能由直接 SQL 写入；接口把它与 `ASSIGNED` 同等对待（计入负载、允许签收、参与改派）。
- 模型试做由任务作者同系列模型在隔离目录完成，非第三方盲测；token 数为字符数估算。
