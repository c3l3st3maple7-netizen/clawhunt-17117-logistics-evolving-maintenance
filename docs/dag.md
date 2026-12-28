# 里程碑拆解与依赖图 · #17117 物流调度服务多轮需求演进

## 依赖图（Mermaid）

```mermaid
graph TD
  M1["M1 环境与迁移骨架<br/>check_env.py + validate_structure.py"]
  M2["M2 v1→v4 迁移与旧单兼容回填<br/>pytest -k 'migrate or backfill or init_db or v1_schema or schema_version'"]
  M3["M3 分区域校验、重量上限与优先级 SLA<br/>pytest -k 'zone or weight or priority or sla or courier or create_order_validation or mark_delivered'"]
  M4["M4 超时改派、事件记录与写入回滚<br/>pytest -k 'reassign or overdue or history or rollback'"]
  M5["M5 容量护栏、兼容报告与确定性列表<br/>pytest -k 'capacity or overload or compat or list_'"]
  M6["M6 判分测试、变异、审计与文档<br/>sh scripts/run.sh"]
  M1 --> M2
  M2 --> M3
  M2 --> M4
  M3 --> M5
  M4 --> M5
  M3 --> M6
  M5 --> M6
```

## 里程碑与检查点

| 里程碑 | 依赖 | 检查点 | 检查命令 | 估算（分钟） |
|---|---|---|---|---|
| M1 环境与迁移骨架 | — | Python ≥ 3.12、SQLite ≥ 3.35、关键文件齐全；`validate_structure.py` 通过；v1 建 4 表 + 1 索引且列序一致；常量/异常层次 | `python3 environment/check_env.py && python3 scripts/validate_structure.py` | 90 |
| M2 v1→v4 迁移与旧单兼容回填 | M1 | `init_db`/`migrate` 幂等、逐版本列序与旗标、`applied_at`；`MigrationRegression`（3→2）、`UnknownVersion`（0/5/True/4.0/当前 7）；按版本 `SAVEPOINT` 回滚；v1 重单回填 `priority=NORMAL`、`sla_deadline=created_at+7200`；v1 上限 30.0、v2 上限 20.0（20.0 允许、20.01 拒绝）；v4 旧骑手 `capacity=3` | `python3 -m pytest tests/test_outputs.py -k 'migrate or backfill or init_db or v1_schema or schema_version' -q` | 90 |
| M3 分区域校验、重量上限与优先级 SLA | M2 | v1 不校验区域、v2 抛 `ZoneMismatch`；`assign` 判定顺序（UnknownOrder→UnknownCourier→CourierUnavailable→OrderStateError→ZoneMismatch→CourierOverload）；`bool`/`NaN`/`Inf`/空白 ID 拒绝；VIP/HIGH/NORMAL 的 600/1800/7200；签收等号不算超时、`late_by` 一位小数；写日志失败回滚 | `python3 -m pytest tests/test_outputs.py -k 'zone or weight or priority or sla or courier or create_order_validation or mark_delivered' -q` | 90 |
| M4 超时改派、事件记录与写入回滚 | M2 | schema<3 抛 `FeatureUnavailable`；v3 无 capacity 列也能改派；`now==sla_deadline` 不改派；`(load, courier_id)` 最小且排除当前骑手；无骑手记 `REASSIGN_NONE`；整批 `SAVEPOINT` 回滚；`order_history`/`reassign_history` 按 `id ASC`；多次改派顺序 | `python3 -m pytest tests/test_outputs.py -k 'reassign or overdue or history or rollback' -q` | 120 |
| M5 容量护栏、兼容报告与确定性列表 | M3, M4 | v4 `capacity=1` 第二次派单 `CourierOverload`、`IN_TRANSIT` 计入负载、签收释放容量、扩容后可派；容量满候选跳过；`compat_report` flags 键序（capacity_guard, sla_auto_reassign, zone_strict）；`list_orders`（created_at ASC, order_id ASC）/`list_couriers`（courier_id ASC）/`list_dispatch_log`（id ASC）与过滤校验 | `python3 -m pytest tests/test_outputs.py -k 'capacity or overload or compat or list_' -q` | 120 |
| M6 判分测试、变异、审计与文档 | M3, M5 | 空提交失败、参考解全量通过、变异 ≥15 个全部被杀（kill_rate 1.0）、ruff/mypy 0、模型试做与反作弊审计 completed/passed、遥测 6/6 | `sh scripts/run.sh` | 150 |

依赖边（7 条）：M1→M2, M2→M3, M2→M4, M3→M5, M4→M5, M3→M6, M5→M6（与 `milestones.json` 的 `edges` 一致）。

## 遥测记录

`scripts/run_milestones.py` 按拓扑序回放每个里程碑的检查命令，并写出 `docs/run-telemetry.jsonl`；
每行包含 `milestone_id, timestamp, started_at, finished_at, wait_ms, tokens_in, tokens_out, agent_turns`
（另附 `check`, `exit_code`, `duration_ms`, `mode`）。回放为确定性 shell / pytest 工作，不调用 LLM，
因此 token 与 turn 计数为 0；`wait_ms` 记录检查前的外部等待（回放无等待，为 0）；
`started_at` / `finished_at` / `timestamp` 为真实 UTC 时间戳，`duration_ms` 为实测耗时。
