from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator, Iterator

from backend.config import DB_PATH, SEED_PATH
from backend.db.schema import SCHEMA_SQL, TABLE_NAMES

UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def _hash_password(raw: str) -> str:
    return hashlib.sha256(f"glassdraw::{raw}".encode("utf-8")).hexdigest()


def get_connection() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # 测试会在多线程里各开连接，串行化写事务，避免建表/迁移时的锁竞争。
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def db_session() -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_database(force_seed: bool = False) -> None:
    with db_session() as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_anneal_curves(conn)
        cur = conn.execute("SELECT COUNT(*) AS c FROM users")
        count = int(cur.fetchone()["c"])
        if count == 0 or force_seed:
            _load_seed(conn)


def reset_database() -> None:
    """清空业务表并重灌断点夹具，供测试复现原始状态。"""
    with db_session() as conn:
        conn.executescript(SCHEMA_SQL)
        for table in reversed(TABLE_NAMES):
            if table == "users":
                continue
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM users")
        _migrate_anneal_curves(conn)
        _load_seed(conn)


def _migrate_anneal_curves(conn: sqlite3.Connection) -> None:
    """旧库 anneal_curves 的三格是 NOT NULL，重建为可空并补断点列。"""
    info = conn.execute("PRAGMA table_info(anneal_curves)").fetchall()
    columns = {row["name"]: row for row in info}
    needs_rebuild = (
        "broken_at_minute" not in columns
        or any(columns[name]["notnull"] for name in ("hold_minutes", "setpoint_celsius", "cool_rate_c_per_min"))
    )
    if not needs_rebuild:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='anneal_curves_legacy'"
    ).fetchone()
    if exists:
        # 上一次迁移中途失败留下的半成品：直接丢弃，避免重名。
        conn.execute("DROP TABLE anneal_curves_legacy")
    conn.executescript(
        """
        ALTER TABLE anneal_curves RENAME TO anneal_curves_legacy;
        CREATE TABLE anneal_curves (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            segment_no INTEGER NOT NULL,
            hold_minutes INTEGER,
            setpoint_celsius REAL,
            cool_rate_c_per_min REAL,
            broken_at_minute INTEGER,
            segment_status TEXT NOT NULL DEFAULT 'pending',
            fan_feedback_ok INTEGER NOT NULL DEFAULT 1,
            logged_to_kiln INTEGER NOT NULL DEFAULT 0,
            UNIQUE(run_id, segment_no),
            FOREIGN KEY (run_id) REFERENCES furnace_runs(id)
        );
        INSERT INTO anneal_curves
            (id, run_id, segment_no, hold_minutes, setpoint_celsius, cool_rate_c_per_min,
             segment_status, fan_feedback_ok, logged_to_kiln)
        SELECT id, run_id, segment_no, hold_minutes, setpoint_celsius, cool_rate_c_per_min,
               segment_status, fan_feedback_ok, logged_to_kiln
        FROM anneal_curves_legacy;
        DROP TABLE anneal_curves_legacy;
        """
    )
    conn.execute("PRAGMA foreign_keys = ON")


def _load_seed(conn: sqlite3.Connection) -> None:
    if not SEED_PATH.exists():
        _minimal_seed(conn)
        return
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    for table in (
        "users",
        "maint_plates",
        "kiln_slots",
        "furnace_runs",
        "anneal_curves",
        "anneal_kiln_log",
        "chronicle_entries",
        "wall_gauges",
        "ship_lots",
        "stress_stamps",
        "shadow_holds",
        "mutex_events",
    ):
        rows = payload.get(table, [])
        if not rows:
            continue
        # 每行取并集列，夹具里个别行才有的列（如 broken_at_minute）也要落库。
        table_info = conn.execute(f"PRAGMA table_info({table})").fetchall()
        known = {r["name"] for r in table_info}
        cols = [c for c in dict.fromkeys([c for row in rows for c in row.keys()]) if c in known]
        if table == "users" and any("password" in row for row in rows):
            cols = [c for c in cols if c != "password"] + ["password_hash"]
        if table == "users" and "password" in cols:
            cols = [c for c in cols if c != "password"] + ["password_hash"]
        placeholders = ",".join("?" for _ in cols)
        sql = f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({placeholders})"
        for row in rows:
            item = {c: row.get(c) for c in cols}
            if table == "users" and "password" in row:
                item["password_hash"] = _hash_password(row.get("password", ""))
            conn.execute(sql, [item[c] for c in cols])


def _minimal_seed(conn: sqlite3.Connection) -> None:
    now = _utc_now()
    conn.execute(
        "INSERT INTO users (username, password_hash, display_name, role, active, created_at)"
        " VALUES (?,?,?,?,?,?)",
        ("op01", _hash_password("op01"), "一线操作员", "operator", 1, now),
    )
    conn.execute(
        "INSERT INTO kiln_slots (slot_code, zone, capacity_tubes, occupied_count, cooling_lane)"
        " VALUES (?,?,?,?,?)",
        ("K-A01", "退火段", 120, 0, 0),
    )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def fetch_all(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    return [row_to_dict(r) for r in cur.fetchall()]  # type: ignore[misc]


def fetch_one(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    cur = conn.execute(sql, params)
    return row_to_dict(cur.fetchone())