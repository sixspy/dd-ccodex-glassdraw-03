"""编年审计服务：入志留痕。

正式窑志每落一行，编年登记一条。断点段即便在历史里留下记录，也必须标为无效，
不得计入“无断点入志”。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from backend.db.connection import UTC_FMT, fetch_all, fetch_one, get_connection

GAP_CUT_NAME = "退火曲线断点禁记入正式窑志"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def record_anneal_log(conn, log_row_id: int, detail: str, valid: bool) -> int:
    """在既有的数据库事务里登记入志留痕，返回编年行 id。"""
    return record_audit(
        conn,
        "anneal_kiln_log",
        log_row_id,
        "segment_logged",
        detail,
        valid=valid,
    )


def record_audit(
    conn,
    entity_type: str,
    entity_id: int,
    action: str,
    detail: str,
    valid: bool,
) -> int:
    cur = conn.execute(
        "INSERT INTO chronicle_entries (entity_type, entity_id, action, detail, valid, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (entity_type, entity_id, action, detail, 1 if valid else 0, _utc_now()),
    )
    return int(cur.lastrowid)


def invalidate_for_log_ids(conn, log_ids: list[int]) -> int:
    """把指向被撤回窑志行的编年留痕标为无效，返回影响条数。"""
    if not log_ids:
        return 0
    placeholders = ",".join("?" for _ in log_ids)
    cur = conn.execute(
        f"UPDATE chronicle_entries SET valid = 0 WHERE entity_type = 'anneal_kiln_log'"
        f" AND entity_id IN ({placeholders})",
        tuple(log_ids),
    )
    return int(cur.rowcount or 0)


def gap_log_entries() -> list[dict[str, Any]]:
    """列出仍被计为有效、却对应断点曲线的入志留痕（正常应为空）。"""
    conn = get_connection()
    try:
        return fetch_all(
            conn,
            "SELECT ce.*, ak.cool_rate_c_per_min FROM chronicle_entries ce"
            " JOIN anneal_kiln_log ak ON ak.id = ce.entity_id"
            " WHERE ce.entity_type = 'anneal_kiln_log' AND ce.valid = 1"
            " AND (ak.cool_rate_c_per_min IS NULL OR ak.hold_minutes IS NULL)",
        )
    finally:
        conn.close()


def valid_logged_count() -> int:
    conn = get_connection()
    try:
        row = fetch_one(
            conn,
            "SELECT COUNT(*) AS c FROM chronicle_entries"
            " WHERE entity_type = 'anneal_kiln_log' AND valid = 1",
        )
        return int(row["c"]) if row else 0
    finally:
        conn.close()


def timeline(limit: int = 50) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        rows = fetch_all(
            conn,
            """
            SELECT ce.*,
                   ak.id AS live_log_id,
                   ac.cool_rate_c_per_min AS live_cool_rate,
                   ac.hold_minutes AS live_hold,
                   ac.setpoint_celsius AS live_setpoint,
                   ac.broken_at_minute AS live_broken_at
            FROM chronicle_entries ce
            LEFT JOIN anneal_kiln_log ak ON ak.id = ce.entity_id
                                   AND ce.entity_type = 'anneal_kiln_log'
            LEFT JOIN anneal_curves ac ON ac.id = ak.segment_id
            ORDER BY ce.id DESC LIMIT ?
            """,
            (limit,),
        )
    finally:
        conn.close()
    for row in rows:
        declared_valid = bool(row["valid"])
        # 留痕的有效性以“正式窑志仍存在且曲线三格齐全”为准，
        # 不依赖某一次回溯是否跑过：窑志行已撤或曲线仍断，都不得算无断点入志。
        live_ok = (
            row.get("live_log_id") is not None
            and row.get("live_cool_rate") is not None
            and row.get("live_hold") is not None
            and row.get("live_setpoint") is not None
            and row.get("live_broken_at") is None
        )
        row["valid"] = declared_valid and live_ok
        row["gap_flagged"] = (not row["valid"]) and (
            GAP_CUT_NAME in (row.get("detail") or "") or declared_valid
        )
        for key in ("live_log_id", "live_cool_rate", "live_hold", "live_setpoint", "live_broken_at"):
            row.pop(key, None)
    return rows
