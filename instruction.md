# 任务：物流调度服务多轮需求演进：版本化迁移、重量上限调整兼容旧单、分区分级 SLA、超时改派与容量护栏

## 背景

物流调度服务上线后需求连续来了四轮：第一轮（v1）只要能建单派单；第二轮（v2）加了区域硬约束
（同区才可派单）、优先级与 SLA，新单重量上限从 30kg 降到 20kg 但已存在的重单不能坏；第三轮（v3）
要求对超过 SLA 的运单自动改派并留下记录；第四轮（v4）再给骑手加在途容量上限。每一轮都不能推倒
重来，旧数据、旧接口和重复执行的迁移脚本都要兼容。团队需要把这套真实演进过程做成**可复现、可判分**
的工程环境。

交付物是一个 **Harbor 任务环境**（`task.yaml`、`instruction.md`、`milestones.json`、`environment/`、
`starter/`、`solution/`、`tests/`、`scripts/`、`docs/`、`.github/workflows/ci.yml`），其中判分对象是
提交目录 `$HARBOR_WORKDIR` 下的 `app/logistics_evolution.py`。

## 环境约定

- Python 3.12；运行期仅使用标准库（`math`、`sqlite3`、`dataclasses`、`typing`），无网络访问，无第三方
  SDK。判分/开发工具 `pytest`、`ruff`、`mypy`、`PyYAML` 只在开发与判分阶段使用。
- 数据库为 SQLite（`sqlite3` 模块，传 `sqlite3.Connection`），全部 SQL 必须使用 `?` 占位符**参数化**；
  禁止把运行期值拼进 SQL 字符串（列名等固定字面量可以用 `+` 拼接）。
- 重量用千克（`float`）；时间戳用 Unix 秒（`float`），时区无关；所有时间由调用方以 `now` /
  `created_at` 参数传入，实现不得读取系统时钟或随机源（禁止 `import time/datetime/random/secrets/uuid`）。
- 运行期配置只读环境变量；代码内不得出现任何真实凭证、真实个人数据或生产数据。
- 所有公开常量、异常、数据类与函数位于模块 `app.logistics_evolution`（测试以
  `importlib.import_module("app.logistics_evolution")` 导入）。`starter/` 中的同名模块为
  `NotImplementedError` 桩，空提交必须判分失败。

## 公开常量（逐字一致）

| 常量 | 值 | 含义 |
|---|---|---|
| `CURRENT_VERSION` | `4` | 最新 schema 版本 |
| `MAX_WEIGHT_V1` | `30.0` | v1 新单重量上限（含等号） |
| `MAX_WEIGHT_V2` | `20.0` | v2 起新单重量上限（含等号） |
| `DEFAULT_CAPACITY` | `3` | v4 骑手默认在途容量 |
| `MIN_CAPACITY` | `1` | 容量下限（含） |
| `MAX_CAPACITY` | `10` | 容量上限（含） |
| `PRIORITIES` | `{"NORMAL": 0, "HIGH": 1, "VIP": 2}` | 合法优先级及排序权重 |
| `SLA_SECONDS` | `{"NORMAL": 7200.0, "HIGH": 1800.0, "VIP": 600.0}` | 各优先级的 SLA 秒数 |
| `BACKFILL_SLA` | `7200.0` | v2 迁移回填旧单用的 SLA（等于 NORMAL） |
| `STATUS_CREATED` | `"CREATED"` | 订单状态：已建未派 |
| `STATUS_ASSIGNED` | `"ASSIGNED"` | 订单状态：已派（在途） |
| `STATUS_IN_TRANSIT` | `"IN_TRANSIT"` | 订单状态：在途（仅可由直接 SQL 写入；接口把它视同 ASSIGNED） |
| `STATUS_DELIVERED` | `"DELIVERED"` | 订单状态：已签收 |
| `ORDER_STATUSES` | `("CREATED", "ASSIGNED", "IN_TRANSIT", "DELIVERED")` | 全部合法状态字面量 |
| `ACTIVE_STATUSES` | `("ASSIGNED", "IN_TRANSIT")` | 计入骑手在途负载 / 允许签收的状态 |
| `FLAG_ZONE_STRICT` | `"zone_strict"` | v2 写入 `feature_flags` 的旗标名 |
| `FLAG_SLA_AUTO_REASSIGN` | `"sla_auto_reassign"` | v3 写入 `feature_flags` 的旗标名 |
| `FLAG_CAPACITY_GUARD` | `"capacity_guard"` | v4 写入 `feature_flags` 的旗标名 |
| `ACTION_CREATE` | `"CREATE"` | `dispatch_log.action`：建单 |
| `ACTION_ASSIGN` | `"ASSIGN"` | `dispatch_log.action`：派单 |
| `ACTION_REASSIGN` | `"REASSIGN"` | `dispatch_log.action`：超时改派成功 |
| `ACTION_REASSIGN_NONE` | `"REASSIGN_NONE"` | `dispatch_log.action`：超时但无可用骑手 |
| `ACTION_DELIVERED` | `"DELIVERED"` | `dispatch_log.action`：按时签收 |
| `ACTION_DELIVERED_LATE` | `"DELIVERED_LATE"` | `dispatch_log.action`：超时签收 |
| `INDEX_DISPATCH_LOG_ORDER` | `"idx_dispatch_log_order"` | v1 建的索引名 |
| `INDEX_REASSIGN_EVENTS_ORDER` | `"idx_reassign_events_order"` | v3 建的索引名 |
| `INDEX_ORDERS_STATUS_SLA` | `"idx_orders_status_sla"` | v3 建的索引名 |

## 异常与数据类（逐字一致）

- `EvolutionError(Exception)`：全部业务异常的基类。
- 直接继承 `EvolutionError` 的异常（共 15 个）：`UnknownVersion`、`MigrationRegression`、
  `SchemaNotReady`、`InvalidWeight`、`UnknownPriority`、`DuplicateOrder`、`DuplicateCourier`、
  `UnknownOrder`、`UnknownCourier`、`InvalidCapacity`、`ZoneMismatch`、`CourierUnavailable`、
  `CourierOverload`、`OrderStateError`、`FeatureUnavailable`。
- 异常以被拒对象/数值作为参数构造（如 `UnknownOrder(order_id)`、`ZoneMismatch(order_zone, courier_zone)`、
  `MigrationRegression(target, current)`），不要求额外属性。
- 参数类型/格式错误（非字符串 ID、空串或全空白 ID、`bool` 冒充数值、`NaN`/`Inf`、非法开关值等）使用
  Python 内置 `ValueError`；业务规则违反才使用上述 `EvolutionError` 子类。
- `ReassignResult`：`@dataclass(frozen=True)`，字段按序为 `order_id: str`、`from_courier: str`、
  `to_courier: str`；支持按值相等比较（`==`）与哈希。

## 校验通则

- **非空字符串**：必须是 `str` 且 `value.strip() != ""`（全空白等同空串拒绝）。前后空白不裁剪、按原样
  存储与比较。违反抛 `ValueError`。
- **整数**：`isinstance(value, bool)` 一律不算整数（`True`/`False` 必须被拒绝）；必须是 `int`
  （`float`、`str`、`None` 拒绝）。违反抛 `ValueError`。
- **有限数值**（`now`、`created_at`、`applied_at`）：必须是 `int` 或 `float`、不是 `bool`、且
  `math.isfinite(v)` 为真（拒绝 `NaN`、`Inf`、`-Inf`），内部按 `float` 使用。违反抛 `ValueError`。
- **开关（`active`）**：接受 `bool`（`True→1`、`False→0`）或整数 `0`/`1`，存储为 0/1；其他值
  （`2`、`-1`、`"1"`、`1.0`、`None`）抛 `ValueError`。
- **重量 `weight_kg`**：必须是 `int` 或 `float`、不是 `bool`、有限、`> 0` 且 `<= limit`（v1 为 30.0，
  v2 起为 20.0）。**任何**违反（含 `NaN`、`Inf`、`True`、`"1"`、`None`、`0`、负数、超限）都抛
  `InvalidWeight`。
- **调用顺序通则**：除 `schema_version`、`migrate`、`init_db`、`compat_report` 外，每个公开函数
  首先检查 schema 是否就绪（`schema_version(conn) is None` → `SchemaNotReady`；当前版本不在 1..4 →
  `UnknownVersion`），然后做参数校验（`ValueError` / `InvalidWeight` 等），最后查库与业务判定。
  所有校验失败都必须**零写入**（不改任何表、不写 `dispatch_log`、不消耗自增序列）。

## 数据库表结构（按版本逐字一致，列序即 `PRAGMA table_info` 的顺序）

### v1（`_migration_v1`）

```sql
CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at REAL NOT NULL);
CREATE TABLE couriers(
    courier_id TEXT PRIMARY KEY,
    zone TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE orders(
    order_id TEXT PRIMARY KEY,
    zone TEXT NOT NULL,
    weight_kg REAL NOT NULL,
    status TEXT NOT NULL,
    courier_id TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE dispatch_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    round INTEGER NOT NULL,
    action TEXT NOT NULL,
    at REAL NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_dispatch_log_order ON dispatch_log(order_id, id);
```

### v2（`_migration_v2`）

- `ALTER TABLE orders ADD COLUMN priority TEXT NOT NULL DEFAULT 'NORMAL'`
- `ALTER TABLE orders ADD COLUMN sla_deadline REAL`
- 回填：`UPDATE orders SET priority = 'NORMAL', sla_deadline = created_at + 7200.0 WHERE sla_deadline IS NULL`
  ——迁移前已存在的每个订单（含 v1 建的超 20kg 重单）得到 `priority='NORMAL'`、
  `sla_deadline = created_at + BACKFILL_SLA(7200.0)`；`weight_kg`、`status`、`courier_id` 原样保留。
- `CREATE TABLE feature_flags(flag TEXT PRIMARY KEY, enabled INTEGER NOT NULL)`
- `INSERT INTO feature_flags(flag, enabled) VALUES ('zone_strict', 1)`

v2 之后 `orders` 列序为：`order_id, zone, weight_kg, status, courier_id, created_at, updated_at,
priority, sla_deadline`。

### v3（`_migration_v3`）

- `ALTER TABLE orders ADD COLUMN reassign_count INTEGER NOT NULL DEFAULT 0`
- `CREATE TABLE reassign_events(id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
  from_courier TEXT NOT NULL, to_courier TEXT NOT NULL, at REAL NOT NULL)`
- `CREATE INDEX idx_reassign_events_order ON reassign_events(order_id, id)`
- `CREATE INDEX idx_orders_status_sla ON orders(status, sla_deadline)`
- `INSERT INTO feature_flags(flag, enabled) VALUES ('sla_auto_reassign', 1)`

### v4（`_migration_v4`）

- `ALTER TABLE couriers ADD COLUMN capacity INTEGER NOT NULL DEFAULT 3`
- `INSERT INTO feature_flags(flag, enabled) VALUES ('capacity_guard', 1)`

v4 之后 `couriers` 列序为：`courier_id, zone, active, capacity`；`orders` 列序为：`order_id, zone,
weight_kg, status, courier_id, created_at, updated_at, priority, sla_deadline, reassign_count`。

## 公共函数（签名、默认值、判定顺序与边界）

### `schema_version(conn) -> int | None`

- `schema_migrations` 表不存在或表为空 → 返回 `None`；否则返回 `MAX(version)`（`int`）。
- 不抛 `SchemaNotReady`，也不修改数据库。

### `migrate(conn, target: int = CURRENT_VERSION, now: float = 0.0) -> int`

判定顺序：
1. `target` 不是非 `bool` 的 `int`，或不在 `1..4` → `UnknownVersion(target)`（含 `True`、`4.0`、`0`、`5`）。
2. `now` 不是有限数值 → `ValueError`。
3. 已存在的 current（`schema_version(conn)`）不在 `1..4` → `UnknownVersion(current)`。
4. `target < current` → `MigrationRegression(target, current)`（不修改数据库）。
5. `target == current` → 无副作用（不新增 `schema_migrations` 行、不改 `applied_at`），直接返回 `current`。
6. 否则按 `current+1 .. target` 顺序逐个执行对应迁移函数，每个版本**单独**在一个
   `SAVEPOINT migrate_step` 内完成"迁移 + `INSERT INTO schema_migrations(version, applied_at)
   VALUES (?, ?)`（`applied_at = float(now)`）"，成功后 `RELEASE SAVEPOINT migrate_step` 并
   `commit()`；该版本任一步骤出错时 `ROLLBACK TO SAVEPOINT migrate_step` + `RELEASE` 后重抛，
   之前已完成的版本保持已提交（**按版本原子**）。
7. 返回迁移后的 `schema_version(conn)`（`int`）。

### `init_db(conn, now: float = 0.0) -> int`

等价于 `migrate(conn, CURRENT_VERSION, now)`：幂等地把空库或旧库带到 v4（已为 v4 时无副作用），
返回 `4`。

### `get_order(conn, order_id: str) -> dict`

- 顺序：schema 就绪 → `order_id` 非空字符串（`ValueError`）→ 查库（不存在 `UnknownOrder(order_id)`）。
- 返回**恰好 10 个键**的 dict：
  `{"order_id": str, "zone": str, "weight_kg": float, "status": str, "courier_id": str | None,
  "created_at": float, "updated_at": float, "priority": str | None, "sla_deadline": float | None,
  "reassign_count": int}`。
- v1：`priority` 与 `sla_deadline` 为 `None`，`reassign_count` 为 `0`；v2：`reassign_count` 为 `0`；
  v3+v4：全部为库中值。

### `get_courier(conn, courier_id: str) -> dict`

- 顺序：schema 就绪 → `courier_id` 非空字符串（`ValueError`）→ 查库（不存在 `UnknownCourier(courier_id)`）。
- 返回**恰好 4 个键**：`{"courier_id": str, "zone": str, "active": int (0/1), "capacity": int | None}`；
  v1–v3 `capacity` 为 `None`，v4 为库中容量。

### `list_couriers(conn, zone: str | None = None, active: int | bool | None = None) -> list[dict]`

- schema 就绪 → 可选过滤：`zone` 非 `None` 时必须非空字符串（`ValueError`）；`active` 非 `None` 时按
  开关规则校验（`ValueError`，`True/False` 视作 `1/0`）→ 精确匹配过滤。
- **`ORDER BY courier_id ASC`**；每项结构同 `get_courier`。无匹配返回 `[]`。

### `list_orders(conn, zone: str | None = None, status: str | None = None) -> list[dict]`

- schema 就绪 → 可选过滤：`zone` 非 `None` 时必须非空字符串；`status` 非 `None` 时必须
  `isinstance(status, str)` 且属于 `ORDER_STATUSES`（否则 `ValueError`）→ 精确匹配过滤。
- **`ORDER BY created_at ASC, order_id ASC`**（`created_at` 相同时按 `order_id` 字典序升序 tie-break）；
  每项结构同 `get_order`。

### `list_dispatch_log(conn, order_id: str | None = None) -> list[dict]`

- schema 就绪 → `order_id` 非 `None` 时必须非空字符串（`ValueError`，不要求订单存在）→ 可选精确过滤。
- **`ORDER BY id ASC`**；每项**恰好 6 个键**：`{"id": int, "order_id": str, "round": int,
  "action": str, "at": float, "detail": str}`。

### `add_courier(conn, courier_id: str, zone: str, capacity: int | None = None) -> dict`

判定顺序：
1. schema 就绪。
2. `courier_id`、`zone` 非空字符串 → `ValueError`。
3. `capacity` 非 `None` 时必须是 `int`、不是 `bool`、且 `1 <= capacity <= 10` → 否则 `InvalidCapacity(capacity)`。
   **无论哪个版本都做此校验**；v1–v3 不存容量列，`capacity` 参数被忽略（传合法值不报错）。
4. `courier_id` 已存在 → `DuplicateCourier(courier_id)`。
5. v4：`capacity` 为 `None` 时写 `DEFAULT_CAPACITY(3)`，否则写传入值；v1–v3：只写
   `courier_id, zone, active=1`。插入（`SAVEPOINT add_courier_step`）并 `commit()`。
6. 返回 `get_courier(conn, courier_id)`。

### `set_courier_active(conn, courier_id: str, active: bool) -> None`

- 顺序：schema 就绪 → `courier_id` 非空字符串（`ValueError`）→ `active` 按开关规则校验
  （`ValueError`；接受 `True/False/1/0`）→ 骑手不存在 `UnknownCourier(courier_id)` → 更新并 `commit()`。
- 返回 `None`。

### `set_capacity(conn, courier_id: str, capacity: int) -> None`

- 顺序：schema 就绪 → 版本 `< 4` 抛 `FeatureUnavailable` → `courier_id` 非空字符串（`ValueError`）→
  `capacity` 必须是 `int`、不是 `bool`、`1 <= capacity <= 10`（否则 `InvalidCapacity`）→
  骑手不存在 `UnknownCourier(courier_id)` → 更新并 `commit()`。
- 返回 `None`。

### `create_order(conn, order_id: str, zone: str, weight_kg: float, created_at: float, priority: str = "NORMAL") -> dict`

判定顺序（先到先抛，全部零写入）：
1. schema 就绪。
2. `order_id`、`zone` 非空字符串 → `ValueError`。
3. `weight_kg` 按重量通则校验（上限：v1 `MAX_WEIGHT_V1(30.0)`，v2+ `MAX_WEIGHT_V2(20.0)`）；
   `20.0` 含等号允许、`20.01` 拒绝、`0`/负数/`NaN`/`Inf`/`True`/非数值 → `InvalidWeight`。
4. `priority` 必须是 `str` 且属于 `PRIORITIES`（`"NORMAL"`/`"HIGH"`/`"VIP"`，区分大小写）→ 否则
   `UnknownPriority(priority)`。**v1 也校验** `priority`（只是不存储）。
5. `created_at` 有限数值 → `ValueError`。
6. `order_id` 已存在 → `DuplicateOrder(order_id)`。
7. 写入（`SAVEPOINT create_order_step`）：
   - v1：`orders(order_id, zone, weight_kg, status='CREATED', courier_id=NULL, created_at,
     updated_at=created_at)`；
   - v2+：同上再加 `priority` 与 `sla_deadline = created_at + SLA_SECONDS[priority]`
     （NORMAL 7200 / HIGH 1800 / VIP 600）；
   - `dispatch_log` 一行：`round = 当前 schema 版本`，`action = "CREATE"`，`at = created_at`，
     `detail = "weight=" + str(float(weight_kg))`（如 `"weight=20.0"`、`"weight=0.5"`）。
   `RELEASE` 后 `commit()`。
8. 返回 `get_order(conn, order_id)`；`weight_kg` 以 `float` 存储与返回。

### `assign(conn, order_id: str, courier_id: str, now: float) -> dict`

判定顺序（先到先抛，失败零写入）：
1. schema 就绪。
2. `order_id`、`courier_id` 非空字符串 → `ValueError`。
3. `now` 有限数值 → `ValueError`。
4. 订单不存在 → `UnknownOrder(order_id)`。
5. 骑手不存在 → `UnknownCourier(courier_id)`。
6. 骑手 `active == 0` → `CourierUnavailable(courier_id)`。
7. 订单 `status != "CREATED"` → `OrderStateError(status)`。
8. **v2+**：`order.zone != courier.zone` → `ZoneMismatch(order_zone, courier_zone)`；**v1 不校验区域**。
9. **v4+**：骑手在途负载 `load`（`COUNT(*) FROM orders WHERE courier_id = ? AND status IN
   ('ASSIGNED','IN_TRANSIT')`，含当前刚派给他的单）`>= capacity` → `CourierOverload(courier_id)`；
   **v1–v3 不启用容量护栏**。
10. 写入（`SAVEPOINT assign_step`）：`UPDATE orders SET status='ASSIGNED', courier_id=?, updated_at=?
    WHERE order_id=?`，并写 `dispatch_log`：`round = 当前版本`、`action="ASSIGN"`、`at = now`、
    `detail = "courier=" + courier_id`；`RELEASE` 后 `commit()`。
11. 返回 `get_order(conn, order_id)`。

### `mark_delivered(conn, order_id: str, now: float) -> bool`

判定顺序：
1. schema 就绪。
2. `order_id` 非空字符串 → `ValueError`；`now` 有限数值 → `ValueError`。
3. 订单不存在 → `UnknownOrder(order_id)`。
4. `status` 不在 `ACTIVE_STATUSES`（`"ASSIGNED"` / `"IN_TRANSIT"`）→ `OrderStateError(status)`
   （`"CREATED"` 与已 `"DELIVERED"` 都拒绝）。
5. 超时判定：`sla_deadline is not None and now > sla_deadline` → **`late = True`**（等号 `now ==
   sla_deadline` 视为按时；v1 的 `sla_deadline` 为 `None`，永远按时）。
6. 写入（`SAVEPOINT deliver_step`）：`status='DELIVERED'`、`updated_at = now`；并按结果写
   `dispatch_log`：`late=True` → `action="DELIVERED_LATE"`、`detail = "late_by=" + format(now -
   sla_deadline, ".1f")`（一位小数）；`late=False` → `action="DELIVERED"`、`detail = ""`。
   `round = 当前版本`、`at = now`。`RELEASE` 后 `commit()`。
7. 返回 `late`（`bool`）。签收后 `courier_id` 保留不变。

### `reassign_overdue(conn, now: float) -> list[ReassignResult]`

判定与执行顺序：
1. schema 就绪。
2. 版本 `< 3` → `FeatureUnavailable`（v1、v2 不可用；注意 v3 没有 `capacity` 列，v3 分支必须能运行）。
3. `now` 有限数值 → `ValueError`。
4. 取超时单：`SELECT order_id, zone, courier_id FROM orders WHERE status IN ('ASSIGNED','IN_TRANSIT')
   AND sla_deadline IS NOT NULL AND sla_deadline < ? ORDER BY sla_deadline ASC, order_id ASC`
   ——**严格小于**（`now == sla_deadline` 不算超时）；处理顺序即 `(sla_deadline ASC, order_id ASC)`。
5. 整个批次包在一个 `SAVEPOINT reassign_batch` 内（原子：任何一步异常则 `ROLLBACK TO SAVEPOINT
   reassign_batch` + `RELEASE` 后重抛，本批次全部改派与日志都撤销），成功后 `RELEASE` 并 `commit()`。
6. 对每个超时单依次：
   - 候选骑手：同 `zone`、`active = 1`、`courier_id != 当前骑手`（**当前骑手即使有容量也排除**），
     `ORDER BY courier_id ASC`。
   - 对每个候选实时计算 `load`（同 `assign` 的 `ASSIGNED`/`IN_TRANSIT` 计数，前面的改派已生效）；
     **v4**：`load >= capacity` 的候选跳过；**v3**：不看容量。
   - 选 `(load, courier_id)` 字典序最小者（先比在途单数，少者优先；相同则 `courier_id` 字典序小者优先）。
   - 无候选：写 `dispatch_log`：`action="REASSIGN_NONE"`、`detail = "current=" + 当前骑手`、`at = now`、
     `round = 当前版本`；订单不变（不改 `courier_id`、不加 `reassign_count`、不写 `reassign_events`、
     不进入返回值）。
   - 有候选 `to_courier`：`UPDATE orders SET courier_id=?, updated_at=?, reassign_count = reassign_count + 1`；
     插入 `reassign_events(order_id, from_courier=当前骑手, to_courier, at=now)`；写 `dispatch_log`：
     `action="REASSIGN"`、`detail = 当前骑手 + "->" + to_courier`、`at = now`、`round = 当前版本`；
     追加 `ReassignResult(order_id, from_courier=当前骑手, to_courier=to_courier)`。订单状态保持
     `ASSIGNED`/`IN_TRANSIT` 不变。
7. 返回 `list[ReassignResult]`，按处理顺序（`sla_deadline ASC, order_id ASC`）排列，只含改派成功的单。

### `order_history(conn, order_id: str) -> list[tuple[int, str]]`

- schema 就绪 → `order_id` 非空字符串（`ValueError`）→ 订单不存在 `UnknownOrder(order_id)`。
- 返回 `[(round, action), ...]`（`int`, `str` 的元组），**`ORDER BY id ASC`**（写入顺序）。
- 动作字面量只有：`CREATE`、`ASSIGN`、`REASSIGN`、`REASSIGN_NONE`、`DELIVERED`、`DELIVERED_LATE`；
  无记录返回 `[]`。

### `reassign_history(conn, order_id: str) -> list[tuple[str, str, float]]`

- schema 就绪 → 版本 `< 3` 抛 `FeatureUnavailable` → `order_id` 非空字符串（`ValueError`）→
  订单不存在 `UnknownOrder(order_id)`。
- 返回 `[(from_courier, to_courier, at), ...]`（`str`, `str`, `float`），**`ORDER BY id ASC`**；
  无记录返回 `[]`。

### `compat_report(conn) -> dict`

- 不要求 schema 就绪：`schema_version(conn) is None` → 返回 `{"schema_version": None, "flags": {},
  "orders": 0}`。
- 否则：`flags` 取 `feature_flags` 全部行的 `{flag: bool(enabled)}`（**`ORDER BY flag ASC`**），
  v1（无 `feature_flags` 表）为 `{}`；`orders` 为 `orders` 表总行数（`int`）。
- 返回 `{"schema_version": int, "flags": dict[str, bool], "orders": int}`。
  典型 flags：v2 `{"zone_strict": True}`；v3 再加 `"sla_auto_reassign": True`；v4 再加
  `"capacity_guard": True`（键按字典序：`capacity_guard`, `sla_auto_reassign`, `zone_strict`）。

## `dispatch_log` 的 `round` 与 `detail` 格式汇总

| action | 触发 | `round` | `detail`（逐字） |
|---|---|---|---|
| `CREATE` | `create_order` 成功 | 当前 schema 版本 | `"weight=" + str(float(weight_kg))` |
| `ASSIGN` | `assign` 成功 | 当前 schema 版本 | `"courier=" + courier_id` |
| `REASSIGN` | `reassign_overdue` 改派成功 | 当前 schema 版本 | `from_courier + "->" + to_courier` |
| `REASSIGN_NONE` | `reassign_overdue` 无可用骑手 | 当前 schema 版本 | `"current=" + from_courier` |
| `DELIVERED` | `mark_delivered` 按时 | 当前 schema 版本 | `""` |
| `DELIVERED_LATE` | `mark_delivered` 超时 | 当前 schema 版本 | `"late_by=" + format(now - sla_deadline, ".1f")` |

## 多轮演进语义要点（判分逐条锁定）

- v1→v2：旧单（含 25kg 重单）`priority='NORMAL'`、`sla_deadline = created_at + 7200.0`，状态/骑手不变，
  仍可 `assign` / `mark_delivered` / `reassign_overdue`（升级到 v3 后）；v2 新单 >20.0 → `InvalidWeight`，
  `20.0` 允许；v1 新单 30.0 允许、30.01 拒绝。
- v1 不校验区域（`assign` 可跨区），v2+ 跨区 `ZoneMismatch`。
- v1–v2 `reassign_overdue` / `reassign_history` / `set_capacity` → `FeatureUnavailable`；v1–v3 不启用容量
  护栏；v4 `capacity=1` 时同一骑手第二单 `CourierOverload`，`set_capacity` 扩容后可派。
- 升级不重置 `reassign_count`、`dispatch_log.round` 保留写入当时的版本号；`reassign_count=0` 是 v3 给
  旧单的默认值。
- 全部写入路径使用 `SAVEPOINT` + 失败 `ROLLBACK TO SAVEPOINT`：`migrate`（按版本）、`add_courier`、
  `create_order`、`assign`、`mark_delivered`、`reassign_overdue`（整批）。任一写入中途失败（如触发器
  ABORT）都不留半完成行，且既有数据完好。
- `init_db` / `migrate` 幂等：重复调用不报错、不新增 `schema_migrations` 行、不改既有 `applied_at`、
  不清数据。

## 判分

```sh
HARBOR_WORKDIR=<submission> python3 -m pytest tests/test_outputs.py -v
```

判分包含：结构检查（`task.yaml` / 里程碑 DAG 与显式 `edges` / 遥测 8 字段 / 审计记录 / 来源与许可）、
`instruction.md` 公共符号文档覆盖、参考解全量通过、空提交必须失败、变异测试 ≥ 15 个全部被杀、
`ruff` 与 `mypy` 0 错误、反作弊审计（夹具字面量 0 命中、禁网夹具、无时钟/随机、无 f-string SQL、
`bool`/`NaN` 守卫、`SAVEPOINT` 回滚、`ORDER BY` 确定性排序、`init_db` 幂等）。

## 交付物

- `app/logistics_evolution.py`：参考解，实现上述全部常量、异常、数据类、v1→v4 表结构/索引与 18 个公共函数
- `starter/app/logistics_evolution.py`：空提交骨架（`NotImplementedError` 桩）
- `tests/test_outputs.py`：判分测试
- `scripts/run.sh`：一键复现 gates（结构 → 空提交必败 → 注入参考解 → 变异测试 → pytest -v → ruff → mypy）
- `milestones.json` + `docs/dag.md`：6 个里程碑、依赖边、检查点与遥测字段
- `docs/`：`SOURCES.md`、`PROVENANCE.md`、`audit_record.json`、`model-trial.md`、`anti-cheat-audit.md`、
  `test-results.txt`、`mutation_report.json`、`run-telemetry.jsonl`
- `environment/`、`LICENSE`、`README.md`、`.github/workflows/ci.yml`
