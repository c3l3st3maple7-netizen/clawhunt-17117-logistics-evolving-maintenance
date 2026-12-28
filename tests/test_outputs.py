"""Grading tests for Harbor task #17117 (物流调度 · 多轮需求演进的持续维护)."""
from __future__ import annotations

import ast
import dataclasses
import importlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

TASK_ROOT = Path(__file__).resolve().parents[1]
WORKDIR = Path(os.environ.get("HARBOR_WORKDIR", TASK_ROOT / "solution")).resolve()
if str(WORKDIR) not in sys.path:
    sys.path.insert(0, str(WORKDIR))

le: Any = importlib.import_module("app.logistics_evolution")

REQUIRED_FILES = (
    "task.yaml", "instruction.md", "milestones.json", "README.md", "pyproject.toml", "LICENSE",
    "starter/app/__init__.py", "starter/app/logistics_evolution.py",
    "solution/solve.sh", "solution/app/__init__.py", "solution/app/logistics_evolution.py",
    "tests/test_outputs.py", "scripts/run.sh", "scripts/validate_structure.py",
    "scripts/mutation_check.py", "scripts/run_milestones.py",
    "environment/README.md", "environment/requirements-dev.txt", "environment/check_env.py",
    "docs/SOURCES.md", "docs/PROVENANCE.md", "docs/audit_record.json", "docs/mutation_report.json",
    "docs/run-telemetry.jsonl", "docs/test-results.txt", "docs/dag.md",
    "docs/model-trial.md", "docs/anti-cheat-audit.md",
    ".github/workflows/ci.yml", ".gitignore",
)
TELEMETRY_FIELDS = ("milestone_id", "timestamp", "started_at", "finished_at",
                    "wait_ms", "tokens_in", "tokens_out", "agent_turns")
PUBLIC_SYMBOLS = (
    # constants
    "CURRENT_VERSION", "MAX_WEIGHT_V1", "MAX_WEIGHT_V2", "DEFAULT_CAPACITY", "MIN_CAPACITY",
    "MAX_CAPACITY", "PRIORITIES", "SLA_SECONDS", "BACKFILL_SLA",
    "STATUS_CREATED", "STATUS_ASSIGNED", "STATUS_IN_TRANSIT", "STATUS_DELIVERED",
    "ORDER_STATUSES", "ACTIVE_STATUSES",
    "FLAG_ZONE_STRICT", "FLAG_SLA_AUTO_REASSIGN", "FLAG_CAPACITY_GUARD",
    "ACTION_CREATE", "ACTION_ASSIGN", "ACTION_REASSIGN", "ACTION_REASSIGN_NONE",
    "ACTION_DELIVERED", "ACTION_DELIVERED_LATE",
    "INDEX_DISPATCH_LOG_ORDER", "INDEX_REASSIGN_EVENTS_ORDER", "INDEX_ORDERS_STATUS_SLA",
    # exceptions
    "EvolutionError", "UnknownVersion", "MigrationRegression", "SchemaNotReady", "InvalidWeight",
    "UnknownPriority", "DuplicateOrder", "DuplicateCourier", "UnknownOrder", "UnknownCourier",
    "InvalidCapacity", "ZoneMismatch", "CourierUnavailable", "CourierOverload", "OrderStateError",
    "FeatureUnavailable",
    # dataclass
    "ReassignResult", "from_courier", "to_courier",
    # functions
    "schema_version", "migrate", "init_db", "get_order", "get_courier", "list_couriers",
    "list_orders", "list_dispatch_log", "add_courier", "set_courier_active", "set_capacity",
    "create_order", "assign", "mark_delivered", "reassign_overdue", "order_history",
    "reassign_history", "compat_report",
    # tables, indexes, columns
    "schema_migrations", "couriers", "orders", "dispatch_log", "reassign_events", "feature_flags",
    "idx_dispatch_log_order", "idx_reassign_events_order", "idx_orders_status_sla",
    "version", "applied_at", "courier_id", "zone", "active", "capacity", "order_id", "weight_kg",
    "status", "created_at", "updated_at", "priority", "sla_deadline", "reassign_count", "round",
    "action", "detail", "flag", "enabled",
)
INSTRUCTION_PHRASES = (
    "Python 3.12", "HARBOR_WORKDIR", "SQLite", "sqlite3", "参数化", "幂等",
    "ORDER BY created_at ASC, order_id ASC", "ORDER BY sla_deadline ASC, order_id ASC",
    "ORDER BY courier_id ASC", "ORDER BY id ASC", "ORDER BY flag ASC",
    "SAVEPOINT", "ROLLBACK TO SAVEPOINT", "CREATE", "ASSIGN", "REASSIGN", "REASSIGN_NONE",
    "DELIVERED", "DELIVERED_LATE", "CREATED", "ASSIGNED", "IN_TRANSIT", "NaN", "Inf", "bool",
    "now == sla_deadline", "20.0", "30.0", "7200", "1800", "600",
    "UnknownVersion", "MigrationRegression",
)
FORBIDDEN_IMPORTS = {"socket", "urllib", "http", "requests", "httpx", "ftplib", "smtplib"}
NON_DETERMINISTIC_IMPORTS = {"time", "datetime", "random", "secrets", "uuid"}
FIXTURE_LITERALS = (
    "ord_a", "ord_b", "ord_c", "ord_d", "ord_e", "ord_f", "ord_legacy", "ord_v1", "ord_v2",
    "ord_heavy", "ord_bad", "ord_late", "ord_ok", "ord_tie", "ord_hold", "ord_idle",
    "ord_max_v1", "ord_boundary",
    "cour_a", "cour_b", "cour_c", "cour_d", "cour_off", "cour_bad", "cour_old",
    "zone_a", "zone_b", "zone_x",
)
GATE_RUN = os.environ.get("HARBOR_GATE_RUN") == "1"
BOOTSTRAP = os.environ.get("HARBOR_TELEMETRY_BOOTSTRAP") == "1"
MUTATION_RUN = os.environ.get("HARBOR_MUTATION_RUN") == "1"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("network is disabled for this Harbor task")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def _fresh(version: int = 4) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    le.migrate(conn, version, now=10.0)
    return conn


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


# -- package-level checks (AC1 / AC3 / AC4 / AC5 / AC6) ----------------------
def test_task_yaml_and_layout() -> None:
    meta = yaml.safe_load((TASK_ROOT / "task.yaml").read_text(encoding="utf-8"))
    assert meta["format"] == "harbor"
    assert str(meta["id"]) == "17117"
    for rel in REQUIRED_FILES:
        if (GATE_RUN or BOOTSTRAP) and rel in ("docs/test-results.txt", "docs/mutation_report.json",
                                               "docs/run-telemetry.jsonl"):
            continue
        assert (TASK_ROOT / rel).exists(), rel
    assert (os.stat(TASK_ROOT / "scripts" / "run.sh").st_mode & 0o777) == 0o755
    assert os.access(TASK_ROOT / "solution" / "solve.sh", os.X_OK)
    assert len((TASK_ROOT / "instruction.md").read_text(encoding="utf-8")) >= 300
    assert (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8").strip()


def test_milestones_dag() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in ms["milestones"]}
    assert len(nodes) >= 5
    assert {"M1", "M6"} <= set(nodes)
    for node in nodes.values():
        assert node["checkpoint"] and node["check"]
        assert all(dep in nodes for dep in node["depends_on"])
    derived_edges = {(dep, k) for k, v in nodes.items() for dep in v["depends_on"]}
    explicit_edges = {(e["from"], e["to"]) for e in ms["edges"]}
    assert explicit_edges == derived_edges, "edges must match depends_on"
    indeg = {k: len(v["depends_on"]) for k, v in nodes.items()}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    for k, v in nodes.items():
        for dep in v["depends_on"]:
            children[dep].append(k)
    stack = [k for k, d in indeg.items() if d == 0]
    visited = 0
    while stack:
        cur = stack.pop()
        visited += 1
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                stack.append(nxt)
    assert visited == len(nodes)
    fields = " ".join(ms["telemetry"]["fields"]).lower()
    for need in ("milestone_id", "timestamp", "started_at", "finished_at", "wait_ms", "token"):
        assert need in fields, need
    assert ms["telemetry"]["log_path"] == "docs/run-telemetry.jsonl"


def test_telemetry_records() -> None:
    if MUTATION_RUN:
        return
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    telemetry_path = TASK_ROOT / "docs" / "run-telemetry.jsonl"
    if (GATE_RUN or BOOTSTRAP) and not telemetry_path.exists():
        return
    lines = [json.loads(line) for line in telemetry_path.read_text(encoding="utf-8").splitlines()
             if line.strip()]
    ids = {m["id"] for m in ms["milestones"]}
    if not GATE_RUN and not BOOTSTRAP:
        assert len(lines) == len(ids)
        assert {row["milestone_id"] for row in lines} == ids
    for row in lines:
        for field in TELEMETRY_FIELDS:
            assert field in row, field
        for field in ("tokens_in", "tokens_out", "agent_turns"):
            assert isinstance(row[field], int) and row[field] >= 0
        assert isinstance(row["wait_ms"], int) and row["wait_ms"] >= 0
        assert datetime.fromisoformat(str(row["started_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["finished_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))
        assert isinstance(row.get("exit_code"), int)


def test_mutation_report() -> None:
    if MUTATION_RUN:
        return
    report = json.loads((TASK_ROOT / "docs" / "mutation_report.json").read_text(encoding="utf-8"))
    assert report["task_id"] == "17117"
    assert report["mutants"] >= 15
    assert report["killed"] == report["mutants"] and report["kill_rate"] == 1.0
    assert all(r["status"] == "killed" for r in report["results"])
    assert len({r["label"] for r in report["results"]}) == report["mutants"]
    assert all(r.get("description") and r.get("module") for r in report["results"])
    assert all(r.get("failed_tests") for r in report["results"])
    assert report.get("python", "").startswith("3.12")


def test_audit_record_schema() -> None:
    audit = json.loads((TASK_ROOT / "docs" / "audit_record.json").read_text(encoding="utf-8"))
    assert audit["task_id"] == "17117"
    trial = audit["model_trial"]
    assert trial["status"] == "completed"
    assert trial["result"] == "passed"
    assert trial["run_at"]
    assert trial["duration_sec"] > 0
    assert trial["tokens_in"] > 0 and trial["tokens_out"] > 0
    assert "passed" in trial["pytest"]
    assert trial.get("notes")
    anti = audit["anti_cheat"]
    assert anti["status"] == "passed"
    assert len(anti["checks"]) >= 5
    assert all(c["result"] == "pass" and c["method"] for c in anti["checks"])


def test_sources_license() -> None:
    text = (TASK_ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    for kw in ("原创", "AI 训练", "授权", "许可", "不含任何真实生产数据"):
        assert kw in text, kw
    lic = (TASK_ROOT / "LICENSE").read_text(encoding="utf-8")
    for kw in ("AI", "training", "evaluation", "modify", "redistribute"):
        assert kw.lower() in lic.lower(), kw
    prov = (TASK_ROOT / "docs" / "PROVENANCE.md").read_text(encoding="utf-8")
    assert "17117" in prov and "原创" in prov


def test_instruction_documents_public_api() -> None:
    text = (TASK_ROOT / "instruction.md").read_text(encoding="utf-8")
    assert len(text) >= 8000
    for sym in PUBLIC_SYMBOLS:
        assert sym in text, sym
    for phrase in INSTRUCTION_PHRASES:
        assert phrase in text, phrase


def test_environment_manifest() -> None:
    readme = (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8")
    req = (TASK_ROOT / "environment" / "requirements-dev.txt").read_text(encoding="utf-8")
    for kw in ("3.12", "无网络", "no network"):
        assert kw in readme, kw
    for pkg in ("pytest", "ruff", "mypy", "PyYAML"):
        assert pkg.lower() in req.lower(), pkg
    ci = (TASK_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/run.sh" in ci and "3.12" in ci and "run_milestones.py" in ci


def test_environment_self_check() -> None:
    proc = subprocess.run([sys.executable, "environment/check_env.py"], cwd=TASK_ROOT,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    info = json.loads(proc.stdout.strip().splitlines()[-1])
    assert info["ok"] is True
    assert info["python"].startswith("3.12")


def test_readme_documents_delivery() -> None:
    readme = (TASK_ROOT / "README.md").read_text(encoding="utf-8")
    assert "17117" in readme
    for n in range(1, 7):
        assert f"| {n} |" in readme, f"AC row {n} missing"
    assert "ALL GATES PASSED" in readme


def test_no_network_dependencies() -> None:
    modules = [p for p in (WORKDIR / "app").glob("*.py") if p.name != "__init__.py"]
    assert len(modules) >= 1
    for mod in modules:
        imports = _imports(mod)
        assert not imports & FORBIDDEN_IMPORTS, mod.name
        assert not imports & NON_DETERMINISTIC_IMPORTS, mod.name
        text = mod.read_text(encoding="utf-8")
        assert "HARBOR_WORKDIR" not in text, mod.name
        assert "import test" not in text, mod.name


def test_starter_is_stub() -> None:
    stub = (TASK_ROOT / "starter" / "app" / "logistics_evolution.py").read_text(encoding="utf-8")
    assert "NotImplementedError" in stub and len(stub) < 300
    for sym in ("def migrate", "def create_order", "def reassign_overdue", "class EvolutionError"):
        assert sym not in stub, sym


def test_test_results_artifact() -> None:
    if GATE_RUN or BOOTSTRAP or MUTATION_RUN:
        return
    text = (TASK_ROOT / "docs" / "test-results.txt").read_text(encoding="utf-8")
    assert "ALL GATES PASSED" in text
    assert "passed" in text
    assert "/workspace" not in text and "bounty-work" not in text
    assert "FAIL:" not in text


def test_reference_module_safety() -> None:
    path = TASK_ROOT / "solution" / "app" / "logistics_evolution.py"
    text = path.read_text(encoding="utf-8")
    for literal in FIXTURE_LITERALS:
        assert literal not in text, literal
    for marker in ("ghp_", "github_pat_", "AKIA", "-----BEGIN", "PRIVATE KEY"):
        assert marker not in text, marker
    assert "isinstance(value, bool)" in text
    assert "math.isfinite" in text
    assert "ROLLBACK TO SAVEPOINT" in text
    assert "schema_migrations" in text
    assert "?" in text
    for phrase in ("ORDER BY created_at ASC, order_id ASC", "ORDER BY sla_deadline ASC, order_id ASC",
                   "ORDER BY courier_id ASC", "ORDER BY id ASC", "ORDER BY flag ASC"):
        assert phrase in text, phrase
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute" and node.args
                and isinstance(node.args[0], ast.JoinedStr)):
            raise AssertionError("solution interpolates an f-string into SQL")


# -- constants, exceptions, dataclass ---------------------------------------
def test_public_constants_and_exception_hierarchy() -> None:
    assert le.CURRENT_VERSION == 4
    assert le.MAX_WEIGHT_V1 == 30.0
    assert le.MAX_WEIGHT_V2 == 20.0
    assert le.DEFAULT_CAPACITY == 3
    assert le.MIN_CAPACITY == 1
    assert le.MAX_CAPACITY == 10
    assert le.PRIORITIES == {"NORMAL": 0, "HIGH": 1, "VIP": 2}
    assert le.SLA_SECONDS == {"NORMAL": 7200.0, "HIGH": 1800.0, "VIP": 600.0}
    assert le.BACKFILL_SLA == 7200.0
    assert (le.STATUS_CREATED, le.STATUS_ASSIGNED, le.STATUS_IN_TRANSIT, le.STATUS_DELIVERED) == (
        "CREATED", "ASSIGNED", "IN_TRANSIT", "DELIVERED")
    assert tuple(le.ORDER_STATUSES) == ("CREATED", "ASSIGNED", "IN_TRANSIT", "DELIVERED")
    assert tuple(le.ACTIVE_STATUSES) == ("ASSIGNED", "IN_TRANSIT")
    assert (le.FLAG_ZONE_STRICT, le.FLAG_SLA_AUTO_REASSIGN, le.FLAG_CAPACITY_GUARD) == (
        "zone_strict", "sla_auto_reassign", "capacity_guard")
    assert (le.ACTION_CREATE, le.ACTION_ASSIGN, le.ACTION_REASSIGN, le.ACTION_REASSIGN_NONE,
            le.ACTION_DELIVERED, le.ACTION_DELIVERED_LATE) == (
        "CREATE", "ASSIGN", "REASSIGN", "REASSIGN_NONE", "DELIVERED", "DELIVERED_LATE")
    assert (le.INDEX_DISPATCH_LOG_ORDER, le.INDEX_REASSIGN_EVENTS_ORDER,
            le.INDEX_ORDERS_STATUS_SLA) == (
        "idx_dispatch_log_order", "idx_reassign_events_order", "idx_orders_status_sla")
    assert issubclass(le.EvolutionError, Exception)
    for exc in (le.UnknownVersion, le.MigrationRegression, le.SchemaNotReady, le.InvalidWeight,
                le.UnknownPriority, le.DuplicateOrder, le.DuplicateCourier, le.UnknownOrder,
                le.UnknownCourier, le.InvalidCapacity, le.ZoneMismatch, le.CourierUnavailable,
                le.CourierOverload, le.OrderStateError, le.FeatureUnavailable):
        assert issubclass(exc, le.EvolutionError)
    assert dataclasses.is_dataclass(le.ReassignResult)
    assert [f.name for f in dataclasses.fields(le.ReassignResult)] == [
        "order_id", "from_courier", "to_courier"]
    r = le.ReassignResult("ord_a", "cour_a", "cour_b")
    assert (r.order_id, r.from_courier, r.to_courier) == ("ord_a", "cour_a", "cour_b")
    assert r == le.ReassignResult("ord_a", "cour_a", "cour_b")
    assert hash(r) == hash(le.ReassignResult("ord_a", "cour_a", "cour_b"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.order_id = "ord_x"


def test_module_public_surface() -> None:
    for fn in ("schema_version", "migrate", "init_db", "get_order", "get_courier", "list_couriers",
               "list_orders", "list_dispatch_log", "add_courier", "set_courier_active",
               "set_capacity", "create_order", "assign", "mark_delivered", "reassign_overdue",
               "order_history", "reassign_history", "compat_report"):
        assert callable(getattr(le, fn)), fn


# -- schema / migration ------------------------------------------------------
def test_schema_version_none_and_schema_not_ready() -> None:
    conn = sqlite3.connect(":memory:")
    assert le.schema_version(conn) is None
    assert le.compat_report(conn) == {"schema_version": None, "flags": {}, "orders": 0}
    with pytest.raises(le.SchemaNotReady):
        le.create_order(conn, "ord_a", "zone_a", 1.0, 1.0)
    with pytest.raises(le.SchemaNotReady):
        le.add_courier(conn, "cour_a", "zone_a")
    with pytest.raises(le.SchemaNotReady):
        le.assign(conn, "ord_a", "cour_a", 1.0)
    with pytest.raises(le.SchemaNotReady):
        le.mark_delivered(conn, "ord_a", 1.0)
    with pytest.raises(le.SchemaNotReady):
        le.reassign_overdue(conn, 1.0)
    with pytest.raises(le.SchemaNotReady):
        le.get_order(conn, "ord_a")
    with pytest.raises(le.SchemaNotReady):
        le.get_courier(conn, "cour_a")
    with pytest.raises(le.SchemaNotReady):
        le.set_courier_active(conn, "cour_a", True)
    with pytest.raises(le.SchemaNotReady):
        le.set_capacity(conn, "cour_a", 3)
    with pytest.raises(le.SchemaNotReady):
        le.order_history(conn, "ord_a")
    with pytest.raises(le.SchemaNotReady):
        le.reassign_history(conn, "ord_a")
    with pytest.raises(le.SchemaNotReady):
        le.list_couriers(conn)
    with pytest.raises(le.SchemaNotReady):
        le.list_orders(conn)
    with pytest.raises(le.SchemaNotReady):
        le.list_dispatch_log(conn)
    assert le.schema_version(conn) is None


def test_init_db_idempotent_and_full_schema() -> None:
    conn = sqlite3.connect(":memory:")
    assert le.init_db(conn, now=5.0) == 4
    assert le.schema_version(conn) == 4
    le.add_courier(conn, "cour_a", "zone_a")
    assert le.init_db(conn, now=123.0) == 4
    assert le.migrate(conn, 4, now=99.0) == 4
    tables = _table_names(conn)
    assert {"schema_migrations", "couriers", "orders", "dispatch_log", "reassign_events",
            "feature_flags"} <= tables
    expected_columns = {
        "schema_migrations": ["version", "applied_at"],
        "couriers": ["courier_id", "zone", "active", "capacity"],
        "orders": ["order_id", "zone", "weight_kg", "status", "courier_id", "created_at",
                   "updated_at", "priority", "sla_deadline", "reassign_count"],
        "dispatch_log": ["id", "order_id", "round", "action", "at", "detail"],
        "reassign_events": ["id", "order_id", "from_courier", "to_courier", "at"],
        "feature_flags": ["flag", "enabled"],
    }
    for table, cols in expected_columns.items():
        assert _table_columns(conn, table) == cols, table
    indexes = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"idx_dispatch_log_order", "idx_reassign_events_order",
            "idx_orders_status_sla"} <= indexes
    rows = conn.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
    assert [(int(r[0]), float(r[1])) for r in rows] == [(1, 5.0), (2, 5.0), (3, 5.0), (4, 5.0)]
    assert le.get_courier(conn, "cour_a")["capacity"] == 3
    assert le.compat_report(conn)["orders"] == 0


def test_v1_schema_and_columns() -> None:
    conn = sqlite3.connect(":memory:")
    assert le.migrate(conn, 1, now=1.0) == 1
    assert _table_names(conn) - {"sqlite_sequence"} == {"schema_migrations", "couriers",
                                                        "orders", "dispatch_log"}
    assert _table_columns(conn, "couriers") == ["courier_id", "zone", "active"]
    assert _table_columns(conn, "orders") == ["order_id", "zone", "weight_kg", "status",
                                              "courier_id", "created_at", "updated_at"]
    assert _table_columns(conn, "dispatch_log") == ["id", "order_id", "round", "action", "at",
                                                    "detail"]
    assert le.compat_report(conn) == {"schema_version": 1, "flags": {}, "orders": 0}


def test_migrate_stepwise_schema_columns_and_flags() -> None:
    conn = sqlite3.connect(":memory:")
    le.migrate(conn, 1, now=1.0)
    le.migrate(conn, 2, now=2.0)
    assert _table_columns(conn, "orders") == ["order_id", "zone", "weight_kg", "status",
                                              "courier_id", "created_at", "updated_at", "priority",
                                              "sla_deadline"]
    assert le.compat_report(conn)["flags"] == {"zone_strict": True}
    assert conn.execute("SELECT flag, enabled FROM feature_flags ORDER BY flag").fetchall() == [
        ("zone_strict", 1)]
    le.migrate(conn, 3, now=3.0)
    assert _table_columns(conn, "orders")[-1] == "reassign_count"
    assert _table_columns(conn, "reassign_events") == ["id", "order_id", "from_courier",
                                                       "to_courier", "at"]
    assert le.compat_report(conn)["flags"] == {"sla_auto_reassign": True, "zone_strict": True}
    le.migrate(conn, 4, now=4.0)
    assert _table_columns(conn, "couriers") == ["courier_id", "zone", "active", "capacity"]
    assert list(le.compat_report(conn)["flags"]) == ["capacity_guard", "sla_auto_reassign",
                                                     "zone_strict"]
    assert all(le.compat_report(conn)["flags"].values())
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 4


def test_migrate_applied_at_versions_and_noop() -> None:
    conn = sqlite3.connect(":memory:")
    assert le.migrate(conn, 4, now=100.0) == 4
    rows = conn.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
    assert [(int(r[0]), float(r[1])) for r in rows] == [(1, 100.0), (2, 100.0), (3, 100.0),
                                                        (4, 100.0)]
    assert le.migrate(conn, 4, now=200.0) == 4
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 4
    assert conn.execute("SELECT applied_at FROM schema_migrations WHERE version = 1").fetchone()[0] == 100.0


def test_migrate_regression_and_unknown_version() -> None:
    conn = sqlite3.connect(":memory:")
    assert le.migrate(conn, 3, now=1.0) == 3
    with pytest.raises(le.MigrationRegression):
        le.migrate(conn, 2, now=2.0)
    assert le.schema_version(conn) == 3
    with pytest.raises(le.MigrationRegression):
        le.migrate(conn, 1, now=2.0)
    for bad in (0, 5, -1, 99, True, False, 4.0, "4", None):
        with pytest.raises(le.UnknownVersion):
            le.migrate(conn, bad, now=2.0)
    assert le.schema_version(conn) == 3
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 3


def test_migrate_argument_validation_and_unknown_current() -> None:
    conn = sqlite3.connect(":memory:")
    for bad in (float("nan"), float("inf"), float("-inf"), True, "0"):
        with pytest.raises(ValueError):
            le.migrate(conn, 2, now=bad)
    assert le.schema_version(conn) is None
    le.migrate(conn, 2, now=1.0)
    conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (7, 2.0)")
    conn.commit()
    assert le.schema_version(conn) == 7
    with pytest.raises(le.UnknownVersion):
        le.migrate(conn, 4, now=3.0)
    with pytest.raises(le.UnknownVersion):
        le.get_order(conn, "ord_a")
    with pytest.raises(le.UnknownVersion):
        le.list_orders(conn)
    with pytest.raises(le.UnknownVersion):
        le.add_courier(conn, "cour_a", "zone_a")
    conn2 = sqlite3.connect(":memory:")
    le.migrate(conn2, 1, now=1.0)
    conn2.execute("UPDATE schema_migrations SET version = 0")
    conn2.commit()
    assert le.schema_version(conn2) == 0
    with pytest.raises(le.UnknownVersion):
        le.migrate(conn2, 2, now=2.0)


def test_migrate_atomic_step_rollback() -> None:
    conn = sqlite3.connect(":memory:")
    le.migrate(conn, 1, now=1.0)
    le.add_courier(conn, "cour_a", "zone_a")
    le.create_order(conn, "ord_a", "zone_a", 10.0, 100.0)
    conn.execute("CREATE TABLE feature_flags(flag TEXT PRIMARY KEY, enabled INTEGER NOT NULL)")
    conn.commit()
    with pytest.raises(sqlite3.OperationalError):
        le.migrate(conn, 2, now=2.0)
    assert le.schema_version(conn) == 1
    order_cols = _table_columns(conn, "orders")
    assert "priority" not in order_cols and "sla_deadline" not in order_cols
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 1
    assert le.get_order(conn, "ord_a")["priority"] is None
    conn.execute("DROP TABLE feature_flags")
    conn.commit()
    assert le.migrate(conn, 2, now=3.0) == 2
    legacy = le.get_order(conn, "ord_a")
    assert legacy["priority"] == "NORMAL" and legacy["sla_deadline"] == 7300.0


def test_v1_weight_limit_and_v2_legacy_backfill() -> None:
    conn = sqlite3.connect(":memory:")
    le.migrate(conn, 1, now=10.0)
    le.add_courier(conn, "cour_a", "zone_a")
    assert le.create_order(conn, "ord_legacy", "zone_a", 25.0, 1000.0)["sla_deadline"] is None
    assert le.create_order(conn, "ord_max_v1", "zone_a", 30.0, 1000.0)["weight_kg"] == 30.0
    with pytest.raises(le.InvalidWeight):
        le.create_order(conn, "ord_bad", "zone_a", 30.01, 1000.0)
    le.assign(conn, "ord_legacy", "cour_a", 1100.0)
    le.migrate(conn, 2, now=20.0)
    legacy = le.get_order(conn, "ord_legacy")
    assert legacy["weight_kg"] == 25.0
    assert legacy["priority"] == "NORMAL"
    assert legacy["sla_deadline"] == 8200.0
    assert legacy["status"] == "ASSIGNED" and legacy["courier_id"] == "cour_a"
    assert le.get_order(conn, "ord_max_v1")["sla_deadline"] == 8200.0
    with pytest.raises(le.InvalidWeight):
        le.create_order(conn, "ord_heavy", "zone_a", 25.0, 2000.0)
    boundary = le.create_order(conn, "ord_boundary", "zone_a", 20.0, 2000.0)
    assert boundary["weight_kg"] == 20.0 and boundary["sla_deadline"] == 9200.0
    with pytest.raises(le.InvalidWeight):
        le.create_order(conn, "ord_over", "zone_a", 20.01, 2000.0)
    assert le.mark_delivered(conn, "ord_legacy", 8201.0) is True
    assert le.order_history(conn, "ord_legacy") == [(1, "CREATE"), (1, "ASSIGN"),
                                                    (2, "DELIVERED_LATE")]


def test_v4_migration_backfills_capacity_default() -> None:
    conn = sqlite3.connect(":memory:")
    le.migrate(conn, 3, now=1.0)
    le.add_courier(conn, "cour_old", "zone_a", capacity=5)
    assert le.get_courier(conn, "cour_old")["capacity"] is None
    le.migrate(conn, 4, now=2.0)
    assert le.get_courier(conn, "cour_old")["capacity"] == 3


# -- order / courier validation ---------------------------------------------
def test_create_order_validation_errors() -> None:
    conn = _fresh()
    for bad in (0.0, -1.0, 20.01, float("nan"), float("inf"), float("-inf"), True, False, "5",
                None):
        with pytest.raises(le.InvalidWeight):
            le.create_order(conn, "ord_bad", "zone_a", bad, 1.0)
    for badp in ("URGENT", "normal", "", 1, None, ["VIP"], True):
        with pytest.raises(le.UnknownPriority):
            le.create_order(conn, "ord_bad", "zone_a", 1.0, 1.0, priority=badp)
    for badt in (float("nan"), float("inf"), True, "1", None):
        with pytest.raises(ValueError):
            le.create_order(conn, "ord_bad", "zone_a", 1.0, badt)
    for badid in ("", "   ", 5, None):
        with pytest.raises(ValueError):
            le.create_order(conn, badid, "zone_a", 1.0, 1.0)
    for badzone in ("", "  ", 5, None):
        with pytest.raises(ValueError):
            le.create_order(conn, "ord_bad", badzone, 1.0, 1.0)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM dispatch_log").fetchone()[0] == 0
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1.0)
    with pytest.raises(le.DuplicateOrder):
        le.create_order(conn, "ord_a", "zone_a", 1.0, 2.0)
    assert conn.execute("SELECT COUNT(*) FROM dispatch_log").fetchone()[0] == 1


def test_create_order_detail_and_float_weight() -> None:
    conn = _fresh()
    o = le.create_order(conn, "ord_a", "zone_a", 20, 1000)
    assert o["weight_kg"] == 20.0 and isinstance(o["weight_kg"], float)
    assert o["created_at"] == 1000.0 and o["updated_at"] == 1000.0
    le.create_order(conn, "ord_b", "zone_a", 0.5, 1000.5)
    log = le.list_dispatch_log(conn)
    assert [row["detail"] for row in log] == ["weight=20.0", "weight=0.5"]
    assert [row["action"] for row in log] == ["CREATE", "CREATE"]
    assert [row["round"] for row in log] == [4, 4]
    assert [row["id"] for row in log] == [1, 2]
    assert log[0]["at"] == 1000.0 and log[1]["at"] == 1000.5


def test_courier_validation_and_capacity_bounds() -> None:
    conn = _fresh()
    c = le.add_courier(conn, "cour_a", "zone_a")
    assert c == {"courier_id": "cour_a", "zone": "zone_a", "active": 1, "capacity": 3}
    assert le.add_courier(conn, "cour_b", "zone_a", capacity=1)["capacity"] == 1
    assert le.add_courier(conn, "cour_c", "zone_b", capacity=10)["capacity"] == 10
    with pytest.raises(le.DuplicateCourier):
        le.add_courier(conn, "cour_a", "zone_a")
    for bad in (0, 11, -1, True, False, 1.5, "3"):
        with pytest.raises(le.InvalidCapacity):
            le.add_courier(conn, "cour_bad", "zone_a", capacity=bad)
    for bad_id in ("", "  ", 5, None):
        with pytest.raises(ValueError):
            le.add_courier(conn, bad_id, "zone_a")
    for bad_zone in ("", " ", 5, None):
        with pytest.raises(ValueError):
            le.add_courier(conn, "cour_bad", bad_zone)
    assert conn.execute("SELECT COUNT(*) FROM couriers WHERE courier_id = 'cour_bad'").fetchone()[0] == 0
    conn3 = _fresh(3)
    assert le.add_courier(conn3, "cour_a", "zone_a", capacity=5)["capacity"] is None
    with pytest.raises(le.InvalidCapacity):
        le.add_courier(conn3, "cour_b", "zone_a", capacity=99)
    assert "capacity" not in _table_columns(conn3, "couriers")


def test_set_courier_active_and_set_capacity_validation() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a")
    le.set_courier_active(conn, "cour_a", False)
    assert le.get_courier(conn, "cour_a")["active"] == 0
    le.set_courier_active(conn, "cour_a", True)
    assert le.get_courier(conn, "cour_a")["active"] == 1
    le.set_courier_active(conn, "cour_a", 0)
    assert le.get_courier(conn, "cour_a")["active"] == 0
    le.set_courier_active(conn, "cour_a", 1)
    assert le.get_courier(conn, "cour_a")["active"] == 1
    for bad in (2, -1, "1", 1.0, None, "yes"):
        with pytest.raises(ValueError):
            le.set_courier_active(conn, "cour_a", bad)
    with pytest.raises(le.UnknownCourier):
        le.set_courier_active(conn, "cour_x", True)
    with pytest.raises(ValueError):
        le.set_courier_active(conn, "", True)
    le.set_capacity(conn, "cour_a", 10)
    assert le.get_courier(conn, "cour_a")["capacity"] == 10
    for bad in (0, 11, -1, True, False, 2.0, "2"):
        with pytest.raises(le.InvalidCapacity):
            le.set_capacity(conn, "cour_a", bad)
    with pytest.raises(le.UnknownCourier):
        le.set_capacity(conn, "cour_x", 3)
    conn3 = _fresh(3)
    le.add_courier(conn3, "cour_a", "zone_a")
    with pytest.raises(le.FeatureUnavailable):
        le.set_capacity(conn3, "cour_a", 2)


def test_get_unknown_raises() -> None:
    conn = _fresh()
    with pytest.raises(le.UnknownOrder):
        le.get_order(conn, "ord_x")
    with pytest.raises(le.UnknownCourier):
        le.get_courier(conn, "cour_x")
    with pytest.raises(ValueError):
        le.get_order(conn, "  ")
    with pytest.raises(ValueError):
        le.get_order(conn, "")
    with pytest.raises(ValueError):
        le.get_courier(conn, 7)


def test_priority_sla_values() -> None:
    conn = _fresh()
    vip = le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    high = le.create_order(conn, "ord_b", "zone_a", 1.0, 1000.0, priority="HIGH")
    normal = le.create_order(conn, "ord_c", "zone_a", 1.0, 1000.0)
    assert vip["sla_deadline"] == 1600.0 and vip["priority"] == "VIP"
    assert high["sla_deadline"] == 2800.0 and high["priority"] == "HIGH"
    assert normal["sla_deadline"] == 8200.0 and normal["priority"] == "NORMAL"


# -- assign ------------------------------------------------------------------
def test_assign_zone_only_from_v2() -> None:
    conn: sqlite3.Connection = sqlite3.connect(":memory:")
    le.migrate(conn, 1, now=10.0)
    le.add_courier(conn, "cour_a", "zone_a")
    le.create_order(conn, "ord_v1", "zone_b", 1.0, 1.0)
    assert le.assign(conn, "ord_v1", "cour_a", 5.0)["status"] == "ASSIGNED"
    le.migrate(conn, 2, now=20.0)
    le.create_order(conn, "ord_v2", "zone_b", 1.0, 30.0)
    with pytest.raises(le.ZoneMismatch):
        le.assign(conn, "ord_v2", "cour_a", 40.0)
    le.add_courier(conn, "cour_b", "zone_b")
    assert le.assign(conn, "ord_v2", "cour_b", 40.0)["courier_id"] == "cour_b"


def test_assign_error_precedence() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=1)
    le.add_courier(conn, "cour_b", "zone_b")
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1.0)
    le.create_order(conn, "ord_b", "zone_b", 1.0, 1.0)
    le.create_order(conn, "ord_c", "zone_a", 1.0, 1.0)
    with pytest.raises(le.UnknownOrder):
        le.assign(conn, "ord_x", "cour_x", 2.0)
    with pytest.raises(le.UnknownCourier):
        le.assign(conn, "ord_a", "cour_x", 2.0)
    with pytest.raises(ValueError):
        le.assign(conn, "ord_a", "cour_a", float("nan"))
    with pytest.raises(ValueError):
        le.assign(conn, "", "cour_a", 2.0)
    with pytest.raises(ValueError):
        le.assign(conn, "ord_a", " ", 2.0)
    le.set_courier_active(conn, "cour_b", False)
    with pytest.raises(le.CourierUnavailable):
        le.assign(conn, "ord_a", "cour_b", 2.0)
    le.set_courier_active(conn, "cour_b", True)
    le.assign(conn, "ord_a", "cour_a", 2.0)
    with pytest.raises(le.OrderStateError):
        le.assign(conn, "ord_a", "cour_b", 3.0)
    with pytest.raises(le.ZoneMismatch):
        le.assign(conn, "ord_b", "cour_a", 4.0)
    with pytest.raises(le.CourierOverload):
        le.assign(conn, "ord_c", "cour_a", 5.0)
    assert le.get_order(conn, "ord_c")["status"] == "CREATED"


def test_assign_state_and_log() -> None:
    conn = _fresh()
    le.create_order(conn, "ord_a", "zone_a", 2.0, 1000.0)
    le.add_courier(conn, "cour_a", "zone_a")
    assigned = le.assign(conn, "ord_a", "cour_a", 1500.0)
    assert assigned["status"] == "ASSIGNED"
    assert assigned["courier_id"] == "cour_a"
    assert assigned["updated_at"] == 1500.0
    assert le.order_history(conn, "ord_a") == [(4, "CREATE"), (4, "ASSIGN")]
    log = le.list_dispatch_log(conn, "ord_a")
    assert log[1]["action"] == "ASSIGN"
    assert log[1]["detail"] == "courier=cour_a"
    assert log[1]["at"] == 1500.0 and log[1]["round"] == 4
    conn1 = _fresh(1)
    le.create_order(conn1, "ord_v1", "zone_a", 5.0, 100.0)
    le.add_courier(conn1, "cour_a", "zone_a")
    le.assign(conn1, "ord_v1", "cour_a", 200.0)
    assert le.order_history(conn1, "ord_v1") == [(1, "CREATE"), (1, "ASSIGN")]
    assert le.list_dispatch_log(conn1, "ord_v1")[0]["detail"] == "weight=5.0"


def test_capacity_guard_only_at_v4() -> None:
    conn3 = _fresh(3)
    le.add_courier(conn3, "cour_a", "zone_a", capacity=1)
    le.create_order(conn3, "ord_a", "zone_a", 1.0, 1.0)
    le.create_order(conn3, "ord_b", "zone_a", 1.0, 1.0)
    le.assign(conn3, "ord_a", "cour_a", 2.0)
    assert le.assign(conn3, "ord_b", "cour_a", 3.0)["courier_id"] == "cour_a"

    conn = _fresh(4)
    le.add_courier(conn, "cour_a", "zone_a", capacity=1)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1.0)
    le.create_order(conn, "ord_b", "zone_a", 1.0, 1.0)
    le.assign(conn, "ord_a", "cour_a", 2.0)
    with pytest.raises(le.CourierOverload):
        le.assign(conn, "ord_b", "cour_a", 3.0)
    assert le.get_order(conn, "ord_b")["status"] == "CREATED"
    assert le.order_history(conn, "ord_b") == [(4, "CREATE")]
    le.set_capacity(conn, "cour_a", 2)
    assert le.assign(conn, "ord_b", "cour_a", 3.0)["status"] == "ASSIGNED"


def test_capacity_counts_in_transit_and_frees_on_delivery() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=1)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1.0)
    le.create_order(conn, "ord_b", "zone_a", 1.0, 1.0)
    le.assign(conn, "ord_a", "cour_a", 2.0)
    conn.execute("UPDATE orders SET status = 'IN_TRANSIT' WHERE order_id = 'ord_a'")
    conn.commit()
    with pytest.raises(le.CourierOverload):
        le.assign(conn, "ord_b", "cour_a", 3.0)
    assert le.mark_delivered(conn, "ord_a", 4.0) is False
    assert le.order_history(conn, "ord_a")[-1] == (4, "DELIVERED")
    assert le.assign(conn, "ord_b", "cour_a", 5.0)["status"] == "ASSIGNED"


# -- mark_delivered ----------------------------------------------------------
def test_mark_delivered_late_boundary() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.create_order(conn, "ord_ok", "zone_a", 1.0, 1000.0)
    le.assign(conn, "ord_ok", "cour_a", 1100.0)
    assert le.mark_delivered(conn, "ord_ok", 8200.0) is False
    assert le.get_order(conn, "ord_ok")["status"] == "DELIVERED"
    assert le.order_history(conn, "ord_ok")[-1] == (4, "DELIVERED")
    assert le.list_dispatch_log(conn, "ord_ok")[-1]["detail"] == ""
    le.create_order(conn, "ord_late", "zone_a", 1.0, 1000.0)
    le.assign(conn, "ord_late", "cour_a", 1100.0)
    assert le.mark_delivered(conn, "ord_late", 8200.5) is True
    assert le.order_history(conn, "ord_late")[-1] == (4, "DELIVERED_LATE")
    log = le.list_dispatch_log(conn, "ord_late")[-1]
    assert log["action"] == "DELIVERED_LATE"
    assert log["detail"] == "late_by=0.5"
    assert log["at"] == 8200.5
    assert le.get_order(conn, "ord_late")["courier_id"] == "cour_a"
    le.create_order(conn, "ord_created", "zone_a", 1.0, 1000.0)
    with pytest.raises(le.OrderStateError):
        le.mark_delivered(conn, "ord_created", 2000.0)
    with pytest.raises(le.OrderStateError):
        le.mark_delivered(conn, "ord_ok", 9000.0)
    with pytest.raises(le.UnknownOrder):
        le.mark_delivered(conn, "ord_x", 9000.0)
    with pytest.raises(ValueError):
        le.mark_delivered(conn, "ord_ok", float("inf"))
    with pytest.raises(ValueError):
        le.mark_delivered(conn, " ", 1.0)


def test_mark_delivered_v1_always_on_time() -> None:
    conn = _fresh(1)
    le.add_courier(conn, "cour_a", "zone_a")
    le.create_order(conn, "ord_a", "zone_a", 5.0, 1000.0)
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    assert le.mark_delivered(conn, "ord_a", 999999.0) is False
    assert le.order_history(conn, "ord_a") == [(1, "CREATE"), (1, "ASSIGN"), (1, "DELIVERED")]


# -- reassign_overdue --------------------------------------------------------
def test_reassign_requires_v3() -> None:
    conn = _fresh(2)
    with pytest.raises(le.FeatureUnavailable):
        le.reassign_overdue(conn, 1000.0)
    conn1 = _fresh(1)
    with pytest.raises(le.FeatureUnavailable):
        le.reassign_overdue(conn1, 1000.0)
    conn4 = _fresh(4)
    with pytest.raises(ValueError):
        le.reassign_overdue(conn4, float("nan"))


def test_reassign_history_requires_v3() -> None:
    conn = _fresh(2)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1.0)
    with pytest.raises(le.FeatureUnavailable):
        le.reassign_history(conn, "ord_a")
    conn1 = _fresh(1)
    le.create_order(conn1, "ord_a", "zone_a", 1.0, 1.0)
    with pytest.raises(le.FeatureUnavailable):
        le.reassign_history(conn1, "ord_a")
    conn4 = _fresh(4)
    with pytest.raises(le.UnknownOrder):
        le.reassign_history(conn4, "ord_x")
    with pytest.raises(ValueError):
        le.reassign_history(conn4, "")


def test_reassign_overdue_equal_not_overdue() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.add_courier(conn, "cour_b", "zone_a", capacity=5)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    assert le.reassign_overdue(conn, 1600.0) == []
    got = le.reassign_overdue(conn, 1600.01)
    assert [(r.order_id, r.from_courier, r.to_courier) for r in got] == [
        ("ord_a", "cour_a", "cour_b")]
    assert le.get_order(conn, "ord_a")["sla_deadline"] == 1600.0


def test_reassign_overdue_works_on_v3_without_capacity_column() -> None:
    conn = _fresh(3)
    le.add_courier(conn, "cour_a", "zone_a")
    le.add_courier(conn, "cour_b", "zone_a")
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    got = le.reassign_overdue(conn, 1600.01)
    assert [(r.order_id, r.from_courier, r.to_courier) for r in got] == [
        ("ord_a", "cour_a", "cour_b")]
    assert le.get_order(conn, "ord_a")["courier_id"] == "cour_b"
    assert le.reassign_history(conn, "ord_a") == [("cour_a", "cour_b", 1600.01)]
    assert le.order_history(conn, "ord_a") == [(3, "CREATE"), (3, "ASSIGN"), (3, "REASSIGN")]
    assert le.get_order(conn, "ord_a")["reassign_count"] == 1


def test_reassign_overdue_picks_least_loaded_and_tiebreak() -> None:
    conn = _fresh()
    for cid in ("cour_a", "cour_b", "cour_c"):
        le.add_courier(conn, cid, "zone_a", capacity=5)
    for oid in ("ord_a", "ord_b", "ord_c"):
        le.create_order(conn, oid, "zone_a", 1.0, 1000.0, priority="VIP")
        le.assign(conn, oid, "cour_a", 1100.0)
    le.create_order(conn, "ord_idle", "zone_a", 1.0, 2000.0)
    le.assign(conn, "ord_idle", "cour_b", 2100.0)
    got = le.reassign_overdue(conn, 2000.0)
    assert [(r.order_id, r.from_courier, r.to_courier) for r in got] == [
        ("ord_a", "cour_a", "cour_c"),
        ("ord_b", "cour_a", "cour_b"),
        ("ord_c", "cour_a", "cour_c"),
    ]
    assert le.get_order(conn, "ord_a")["reassign_count"] == 1
    assert le.get_order(conn, "ord_a")["courier_id"] == "cour_c"
    assert le.get_order(conn, "ord_a")["updated_at"] == 2000.0
    assert le.reassign_history(conn, "ord_a") == [("cour_a", "cour_c", 2000.0)]
    assert le.order_history(conn, "ord_a") == [(4, "CREATE"), (4, "ASSIGN"), (4, "REASSIGN")]
    assert le.list_dispatch_log(conn, "ord_a")[-1]["detail"] == "cour_a->cour_c"

    conn2 = _fresh()
    for cid in ("cour_c", "cour_b", "cour_a"):
        le.add_courier(conn2, cid, "zone_a", capacity=5)
    le.create_order(conn2, "ord_tie", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn2, "ord_tie", "cour_a", 1100.0)
    assert le.reassign_overdue(conn2, 1600.01) == [
        le.ReassignResult("ord_tie", "cour_a", "cour_b")]


def test_reassign_overdue_capacity_skip() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.add_courier(conn, "cour_b", "zone_a", capacity=1)
    le.add_courier(conn, "cour_c", "zone_b", capacity=5)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.create_order(conn, "ord_b", "zone_a", 1.0, 1000.0, priority="VIP")
    le.create_order(conn, "ord_hold", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    le.assign(conn, "ord_b", "cour_a", 1100.0)
    le.assign(conn, "ord_hold", "cour_b", 1100.0)
    got = le.reassign_overdue(conn, 5000.0)
    assert got == [le.ReassignResult("ord_hold", "cour_b", "cour_a")]
    assert le.get_order(conn, "ord_a")["courier_id"] == "cour_a"
    assert le.order_history(conn, "ord_a")[-1] == (4, "REASSIGN_NONE")
    assert le.reassign_history(conn, "ord_hold") == [("cour_b", "cour_a", 5000.0)]


def test_reassign_overdue_none_available() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    assert le.reassign_overdue(conn, 5000.0) == []
    assert le.reassign_history(conn, "ord_a") == []
    order = le.get_order(conn, "ord_a")
    assert order["courier_id"] == "cour_a" and order["reassign_count"] == 0
    assert order["updated_at"] == 1100.0
    assert le.order_history(conn, "ord_a") == [(4, "CREATE"), (4, "ASSIGN"), (4, "REASSIGN_NONE")]
    log = le.list_dispatch_log(conn, "ord_a")[-1]
    assert log["action"] == "REASSIGN_NONE" and log["detail"] == "current=cour_a"
    # an inactive courier is never a candidate
    conn2 = _fresh()
    le.add_courier(conn2, "cour_a", "zone_a", capacity=5)
    le.add_courier(conn2, "cour_b", "zone_a", capacity=5)
    le.create_order(conn2, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn2, "ord_a", "cour_a", 1100.0)
    le.set_courier_active(conn2, "cour_b", False)
    assert le.reassign_overdue(conn2, 2000.0) == []


def test_reassign_overdue_order_and_excludes_current() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.add_courier(conn, "cour_b", "zone_a", capacity=5)
    le.create_order(conn, "ord_z", "zone_a", 1.0, 1000.0, priority="HIGH")
    le.create_order(conn, "ord_b", "zone_a", 1.0, 1000.0, priority="HIGH")
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1500.0, priority="VIP")
    le.assign(conn, "ord_z", "cour_a", 1600.0)
    le.assign(conn, "ord_b", "cour_a", 1600.0)
    le.assign(conn, "ord_a", "cour_a", 1600.0)
    got = le.reassign_overdue(conn, 3000.0)
    assert [r.order_id for r in got] == ["ord_a", "ord_b", "ord_z"]
    assert all(r.to_courier == "cour_b" for r in got)
    # current courier is excluded even when idle: every order at cour_b is overdue again
    le.add_courier(conn, "cour_c", "zone_a", capacity=5)
    got2 = le.reassign_overdue(conn, 9000.0)
    assert [(r.order_id, r.from_courier, r.to_courier) for r in got2] == [
        ("ord_a", "cour_b", "cour_a"),
        ("ord_b", "cour_b", "cour_c"),
        ("ord_z", "cour_b", "cour_a"),
    ]
    assert all(r.to_courier != "cour_b" for r in got2)


def test_reassign_overdue_batch_rollback() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.add_courier(conn, "cour_b", "zone_a", capacity=5)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.create_order(conn, "ord_b", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    le.assign(conn, "ord_b", "cour_a", 1100.0)
    conn.execute(
        "CREATE TRIGGER fail_reassign BEFORE INSERT ON reassign_events "
        "WHEN NEW.order_id = 'ord_b' BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        le.reassign_overdue(conn, 5000.0)
    assert le.get_order(conn, "ord_a")["courier_id"] == "cour_a"
    assert le.get_order(conn, "ord_a")["reassign_count"] == 0
    assert le.get_order(conn, "ord_b")["reassign_count"] == 0
    assert le.get_order(conn, "ord_b")["courier_id"] == "cour_a"
    assert conn.execute("SELECT COUNT(*) FROM reassign_events").fetchone()[0] == 0
    assert le.order_history(conn, "ord_a") == [(4, "CREATE"), (4, "ASSIGN")]
    assert le.order_history(conn, "ord_b") == [(4, "CREATE"), (4, "ASSIGN")]
    conn.execute("DROP TRIGGER fail_reassign")
    conn.commit()
    assert len(le.reassign_overdue(conn, 5000.0)) == 2


def test_reassign_overdue_inactive_current_courier_and_upgrade_rounds() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.add_courier(conn, "cour_b", "zone_a", capacity=5)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    le.set_courier_active(conn, "cour_a", False)
    assert le.reassign_overdue(conn, 2000.0) == [
        le.ReassignResult("ord_a", "cour_a", "cour_b")]

    conn2: sqlite3.Connection = sqlite3.connect(":memory:")
    le.migrate(conn2, 2, now=1.0)
    le.add_courier(conn2, "cour_a", "zone_a")
    le.add_courier(conn2, "cour_b", "zone_a")
    le.create_order(conn2, "ord_a", "zone_a", 15.0, 1000.0, priority="VIP")
    le.assign(conn2, "ord_a", "cour_a", 1100.0)
    le.migrate(conn2, 3, now=2.0)
    assert le.reassign_overdue(conn2, 1600.01) == [
        le.ReassignResult("ord_a", "cour_a", "cour_b")]
    assert le.order_history(conn2, "ord_a") == [(2, "CREATE"), (2, "ASSIGN"), (3, "REASSIGN")]
    assert le.get_order(conn2, "ord_a")["reassign_count"] == 1
    assert le.get_order(conn2, "ord_a")["sla_deadline"] == 1600.0
    le.migrate(conn2, 4, now=3.0)
    assert le.get_order(conn2, "ord_a")["reassign_count"] == 1
    assert le.get_courier(conn2, "cour_b")["capacity"] == 3


def test_histories_preserve_order_across_multiple_reassigns() -> None:
    conn = _fresh()
    for cid in ("cour_a", "cour_b", "cour_c"):
        le.add_courier(conn, cid, "zone_a", capacity=5)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    assert le.reassign_overdue(conn, 1600.01) == [
        le.ReassignResult("ord_a", "cour_a", "cour_b")]
    assert le.reassign_overdue(conn, 1600.02) == [
        le.ReassignResult("ord_a", "cour_b", "cour_a")]
    assert le.reassign_history(conn, "ord_a") == [
        ("cour_a", "cour_b", 1600.01), ("cour_b", "cour_a", 1600.02)]
    assert le.get_order(conn, "ord_a")["reassign_count"] == 2
    assert le.order_history(conn, "ord_a") == [
        (4, "CREATE"), (4, "ASSIGN"), (4, "REASSIGN"), (4, "REASSIGN")]


# -- write rollback ----------------------------------------------------------
def test_create_order_rollback_on_log_failure() -> None:
    conn = _fresh()
    conn.execute("CREATE TRIGGER fail_log BEFORE INSERT ON dispatch_log "
                 "BEGIN SELECT RAISE(ABORT, 'log boom'); END")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM dispatch_log").fetchone()[0] == 0
    conn.execute("DROP TRIGGER fail_log")
    conn.commit()
    assert le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0)["status"] == "CREATED"
    assert len(le.order_history(conn, "ord_a")) == 1


def test_assign_rollback_on_log_failure() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a")
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0)
    conn.execute("CREATE TRIGGER fail_log BEFORE INSERT ON dispatch_log "
                 "WHEN NEW.action = 'ASSIGN' BEGIN SELECT RAISE(ABORT, 'log boom'); END")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        le.assign(conn, "ord_a", "cour_a", 1500.0)
    order = le.get_order(conn, "ord_a")
    assert order["status"] == "CREATED" and order["courier_id"] is None
    assert order["updated_at"] == 1000.0
    assert le.order_history(conn, "ord_a") == [(4, "CREATE")]
    conn.execute("DROP TRIGGER fail_log")
    conn.commit()
    assert le.assign(conn, "ord_a", "cour_a", 1500.0)["status"] == "ASSIGNED"


def test_mark_delivered_rollback_on_log_failure() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a")
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0)
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    conn.execute("CREATE TRIGGER fail_log BEFORE INSERT ON dispatch_log "
                 "WHEN NEW.action IN ('DELIVERED', 'DELIVERED_LATE') "
                 "BEGIN SELECT RAISE(ABORT, 'log boom'); END")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        le.mark_delivered(conn, "ord_a", 2000.0)
    order = le.get_order(conn, "ord_a")
    assert order["status"] == "ASSIGNED" and order["updated_at"] == 1100.0
    assert le.order_history(conn, "ord_a") == [(4, "CREATE"), (4, "ASSIGN")]


# -- history / lists / report ------------------------------------------------
def test_order_history_and_unknown_order() -> None:
    conn = _fresh(1)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0)
    assert le.order_history(conn, "ord_a") == [(1, "CREATE")]
    with pytest.raises(le.UnknownOrder):
        le.order_history(conn, "ord_x")
    with pytest.raises(ValueError):
        le.order_history(conn, " ")
    conn4 = _fresh(4)
    with pytest.raises(le.UnknownOrder):
        le.order_history(conn4, "ord_x")


def test_dispatch_log_order_filter_and_shape() -> None:
    conn = _fresh()
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.add_courier(conn, "cour_b", "zone_a", capacity=5)
    le.create_order(conn, "ord_b", "zone_a", 1.0, 1000.0, priority="VIP")
    le.create_order(conn, "ord_a", "zone_a", 2.0, 1000.0, priority="VIP")
    le.assign(conn, "ord_b", "cour_a", 1100.0)
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    le.reassign_overdue(conn, 1700.0)
    full = le.list_dispatch_log(conn)
    assert [r["id"] for r in full] == list(range(1, len(full) + 1))
    assert [r["action"] for r in full] == ["CREATE", "CREATE", "ASSIGN", "ASSIGN",
                                           "REASSIGN", "REASSIGN"]
    only_b = le.list_dispatch_log(conn, "ord_b")
    assert [r["action"] for r in only_b] == ["CREATE", "ASSIGN", "REASSIGN"]
    assert set(only_b[0]) == {"id", "order_id", "round", "action", "at", "detail"}
    assert isinstance(only_b[0]["round"], int) and isinstance(only_b[0]["at"], float)
    with pytest.raises(ValueError):
        le.list_dispatch_log(conn, "")
    with pytest.raises(ValueError):
        le.list_dispatch_log(conn, 5)
    assert le.list_dispatch_log(conn, "ord_x") == []


def test_list_orders_order_filters_and_validation() -> None:
    conn = _fresh()
    le.create_order(conn, "ord_b", "zone_b", 1.0, 1000.0)
    le.create_order(conn, "ord_c", "zone_a", 1.0, 500.0)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0)
    le.add_courier(conn, "cour_a", "zone_a", capacity=5)
    le.assign(conn, "ord_a", "cour_a", 1100.0)
    all_orders = le.list_orders(conn)
    assert [o["order_id"] for o in all_orders] == ["ord_c", "ord_a", "ord_b"]
    assert [o["order_id"] for o in le.list_orders(conn, zone="zone_a")] == ["ord_c", "ord_a"]
    assert [o["order_id"] for o in le.list_orders(conn, status="ASSIGNED")] == ["ord_a"]
    assert [o["order_id"] for o in le.list_orders(conn, zone="zone_a", status="CREATED")] == [
        "ord_c"]
    assert le.list_orders(conn, zone="zone_x") == []
    assert set(all_orders[0]) == {"order_id", "zone", "weight_kg", "status", "courier_id",
                                  "created_at", "updated_at", "priority", "sla_deadline",
                                  "reassign_count"}
    for bad in ("", " ", 5):
        with pytest.raises(ValueError):
            le.list_orders(conn, zone=bad)
    for bad in ("created", "PENDING", 5, True, ""):
        with pytest.raises(ValueError):
            le.list_orders(conn, status=bad)
    conn1 = _fresh(1)
    le.create_order(conn1, "ord_a", "zone_a", 1.0, 5.0)
    o1 = le.list_orders(conn1)[0]
    assert o1["priority"] is None and o1["sla_deadline"] is None and o1["reassign_count"] == 0


def test_list_couriers_order_filters_and_validation() -> None:
    conn = _fresh(3)
    le.add_courier(conn, "cour_c", "zone_b")
    le.add_courier(conn, "cour_a", "zone_a")
    le.add_courier(conn, "cour_b", "zone_a")
    le.set_courier_active(conn, "cour_b", False)
    assert [c["courier_id"] for c in le.list_couriers(conn)] == ["cour_a", "cour_b", "cour_c"]
    assert all(c["capacity"] is None for c in le.list_couriers(conn))
    assert [c["courier_id"] for c in le.list_couriers(conn, zone="zone_a")] == ["cour_a",
                                                                                  "cour_b"]
    assert [c["courier_id"] for c in le.list_couriers(conn, active=True)] == ["cour_a", "cour_c"]
    assert [c["courier_id"] for c in le.list_couriers(conn, active=0)] == ["cour_b"]
    assert [c["courier_id"] for c in le.list_couriers(conn, zone="zone_a", active=1)] == ["cour_a"]
    for bad in ("", " ", 1):
        with pytest.raises(ValueError):
            le.list_couriers(conn, zone=bad)
    for bad in (2, -1, "1", 1.0):
        with pytest.raises(ValueError):
            le.list_couriers(conn, active=bad)


def test_compat_report_and_flag_order() -> None:
    conn = sqlite3.connect(":memory:")
    le.migrate(conn, 1, now=10.0)
    le.create_order(conn, "ord_a", "zone_a", 1.0, 1000.0)
    assert le.compat_report(conn) == {"schema_version": 1, "flags": {}, "orders": 1}
    le.migrate(conn, 2, now=20.0)
    assert le.compat_report(conn) == {"schema_version": 2, "flags": {"zone_strict": True},
                                      "orders": 1}
    le.migrate(conn, 4, now=30.0)
    rep4 = le.compat_report(conn)
    assert rep4["schema_version"] == 4 and rep4["orders"] == 1
    assert list(rep4["flags"].items()) == [("capacity_guard", True), ("sla_auto_reassign", True),
                                           ("zone_strict", True)]
    le.create_order(conn, "ord_b", "zone_a", 1.0, 1000.0)
    assert le.compat_report(conn)["orders"] == 2


# -- integration -------------------------------------------------------------
def test_end_to_end_four_rounds_lifecycle() -> None:
    conn = sqlite3.connect(":memory:")
    assert le.migrate(conn, 1, now=1.0) == 1
    le.add_courier(conn, "cour_a", "zone_a")
    le.add_courier(conn, "cour_b", "zone_b")
    le.create_order(conn, "ord_legacy", "zone_a", 28.0, 100.0)
    le.assign(conn, "ord_legacy", "cour_a", 110.0)
    le.migrate(conn, 2, now=2.0)
    assert le.get_order(conn, "ord_legacy")["sla_deadline"] == 7300.0
    le.create_order(conn, "ord_high", "zone_a", 15.0, 200.0, priority="HIGH")
    with pytest.raises(le.ZoneMismatch):
        le.assign(conn, "ord_high", "cour_b", 210.0)
    le.assign(conn, "ord_high", "cour_a", 220.0)
    le.migrate(conn, 3, now=3.0)
    le.migrate(conn, 4, now=4.0)
    le.set_capacity(conn, "cour_a", 2)
    assert le.reassign_overdue(conn, 2500.0) == []
    assert le.order_history(conn, "ord_high")[-1] == (4, "REASSIGN_NONE")
    le.add_courier(conn, "cour_c", "zone_a", capacity=1)
    assert le.reassign_overdue(conn, 2500.0) == [
        le.ReassignResult("ord_high", "cour_a", "cour_c")]
    assert le.get_order(conn, "ord_high")["reassign_count"] == 1
    assert le.mark_delivered(conn, "ord_legacy", 7300.0) is False
    assert le.mark_delivered(conn, "ord_high", 2501.0) is True
    assert le.order_history(conn, "ord_high") == [
        (2, "CREATE"), (2, "ASSIGN"), (4, "REASSIGN_NONE"), (4, "REASSIGN"),
        (4, "DELIVERED_LATE")]
    assert le.compat_report(conn)["orders"] == 2
    assert [c["courier_id"] for c in le.list_couriers(conn)] == ["cour_a", "cour_b", "cour_c"]


def test_isolated_file_connections() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "logistics.db")
        c1 = sqlite3.connect(path)
        c2 = sqlite3.connect(path)
        le.migrate(c1, 4, now=1.0)
        le.add_courier(c1, "cour_a", "zone_a")
        le.create_order(c1, "ord_a", "zone_a", 1.0, 100.0)
        le.assign(c1, "ord_a", "cour_a", 110.0)
        assert le.get_order(c2, "ord_a")["status"] == "ASSIGNED"
        assert [c["courier_id"] for c in le.list_couriers(c2)] == ["cour_a"]
        assert le.order_history(c2, "ord_a") == [(4, "CREATE"), (4, "ASSIGN")]
        c1.close()
        c2.close()
