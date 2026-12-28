"""Reference solution for Harbor task #17117.

物流调度服务多轮需求演进：v1→v4 版本化迁移、旧单兼容、分区与优先级 SLA、
超时改派与骑手容量护栏。

The module is intentionally deterministic: every timestamp is supplied by the caller and no
clock, random source, network module or third-party library is used.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import Any

CURRENT_VERSION = 4
MAX_WEIGHT_V1 = 30.0
MAX_WEIGHT_V2 = 20.0
DEFAULT_CAPACITY = 3
MIN_CAPACITY = 1
MAX_CAPACITY = 10
PRIORITIES: dict[str, int] = {"NORMAL": 0, "HIGH": 1, "VIP": 2}
SLA_SECONDS: dict[str, float] = {"NORMAL": 7200.0, "HIGH": 1800.0, "VIP": 600.0}
BACKFILL_SLA = 7200.0

STATUS_CREATED = "CREATED"
STATUS_ASSIGNED = "ASSIGNED"
STATUS_IN_TRANSIT = "IN_TRANSIT"
STATUS_DELIVERED = "DELIVERED"
ORDER_STATUSES: tuple[str, ...] = (STATUS_CREATED, STATUS_ASSIGNED, STATUS_IN_TRANSIT, STATUS_DELIVERED)
ACTIVE_STATUSES: tuple[str, ...] = (STATUS_ASSIGNED, STATUS_IN_TRANSIT)

FLAG_ZONE_STRICT = "zone_strict"
FLAG_SLA_AUTO_REASSIGN = "sla_auto_reassign"
FLAG_CAPACITY_GUARD = "capacity_guard"

ACTION_CREATE = "CREATE"
ACTION_ASSIGN = "ASSIGN"
ACTION_REASSIGN = "REASSIGN"
ACTION_REASSIGN_NONE = "REASSIGN_NONE"
ACTION_DELIVERED = "DELIVERED"
ACTION_DELIVERED_LATE = "DELIVERED_LATE"

INDEX_DISPATCH_LOG_ORDER = "idx_dispatch_log_order"
INDEX_REASSIGN_EVENTS_ORDER = "idx_reassign_events_order"
INDEX_ORDERS_STATUS_SLA = "idx_orders_status_sla"


class EvolutionError(Exception):
    """Base error for the logistics evolution service."""


class UnknownVersion(EvolutionError):
    pass


class MigrationRegression(EvolutionError):
    pass


class SchemaNotReady(EvolutionError):
    pass


class InvalidWeight(EvolutionError):
    pass


class UnknownPriority(EvolutionError):
    pass


class DuplicateOrder(EvolutionError):
    pass


class DuplicateCourier(EvolutionError):
    pass


class UnknownOrder(EvolutionError):
    pass


class UnknownCourier(EvolutionError):
    pass


class InvalidCapacity(EvolutionError):
    pass


class ZoneMismatch(EvolutionError):
    pass


class CourierUnavailable(EvolutionError):
    pass


class CourierOverload(EvolutionError):
    pass


class OrderStateError(EvolutionError):
    pass


class FeatureUnavailable(EvolutionError):
    pass


@dataclass(frozen=True)
class ReassignResult:
    """One successful overdue reassignment: order_id moved from from_courier to to_courier."""

    order_id: str
    from_courier: str
    to_courier: str


# -- validation helpers ------------------------------------------------------
def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


def _require_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _require_flag(value: Any, name: str) -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ValueError(f"{name} must be a bool or 0/1")


def _require_weight(value: Any, limit: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidWeight(value)
    try:
        weight = float(value)
    except OverflowError as exc:
        raise InvalidWeight(value) from exc
    if not math.isfinite(weight) or weight <= 0 or weight > limit:
        raise InvalidWeight(value)
    return weight


# -- schema helpers ----------------------------------------------------------
def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
    return row is not None


def schema_version(conn: sqlite3.Connection) -> int | None:
    if not _table_exists(conn, "schema_migrations"):
        return None
    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    if row is None or row[0] is None:
        return None
    return int(row[0])


def _require_version(conn: sqlite3.Connection) -> int:
    ver = schema_version(conn)
    if ver is None:
        raise SchemaNotReady("call migrate() or init_db() before using the service")
    if ver < 1 or ver > CURRENT_VERSION:
        raise UnknownVersion(ver)
    return ver


# -- migrations --------------------------------------------------------------
def _migration_v1(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE couriers("
        "courier_id TEXT PRIMARY KEY, "
        "zone TEXT NOT NULL, "
        "active INTEGER NOT NULL DEFAULT 1)"
    )
    conn.execute(
        "CREATE TABLE orders("
        "order_id TEXT PRIMARY KEY, "
        "zone TEXT NOT NULL, "
        "weight_kg REAL NOT NULL, "
        "status TEXT NOT NULL, "
        "courier_id TEXT, "
        "created_at REAL NOT NULL, "
        "updated_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE dispatch_log("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "order_id TEXT NOT NULL, "
        "round INTEGER NOT NULL, "
        "action TEXT NOT NULL, "
        "at REAL NOT NULL, "
        "detail TEXT NOT NULL DEFAULT '')"
    )
    conn.execute("CREATE INDEX idx_dispatch_log_order ON dispatch_log(order_id, id)")


def _migration_v2(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE orders ADD COLUMN priority TEXT NOT NULL DEFAULT 'NORMAL'")
    conn.execute("ALTER TABLE orders ADD COLUMN sla_deadline REAL")
    conn.execute(
        "UPDATE orders SET priority = 'NORMAL', sla_deadline = created_at + ? WHERE sla_deadline IS NULL",
        (BACKFILL_SLA,),
    )
    conn.execute("CREATE TABLE feature_flags(flag TEXT PRIMARY KEY, enabled INTEGER NOT NULL)")
    conn.execute("INSERT INTO feature_flags(flag, enabled) VALUES (?, 1)", (FLAG_ZONE_STRICT,))


def _migration_v3(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE orders ADD COLUMN reassign_count INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "CREATE TABLE reassign_events("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "order_id TEXT NOT NULL, "
        "from_courier TEXT NOT NULL, "
        "to_courier TEXT NOT NULL, "
        "at REAL NOT NULL)"
    )
    conn.execute("CREATE INDEX idx_reassign_events_order ON reassign_events(order_id, id)")
    conn.execute("CREATE INDEX idx_orders_status_sla ON orders(status, sla_deadline)")
    conn.execute("INSERT INTO feature_flags(flag, enabled) VALUES (?, 1)", (FLAG_SLA_AUTO_REASSIGN,))


def _migration_v4(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE couriers ADD COLUMN capacity INTEGER NOT NULL DEFAULT 3")
    conn.execute("INSERT INTO feature_flags(flag, enabled) VALUES (?, 1)", (FLAG_CAPACITY_GUARD,))


def migrate(conn: sqlite3.Connection, target: int = CURRENT_VERSION, now: float = 0.0) -> int:
    if isinstance(target, bool) or not isinstance(target, int) or target < 1 or target > CURRENT_VERSION:
        raise UnknownVersion(target)
    applied_at = _require_number(now, "now")
    cur = schema_version(conn)
    if cur is not None and (cur < 1 or cur > CURRENT_VERSION):
        raise UnknownVersion(cur)
    if cur is not None and target < cur:
        raise MigrationRegression(target, cur)
    start = 0 if cur is None else cur
    for version in range(start + 1, target + 1):
        conn.execute("SAVEPOINT migrate_step")
        try:
            if version == 1:
                _migration_v1(conn)
            elif version == 2:
                _migration_v2(conn)
            elif version == 3:
                _migration_v3(conn)
            else:
                _migration_v4(conn)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, applied_at)
            )
            conn.execute("RELEASE SAVEPOINT migrate_step")
        except BaseException:
            conn.execute("ROLLBACK TO SAVEPOINT migrate_step")
            conn.execute("RELEASE SAVEPOINT migrate_step")
            raise
        conn.commit()
    return schema_version(conn) or 0


def init_db(conn: sqlite3.Connection, now: float = 0.0) -> int:
    return migrate(conn, CURRENT_VERSION, now)


# -- logging -----------------------------------------------------------------
def _log(conn: sqlite3.Connection, order_id: str, action: str, at: float, detail: str, round_no: int) -> None:
    conn.execute(
        "INSERT INTO dispatch_log(order_id, round, action, at, detail) VALUES (?, ?, ?, ?, ?)",
        (order_id, round_no, action, at, detail),
    )


# -- row readers -------------------------------------------------------------
def _select_order_columns(ver: int) -> str:
    base = "order_id, zone, weight_kg, status, courier_id, created_at, updated_at"
    if ver < 2:
        return base
    if ver < 3:
        return base + ", priority, sla_deadline"
    return base + ", priority, sla_deadline, reassign_count"


def _order_from_row(row: tuple[Any, ...], ver: int) -> dict[str, Any]:
    data: dict[str, Any] = {
        "order_id": str(row[0]),
        "zone": str(row[1]),
        "weight_kg": float(row[2]),
        "status": str(row[3]),
        "courier_id": None if row[4] is None else str(row[4]),
        "created_at": float(row[5]),
        "updated_at": float(row[6]),
        "priority": None if ver < 2 else str(row[7]),
        "sla_deadline": None if ver < 2 else (None if row[8] is None else float(row[8])),
        "reassign_count": 0 if ver < 3 else int(row[9]),
    }
    return data


def _order_row(conn: sqlite3.Connection, order_id: str) -> dict[str, Any] | None:
    ver = _require_version(conn)
    row = conn.execute(
        "SELECT " + _select_order_columns(ver) + " FROM orders WHERE order_id = ?", (order_id,)
    ).fetchone()
    if row is None:
        return None
    return _order_from_row(row, ver)


def get_order(conn: sqlite3.Connection, order_id: str) -> dict[str, Any]:
    _require_version(conn)
    _require_non_empty_str(order_id, "order_id")
    row = _order_row(conn, order_id)
    if row is None:
        raise UnknownOrder(order_id)
    return row


def _courier_from_row(row: tuple[Any, ...], ver: int) -> dict[str, Any]:
    return {
        "courier_id": str(row[0]),
        "zone": str(row[1]),
        "active": int(row[2]),
        "capacity": None if ver < 4 else int(row[3]),
    }


def _courier_row(conn: sqlite3.Connection, courier_id: str) -> dict[str, Any] | None:
    ver = _require_version(conn)
    columns = "courier_id, zone, active" if ver < 4 else "courier_id, zone, active, capacity"
    row = conn.execute(
        "SELECT " + columns + " FROM couriers WHERE courier_id = ?", (courier_id,)
    ).fetchone()
    if row is None:
        return None
    return _courier_from_row(row, ver)


def get_courier(conn: sqlite3.Connection, courier_id: str) -> dict[str, Any]:
    _require_version(conn)
    _require_non_empty_str(courier_id, "courier_id")
    row = _courier_row(conn, courier_id)
    if row is None:
        raise UnknownCourier(courier_id)
    return row


def list_couriers(
    conn: sqlite3.Connection, zone: str | None = None, active: int | bool | None = None
) -> list[dict[str, Any]]:
    ver = _require_version(conn)
    clauses: list[str] = []
    params: list[Any] = []
    if zone is not None:
        _require_non_empty_str(zone, "zone")
        clauses.append("zone = ?")
        params.append(zone)
    if active is not None:
        clauses.append("active = ?")
        params.append(_require_flag(active, "active"))
    columns = "courier_id, zone, active" if ver < 4 else "courier_id, zone, active, capacity"
    sql = "SELECT " + columns + " FROM couriers"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY courier_id ASC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    return [_courier_from_row(row, ver) for row in rows]


def list_orders(
    conn: sqlite3.Connection, zone: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    ver = _require_version(conn)
    clauses: list[str] = []
    params: list[Any] = []
    if zone is not None:
        _require_non_empty_str(zone, "zone")
        clauses.append("zone = ?")
        params.append(zone)
    if status is not None:
        if not isinstance(status, str) or status not in ORDER_STATUSES:
            raise ValueError(f"status must be one of {ORDER_STATUSES}")
        clauses.append("status = ?")
        params.append(status)
    sql = "SELECT " + _select_order_columns(ver) + " FROM orders"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_at ASC, order_id ASC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    return [_order_from_row(row, ver) for row in rows]


def list_dispatch_log(conn: sqlite3.Connection, order_id: str | None = None) -> list[dict[str, Any]]:
    _require_version(conn)
    sql = "SELECT id, order_id, round, action, at, detail FROM dispatch_log"
    params: list[Any] = []
    if order_id is not None:
        _require_non_empty_str(order_id, "order_id")
        sql += " WHERE order_id = ?"
        params.append(order_id)
    sql = sql + " ORDER BY id ASC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    return [
        {
            "id": int(row[0]),
            "order_id": str(row[1]),
            "round": int(row[2]),
            "action": str(row[3]),
            "at": float(row[4]),
            "detail": str(row[5]),
        }
        for row in rows
    ]


# -- couriers ----------------------------------------------------------------
def add_courier(
    conn: sqlite3.Connection, courier_id: str, zone: str, capacity: int | None = None
) -> dict[str, Any]:
    ver = _require_version(conn)
    _require_non_empty_str(courier_id, "courier_id")
    _require_non_empty_str(zone, "zone")
    if capacity is not None:
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise InvalidCapacity(capacity)
        if capacity < MIN_CAPACITY or capacity > MAX_CAPACITY:
            raise InvalidCapacity(capacity)
    if _courier_row(conn, courier_id) is not None:
        raise DuplicateCourier(courier_id)
    conn.execute("SAVEPOINT add_courier_step")
    try:
        if ver >= 4:
            cap = DEFAULT_CAPACITY if capacity is None else capacity
            conn.execute(
                "INSERT INTO couriers(courier_id, zone, active, capacity) VALUES (?, ?, 1, ?)",
                (courier_id, zone, cap),
            )
        else:
            conn.execute("INSERT INTO couriers(courier_id, zone, active) VALUES (?, ?, 1)", (courier_id, zone))
        conn.execute("RELEASE SAVEPOINT add_courier_step")
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT add_courier_step")
        conn.execute("RELEASE SAVEPOINT add_courier_step")
        raise
    conn.commit()
    return get_courier(conn, courier_id)


def set_courier_active(conn: sqlite3.Connection, courier_id: str, active: bool) -> None:
    _require_version(conn)
    _require_non_empty_str(courier_id, "courier_id")
    flag = _require_flag(active, "active")
    if _courier_row(conn, courier_id) is None:
        raise UnknownCourier(courier_id)
    conn.execute("UPDATE couriers SET active = ? WHERE courier_id = ?", (flag, courier_id))
    conn.commit()


def set_capacity(conn: sqlite3.Connection, courier_id: str, capacity: int) -> None:
    ver = _require_version(conn)
    if ver < 4:
        raise FeatureUnavailable("capacity requires schema v4")
    _require_non_empty_str(courier_id, "courier_id")
    if isinstance(capacity, bool) or not isinstance(capacity, int):
        raise InvalidCapacity(capacity)
    if capacity < MIN_CAPACITY or capacity > MAX_CAPACITY:
        raise InvalidCapacity(capacity)
    if _courier_row(conn, courier_id) is None:
        raise UnknownCourier(courier_id)
    conn.execute("UPDATE couriers SET capacity = ? WHERE courier_id = ?", (capacity, courier_id))
    conn.commit()


# -- orders ------------------------------------------------------------------
def create_order(
    conn: sqlite3.Connection,
    order_id: str,
    zone: str,
    weight_kg: float,
    created_at: float,
    priority: str = "NORMAL",
) -> dict[str, Any]:
    ver = _require_version(conn)
    _require_non_empty_str(order_id, "order_id")
    _require_non_empty_str(zone, "zone")
    limit = MAX_WEIGHT_V1 if ver < 2 else MAX_WEIGHT_V2
    weight = _require_weight(weight_kg, limit)
    if not isinstance(priority, str) or priority not in PRIORITIES:
        raise UnknownPriority(priority)
    created = _require_number(created_at, "created_at")
    if _order_row(conn, order_id) is not None:
        raise DuplicateOrder(order_id)
    detail = "weight=" + str(weight)
    conn.execute("SAVEPOINT create_order_step")
    try:
        if ver < 2:
            conn.execute(
                "INSERT INTO orders(order_id, zone, weight_kg, status, courier_id, created_at, updated_at) "
                "VALUES (?, ?, ?, 'CREATED', NULL, ?, ?)",
                (order_id, zone, weight, created, created),
            )
        else:
            sla = created + SLA_SECONDS[priority]
            conn.execute(
                "INSERT INTO orders(order_id, zone, weight_kg, status, courier_id, created_at, updated_at, "
                "priority, sla_deadline) VALUES (?, ?, ?, 'CREATED', NULL, ?, ?, ?, ?)",
                (order_id, zone, weight, created, created, priority, sla),
            )
        _log(conn, order_id, ACTION_CREATE, created, detail, ver)
        conn.execute("RELEASE SAVEPOINT create_order_step")
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT create_order_step")
        conn.execute("RELEASE SAVEPOINT create_order_step")
        raise
    conn.commit()
    return get_order(conn, order_id)


def _courier_load(conn: sqlite3.Connection, courier_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM orders WHERE courier_id = ? AND status IN ('ASSIGNED', 'IN_TRANSIT')",
        (courier_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def assign(conn: sqlite3.Connection, order_id: str, courier_id: str, now: float) -> dict[str, Any]:
    ver = _require_version(conn)
    _require_non_empty_str(order_id, "order_id")
    _require_non_empty_str(courier_id, "courier_id")
    at = _require_number(now, "now")
    order = _order_row(conn, order_id)
    if order is None:
        raise UnknownOrder(order_id)
    courier = _courier_row(conn, courier_id)
    if courier is None:
        raise UnknownCourier(courier_id)
    if courier["active"] == 0:
        raise CourierUnavailable(courier_id)
    if order["status"] != STATUS_CREATED:
        raise OrderStateError(order["status"])
    if ver >= 2 and order["zone"] != courier["zone"]:
        raise ZoneMismatch(order["zone"], courier["zone"])
    if ver >= 4 and _courier_load(conn, courier_id) >= int(courier["capacity"]):
        raise CourierOverload(courier_id)
    detail = "courier=" + courier_id
    conn.execute("SAVEPOINT assign_step")
    try:
        conn.execute(
            "UPDATE orders SET status = 'ASSIGNED', courier_id = ?, updated_at = ? WHERE order_id = ?",
            (courier_id, at, order_id),
        )
        _log(conn, order_id, ACTION_ASSIGN, at, detail, ver)
        conn.execute("RELEASE SAVEPOINT assign_step")
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT assign_step")
        conn.execute("RELEASE SAVEPOINT assign_step")
        raise
    conn.commit()
    return get_order(conn, order_id)


def mark_delivered(conn: sqlite3.Connection, order_id: str, now: float) -> bool:
    ver = _require_version(conn)
    _require_non_empty_str(order_id, "order_id")
    at = _require_number(now, "now")
    order = _order_row(conn, order_id)
    if order is None:
        raise UnknownOrder(order_id)
    if order["status"] not in ACTIVE_STATUSES:
        raise OrderStateError(order["status"])
    sla = order["sla_deadline"]
    if sla is not None and at > float(sla):
        late = True
        action = ACTION_DELIVERED_LATE
        detail = "late_by=" + format(at - float(sla), ".1f")
    else:
        late = False
        action = ACTION_DELIVERED
        detail = ""
    conn.execute("SAVEPOINT deliver_step")
    try:
        conn.execute(
            "UPDATE orders SET status = 'DELIVERED', updated_at = ? WHERE order_id = ?", (at, order_id)
        )
        _log(conn, order_id, action, at, detail, ver)
        conn.execute("RELEASE SAVEPOINT deliver_step")
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT deliver_step")
        conn.execute("RELEASE SAVEPOINT deliver_step")
        raise
    conn.commit()
    return late


def reassign_overdue(conn: sqlite3.Connection, now: float) -> list[ReassignResult]:
    ver = _require_version(conn)
    if ver < 3:
        raise FeatureUnavailable("reassign_overdue requires schema v3")
    at = _require_number(now, "now")
    rows = conn.execute(
        "SELECT order_id, zone, courier_id FROM orders "
        "WHERE status IN ('ASSIGNED', 'IN_TRANSIT') AND sla_deadline IS NOT NULL AND sla_deadline < ? "
        "ORDER BY sla_deadline ASC, order_id ASC",
        (at,),
    ).fetchall()
    results: list[ReassignResult] = []
    conn.execute("SAVEPOINT reassign_batch")
    try:
        for row in rows:
            order_id = str(row[0])
            zone = str(row[1])
            current = str(row[2])
            if ver >= 4:
                couriers = conn.execute(
                    "SELECT courier_id, capacity FROM couriers "
                    "WHERE zone = ? AND active = 1 AND courier_id != ? ORDER BY courier_id ASC",
                    (zone, current),
                ).fetchall()
            else:
                couriers = conn.execute(
                    "SELECT courier_id FROM couriers "
                    "WHERE zone = ? AND active = 1 AND courier_id != ? ORDER BY courier_id ASC",
                    (zone, current),
                ).fetchall()
            best: tuple[int, str] | None = None
            for c_row in couriers:
                cid = str(c_row[0])
                load = _courier_load(conn, cid)
                if ver >= 4 and load >= int(c_row[1]):
                    continue
                candidate = (load, cid)
                if best is None or candidate < best:
                    best = candidate
            if best is None:
                _log(conn, order_id, ACTION_REASSIGN_NONE, at, "current=" + current, ver)
                continue
            to_courier = best[1]
            conn.execute(
                "UPDATE orders SET courier_id = ?, updated_at = ?, reassign_count = reassign_count + 1 "
                "WHERE order_id = ?",
                (to_courier, at, order_id),
            )
            conn.execute(
                "INSERT INTO reassign_events(order_id, from_courier, to_courier, at) VALUES (?, ?, ?, ?)",
                (order_id, current, to_courier, at),
            )
            _log(conn, order_id, ACTION_REASSIGN, at, current + "->" + to_courier, ver)
            results.append(ReassignResult(order_id=order_id, from_courier=current, to_courier=to_courier))
        conn.execute("RELEASE SAVEPOINT reassign_batch")
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT reassign_batch")
        conn.execute("RELEASE SAVEPOINT reassign_batch")
        raise
    conn.commit()
    return results


# -- history & reports -------------------------------------------------------
def order_history(conn: sqlite3.Connection, order_id: str) -> list[tuple[int, str]]:
    _require_version(conn)
    _require_non_empty_str(order_id, "order_id")
    if _order_row(conn, order_id) is None:
        raise UnknownOrder(order_id)
    rows = conn.execute(
        "SELECT round, action FROM dispatch_log WHERE order_id = ? ORDER BY id ASC", (order_id,)
    ).fetchall()
    return [(int(r[0]), str(r[1])) for r in rows]


def reassign_history(conn: sqlite3.Connection, order_id: str) -> list[tuple[str, str, float]]:
    ver = _require_version(conn)
    if ver < 3:
        raise FeatureUnavailable("reassign_history requires schema v3")
    _require_non_empty_str(order_id, "order_id")
    if _order_row(conn, order_id) is None:
        raise UnknownOrder(order_id)
    rows = conn.execute(
        "SELECT from_courier, to_courier, at FROM reassign_events WHERE order_id = ? ORDER BY id ASC",
        (order_id,),
    ).fetchall()
    return [(str(r[0]), str(r[1]), float(r[2])) for r in rows]


def compat_report(conn: sqlite3.Connection) -> dict[str, Any]:
    ver = schema_version(conn)
    if ver is None:
        return {"schema_version": None, "flags": {}, "orders": 0}
    flags: dict[str, bool] = {}
    if _table_exists(conn, "feature_flags"):
        for row in conn.execute("SELECT flag, enabled FROM feature_flags ORDER BY flag ASC").fetchall():
            flags[str(row[0])] = bool(row[1])
    orders = 0
    if _table_exists(conn, "orders"):
        orders = int(conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0])
    return {"schema_version": ver, "flags": flags, "orders": orders}
