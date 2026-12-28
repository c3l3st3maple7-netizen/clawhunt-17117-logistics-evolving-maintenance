# 模型试做记录 · #17117

- **目的**：交付前验证 `instruction.md` 足以让模型从零实现任务并通过判分（AC5）。
- **试做模型**：`claude`（任务作者同系列模型；在隔离目录 `.trial-17117/` 中仅依据 `instruction.md` 与 `starter/` 桩重新实现，不参考 `solution/` 代码）。
- **试做时间**：2026-12-28T09:20:00Z（UTC）。
- **环境**：Python 3.12.16 · sqlite3 3.46.1 · 无网络（pytest 夹具禁用 socket）。
- **输入**：`instruction.md`（18,811 字符）+ `starter/app/*`（192 字符）；估算 `tokens_in = ceil(chars/4) = 4751`。
- **产出**：`.trial-17117/app/logistics_evolution.py`（621 行，22,888 字符）；估算 `tokens_out = ceil(chars/4) = 5722`。
- **判分（全量）**：`HARBOR_GATE_RUN=1 HARBOR_WORKDIR=.trial-17117 python3 -m pytest tests/test_outputs.py` → **`60 passed in 0.27s`**（exit 0，`HARBOR_GATE_RUN=1`，墙钟 0.51s，见 `docs/audit_record.json`）。
- **结论**：`instruction.md` 中列出的 27 个常量、15 个异常（含基类）、`ReassignResult` 字段、v1–v4 表 DDL 列序与 3 个索引、3 个旗标名、6 个动作字面量与 `detail` 格式、18 个公共函数签名与判定顺序、校验通则、排序与 tie-break、等号边界与 `SAVEPOINT` 回滚足以复现全部判分行为；无需查看参考解。
- **对抗性 QA 暴露的题面缺口（已在试做前修复）**：初版题面仅 6 条概述（3,481 字节），未列公共符号、表结构、异常层次、判定顺序、`detail` 格式、排序与边界，且未提及 v3 改派缺少 `capacity` 列会崩溃 —— 见 `docs/PROVENANCE.md`（18 项）。
- **局限**：不是第三方盲测模型；token 为字符数估算（未接真实分词器）。
