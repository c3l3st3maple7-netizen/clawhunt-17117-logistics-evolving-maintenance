#!/usr/bin/env python3
"""Mutation testing for #17117: apply semantic mutants to the reference module and require every one killed.

Each mutant is a single exact substring replacement in app/logistics_evolution.py. The mutant is run
against the grading tests in a temporary copy (HARBOR_MUTATION_RUN=1 skips report-artifact checks so
only behavioural tests can kill it). Results go to docs/mutation_report.json with the failing test
names recorded for every killed mutant.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TASK_ROOT = Path(__file__).resolve().parents[1]
MODULE = "app/logistics_evolution.py"
FAILED_RE = re.compile(r"FAILED\s+tests/test_outputs\.py::(\w+)")

MUTANTS: list[tuple[str, str, str, str]] = [
    # -- constants -----------------------------------------------------------
    ("max_weight_v1_lowered", "v1 weight ceiling lowered from 30.0 to 29.0",
     "MAX_WEIGHT_V1 = 30.0", "MAX_WEIGHT_V1 = 29.0"),
    ("max_weight_v2_raised", "v2 weight ceiling raised from 20.0 to 20.5",
     "MAX_WEIGHT_V2 = 20.0", "MAX_WEIGHT_V2 = 20.5"),
    ("default_capacity_changed", "default capacity changed from 3 to 2",
     "DEFAULT_CAPACITY = 3", "DEFAULT_CAPACITY = 2"),
    ("max_capacity_raised", "capacity ceiling raised from 10 to 11",
     "MAX_CAPACITY = 10", "MAX_CAPACITY = 11"),
    ("sla_vip_wrong", "VIP SLA 600s changed to 300s", '"VIP": 600.0', '"VIP": 300.0'),
    ("sla_high_wrong", "HIGH SLA 1800s changed to 3600s", '"HIGH": 1800.0', '"HIGH": 3600.0'),
    ("backfill_sla_wrong", "v2 backfill SLA 7200s changed to 3600s",
     "BACKFILL_SLA = 7200.0", "BACKFILL_SLA = 3600.0"),
    # -- migration -----------------------------------------------------------
    ("migration_regression_allowed", "migrate() no longer rejects target < current",
     "if cur is not None and target < cur:", "if cur is not None and target < 0:"),
    ("target_bool_accepted", "migrate() accepts bool target (True == 1)",
     "if isinstance(target, bool) or not isinstance(target, int) or target < 1 or target > CURRENT_VERSION:",
     "if not isinstance(target, int) or target < 1 or target > CURRENT_VERSION:"),
    ("unknown_current_not_checked", "migrate() skips the unknown-current-version guard",
     "if cur is not None and (cur < 1 or cur > CURRENT_VERSION):", "if False:"),
    ("migrate_applied_at_zero", "schema_migrations.applied_at stored as 0.0 instead of now",
     '"INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, applied_at)',
     '"INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, 0.0)'),
    ("v2_backfill_skipped", "v2 legacy backfill updates no rows",
     "UPDATE orders SET priority = 'NORMAL', sla_deadline = created_at + ? WHERE sla_deadline IS NULL",
     "UPDATE orders SET priority = 'NORMAL', sla_deadline = created_at + ? WHERE 1 = 0"),
    ("v2_flag_renamed", "v2 writes zone_strict_v2 instead of zone_strict",
     "(FLAG_ZONE_STRICT,))", '("zone_strict_v2",))'),
    ("v3_flag_missing", "v3 does not write the sla_auto_reassign flag",
     'conn.execute("INSERT INTO feature_flags(flag, enabled) VALUES (?, 1)", (FLAG_SLA_AUTO_REASSIGN,))',
     "pass"),
    ("v4_flag_missing", "v4 does not write the capacity_guard flag",
     'conn.execute("INSERT INTO feature_flags(flag, enabled) VALUES (?, 1)", (FLAG_CAPACITY_GUARD,))',
     "pass"),
    ("v4_capacity_default_changed", "v4 capacity column default changed from 3 to 2",
     "ALTER TABLE couriers ADD COLUMN capacity INTEGER NOT NULL DEFAULT 3",
     "ALTER TABLE couriers ADD COLUMN capacity INTEGER NOT NULL DEFAULT 2"),
    ("init_db_returns_v3", "init_db() migrates only to v3",
     "return migrate(conn, CURRENT_VERSION, now)", "return migrate(conn, 3, now)"),
    ("migrate_step_rollback_removed", "migrate() releases a failed step without rolling back",
     'conn.execute("ROLLBACK TO SAVEPOINT migrate_step")', "pass"),
    # -- validation guards ---------------------------------------------------
    ("bool_weight_accepted", "_require_weight accepts bool",
     "if isinstance(value, bool) or not isinstance(value, (int, float)):\n        raise InvalidWeight(value)",
     "if not isinstance(value, (int, float)):\n        raise InvalidWeight(value)"),
    ("nan_weight_accepted", "_require_weight accepts NaN",
     "if not math.isfinite(weight) or weight <= 0 or weight > limit:",
     "if weight <= 0 or weight > limit:"),
    ("weight_limit_inclusive", "weight == limit rejected (must be allowed)",
     "if not math.isfinite(weight) or weight <= 0 or weight > limit:",
     "if not math.isfinite(weight) or weight <= 0 or weight >= limit:"),
    ("bool_number_accepted", "_require_number accepts bool",
     'if isinstance(value, bool) or not isinstance(value, (int, float)):\n        raise ValueError(f"{name} must be a finite number")',
     'if not isinstance(value, (int, float)):\n        raise ValueError(f"{name} must be a finite number")'),
    ("nan_number_accepted", "_require_number accepts NaN/Inf",
     "if not math.isfinite(number):", "if False:"),
    ("flag_bool_rejected", "_require_flag rejects True/False instead of mapping to 1/0",
     "if isinstance(value, bool):\n        return 1 if value else 0",
     'if isinstance(value, bool):\n        raise ValueError("bool flag")'),
    ("flag_allows_2", "_require_flag accepts any int (2, -1)",
     "if isinstance(value, int) and value in (0, 1):\n        return value",
     "if isinstance(value, int):\n        return value"),
    ("blank_str_allowed", "whitespace-only string accepted as an id",
     'if not isinstance(value, str) or value.strip() == "":',
     'if not isinstance(value, str) or value == "":'),
    # -- create_order --------------------------------------------------------
    ("priority_case_insensitive", "priority lookup upper-cases the input",
     "if not isinstance(priority, str) or priority not in PRIORITIES:",
     "if not isinstance(priority, str) or priority.upper() not in PRIORITIES:"),
    ("priority_unhashable_unguarded", "priority list input raises TypeError instead of UnknownPriority",
     "if not isinstance(priority, str) or priority not in PRIORITIES:",
     "if priority not in PRIORITIES:"),
    ("create_limit_always_v2", "create_order uses 20kg limit even at v1",
     "limit = MAX_WEIGHT_V1 if ver < 2 else MAX_WEIGHT_V2", "limit = MAX_WEIGHT_V2"),
    ("duplicate_order_check_removed", "DuplicateOrder pre-check removed",
     "if _order_row(conn, order_id) is not None:\n        raise DuplicateOrder(order_id)",
     "if False:\n        raise DuplicateOrder(order_id)"),
    ("create_detail_format", "CREATE detail prefix changed from weight= to w=",
     'detail = "weight=" + str(weight)', 'detail = "w=" + str(weight)'),
    ("sla_uses_normal_always", "v2+ sla_deadline always uses NORMAL SLA",
     "sla = created + SLA_SECONDS[priority]", 'sla = created + SLA_SECONDS["NORMAL"]'),
    ("create_round_uses_current", "CREATE log row records CURRENT_VERSION instead of schema version",
     "_log(conn, order_id, ACTION_CREATE, created, detail, ver)",
     "_log(conn, order_id, ACTION_CREATE, created, detail, CURRENT_VERSION)"),
    ("create_rollback_removed", "create_order does not roll back on log failure",
     'conn.execute("ROLLBACK TO SAVEPOINT create_order_step")', "pass"),
    # -- assign --------------------------------------------------------------
    ("zone_check_dropped", "assign() no longer enforces same zone at v2+",
     'if ver >= 2 and order["zone"] != courier["zone"]:', "if False:"),
    ("zone_check_at_v1_too", "assign() enforces same zone at v1 as well",
     'if ver >= 2 and order["zone"] != courier["zone"]:',
     'if order["zone"] != courier["zone"]:'),
    ("inactive_courier_allowed", "inactive courier can be assigned",
     'if courier["active"] == 0:\n        raise CourierUnavailable(courier_id)',
     'if False:\n        raise CourierUnavailable(courier_id)'),
    ("order_state_check_removed", "assign() ignores non-CREATED order state",
     'if order["status"] != STATUS_CREATED:\n        raise OrderStateError(order["status"])',
     'if False:\n        raise OrderStateError(order["status"])'),
    ("capacity_guard_dropped", "v4 courier capacity guard disabled",
     'if ver >= 4 and _courier_load(conn, courier_id) >= int(courier["capacity"]):', "if False:"),
    ("capacity_guard_inclusive", "capacity guard uses > instead of >=",
     'if ver >= 4 and _courier_load(conn, courier_id) >= int(courier["capacity"]):',
     'if ver >= 4 and _courier_load(conn, courier_id) > int(courier["capacity"]):'),
    ("capacity_guard_at_v3", "capacity guard also enabled at v3 (no capacity column)",
     'if ver >= 4 and _courier_load(conn, courier_id) >= int(courier["capacity"]):',
     'if ver >= 3 and _courier_load(conn, courier_id) >= int(courier["capacity"]):'),
    ("load_filter_assigned_only", "courier load ignores IN_TRANSIT orders",
     '"SELECT COUNT(*) FROM orders WHERE courier_id = ? AND status IN (\'ASSIGNED\', \'IN_TRANSIT\')",',
     '"SELECT COUNT(*) FROM orders WHERE courier_id = ? AND status = \'ASSIGNED\'",'),
    ("assign_log_detail", "ASSIGN detail drops the courier= prefix",
     'detail = "courier=" + courier_id', "detail = courier_id"),
    ("assign_updated_at_wrong", "assign() keeps old updated_at",
     "            (courier_id, at, order_id),", '            (courier_id, order["updated_at"], order_id),'),
    ("assign_rollback_removed", "assign() does not roll back on log failure",
     'conn.execute("ROLLBACK TO SAVEPOINT assign_step")', "pass"),
    # -- mark_delivered ------------------------------------------------------
    ("late_boundary_inclusive", "now == sla_deadline treated as late",
     "if sla is not None and at > float(sla):", "if sla is not None and at >= float(sla):"),
    ("v1_delivery_considered_late", "v1 (sla_deadline None) deliveries treated as late",
     "if sla is not None and at > float(sla):", "if at > float(sla or 0):"),
    ("late_detail_precision", "DELIVERED_LATE detail uses two decimals",
     'detail = "late_by=" + format(at - float(sla), ".1f")',
     'detail = "late_by=" + format(at - float(sla), ".2f")'),
    ("delivered_late_action_swapped", "late delivery logs DELIVERED instead of DELIVERED_LATE",
     "action = ACTION_DELIVERED_LATE", "action = ACTION_DELIVERED"),
    ("transit_delivery_rejected", "mark_delivered rejects IN_TRANSIT orders",
     'if order["status"] not in ACTIVE_STATUSES:', 'if order["status"] != STATUS_ASSIGNED:'),
    ("deliver_rollback_removed", "mark_delivered does not roll back on log failure",
     'conn.execute("ROLLBACK TO SAVEPOINT deliver_step")', "pass"),
    # -- reassign_overdue ----------------------------------------------------
    ("reassign_v3_guard_removed", "reassign_overdue allowed before schema v3",
     '    if ver < 3:\n        raise FeatureUnavailable("reassign_overdue requires schema v3")',
     '    if False:\n        raise FeatureUnavailable("reassign_overdue requires schema v3")'),
    ("reassign_overdue_inclusive", "now == sla_deadline treated as overdue",
     "AND sla_deadline IS NOT NULL AND sla_deadline < ? ", "AND sla_deadline IS NOT NULL AND sla_deadline <= ? "),
    ("reassign_order_by_wrong", "overdue orders processed in wrong order",
     '"ORDER BY sla_deadline ASC, order_id ASC",', '"ORDER BY order_id DESC",'),
    ("reassign_v3_selects_capacity", "v3 branch selects capacity column (missing at v3)",
     '"SELECT courier_id FROM couriers "\n                    "WHERE zone = ? AND active = 1 AND courier_id != ? ORDER BY courier_id ASC",',
     '"SELECT courier_id, capacity FROM couriers "\n                    "WHERE zone = ? AND active = 1 AND courier_id != ? ORDER BY courier_id ASC",'),
    ("reassign_candidate_inactive_allowed", "inactive courier accepted as reassign target",
     '"SELECT courier_id, capacity FROM couriers "\n                    "WHERE zone = ? AND active = 1 AND courier_id != ? ORDER BY courier_id ASC",',
     '"SELECT courier_id, capacity FROM couriers "\n                    "WHERE zone = ? AND active >= 0 AND courier_id != ? ORDER BY courier_id ASC",'),
    ("reassign_tiebreak_desc", "candidate tie-break picks the larger (load, courier_id)",
     "if best is None or candidate < best:", "if best is None or candidate > best:"),
    ("reassign_load_ignored", "candidate load always 0 (least-loaded ignored)",
     "load = _courier_load(conn, cid)", "load = 0"),
    ("reassign_capacity_skip_dropped", "full candidates are not skipped at v4",
     "if ver >= 4 and load >= int(c_row[1]):\n                    continue",
     "if False:\n                    continue"),
    ("reassign_none_detail", "REASSIGN_NONE detail drops the current courier id",
     '_log(conn, order_id, ACTION_REASSIGN_NONE, at, "current=" + current, ver)',
     '_log(conn, order_id, ACTION_REASSIGN_NONE, at, "current=none", ver)'),
    ("reassign_detail_format", "REASSIGN detail uses => instead of ->",
     'at, current + "->" + to_courier, ver)', 'at, current + "=>" + to_courier, ver)'),
    ("reassign_count_not_incremented", "reassign_count is not incremented",
     "reassign_count = reassign_count + 1 ", "reassign_count = reassign_count "),
    ("reassign_event_to_self", "reassign_events records to_courier = from_courier",
     "(order_id, current, to_courier, at),", "(order_id, current, current, at),"),
    ("reassign_rollback_removed", "reassign_overdue batch is not rolled back on failure",
     'conn.execute("ROLLBACK TO SAVEPOINT reassign_batch")', "pass"),
    ("reassign_updated_at_wrong", "reassign_overdue keeps old updated_at",
     "                (to_courier, at, order_id),", "                (to_courier, 0.0, order_id),"),
    # -- history / lists / compat -------------------------------------------
    ("order_history_desc", "order_history returns newest log first",
     '"SELECT round, action FROM dispatch_log WHERE order_id = ? ORDER BY id ASC", (order_id,)',
     '"SELECT round, action FROM dispatch_log WHERE order_id = ? ORDER BY id DESC", (order_id,)'),
    ("reassign_history_v3_guard_removed", "reassign_history allowed before schema v3",
     '    if ver < 3:\n        raise FeatureUnavailable("reassign_history requires schema v3")',
     '    if False:\n        raise FeatureUnavailable("reassign_history requires schema v3")'),
    ("compat_flags_order_desc", "compat_report flags not ordered by flag ASC",
     "ORDER BY flag ASC", "ORDER BY flag DESC"),
    ("compat_empty_orders_negative", "empty compat_report reports orders -1",
     '"orders": 0}', '"orders": -1}'),
    ("list_orders_order_dropped", "list_orders drops created_at tie-break",
     'sql += " ORDER BY created_at ASC, order_id ASC"', 'sql += " ORDER BY order_id ASC"'),
    ("list_couriers_order_desc", "list_couriers orders by courier_id DESC",
     'sql += " ORDER BY courier_id ASC"', 'sql += " ORDER BY courier_id DESC"'),
    ("list_dispatch_log_order_desc", "list_dispatch_log orders by id DESC",
     'sql = sql + " ORDER BY id ASC"', 'sql = sql + " ORDER BY id DESC"'),
    ("list_orders_status_unvalidated", "list_orders accepts unknown status values",
     "if not isinstance(status, str) or status not in ORDER_STATUSES:", "if False:"),
    ("set_capacity_v3_allowed", "set_capacity allowed before schema v4",
     'if ver < 4:\n        raise FeatureUnavailable("capacity requires schema v4")',
     'if False:\n        raise FeatureUnavailable("capacity requires schema v4")'),
    ("add_courier_capacity_unvalidated", "add_courier skips the 1..10 capacity range check",
     "        if capacity < MIN_CAPACITY or capacity > MAX_CAPACITY:\n            raise InvalidCapacity(capacity)",
     "        if False:\n            raise InvalidCapacity(capacity)"),
]


def main() -> int:
    workdir = Path(sys.argv[1]).resolve()
    source = (workdir / MODULE).read_text(encoding="utf-8")
    killed = 0
    results = []
    for label, description, old, new in MUTANTS:
        count = source.count(old)
        if count != 1:
            results.append({
                "label": label, "description": description, "module": MODULE,
                "status": "invalid", "reason": f"anchor matched {count} times", "failed_tests": [],
            })
            continue
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "work"
            shutil.copytree(workdir, copy)
            (copy / MODULE).write_text(source.replace(old, new, 1), encoding="utf-8")
            env = dict(os.environ)
            env["HARBOR_WORKDIR"] = str(copy)
            env["HARBOR_MUTATION_RUN"] = "1"
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-q", "-p", "no:cacheprovider",
                 "--tb=no"],
                cwd=TASK_ROOT, env=env, capture_output=True, text=True,
            )
            is_killed = proc.returncode != 0
            failed = list(dict.fromkeys(FAILED_RE.findall(proc.stdout + "\n" + proc.stderr)))[:12]
            killed += int(is_killed)
            row: dict[str, object] = {
                "label": label, "description": description, "module": MODULE,
                "status": "killed" if is_killed else "survived",
                "returncode": proc.returncode, "failed_tests": failed,
            }
            if not is_killed:
                row["output_tail"] = (proc.stdout + proc.stderr)[-600:]
            results.append(row)
    total = len(MUTANTS)
    invalid = [r["label"] for r in results if r["status"] == "invalid"]
    report = {
        "task_id": "17117",
        "python": platform.python_version(),
        "mutants": total,
        "killed": killed,
        "invalid": invalid,
        "kill_rate": round(killed / total, 3) if total else 0.0,
        "results": results,
    }
    out = TASK_ROOT / "docs" / "mutation_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"task_id": "17117", "python": report["python"], "mutants": total,
                      "killed": killed, "kill_rate": report["kill_rate"], "invalid": invalid},
                     ensure_ascii=False))
    return 0 if (killed == total and not invalid) else 1


if __name__ == "__main__":
    sys.exit(main())
