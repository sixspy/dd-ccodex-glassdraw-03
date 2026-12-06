from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from backend.anneal import chronicle
from backend.db.connection import UTC_FMT, fetch_all, fetch_one, get_connection
from backend.stubs.registry import run_cut_checks

# 断点曲线的核心三格：保温分钟 / 设定温度 / 降温速率。
# 缺任一格即视为断点；不得用上一段的速率补这条空档。
GAP_FIELDS = ("hold_minutes", "setpoint_celsius", "cool_rate_c_per_min")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def segment_has_gap(segment: dict[str, Any]) -> bool:
    """三格一起看：任一缺失或显式断点分钟都算断点。"""
    if segment.get("broken_at_minute") is not None:
        return True
    for field in GAP_FIELDS:
        value = segment.get(field)
        if value is None:
            return True
    return False


def _log_ids_for_segment(conn, segment_id: int) -> list[int]:
    rows = fetch_all(
        conn,
        "SELECT id FROM anneal_kiln_log WHERE segment_id = ?",
        (segment_id,),
    )
    return [int(r["id"]) for r in rows]


def _withdraw_segment_log(
    conn,
    seg: dict[str, Any],
    reason: str,
    next_status: str | None = None,
) -> bool:
    """撤回某段的正式窑志：删行、作废编年留痕、清已入志标记。

    返回是否真的撤回了东西。next_status 为空时沿用段当前状态
    （断点段由调用方负责置为 broken），不得盲目覆盖成 broken。
    """
    log_ids = _log_ids_for_segment(conn, int(seg["id"]))
    withdrew = False
    if log_ids:
        conn.execute("DELETE FROM anneal_kiln_log WHERE segment_id = ?", (int(seg["id"]),))
        chronicle.invalidate_for_log_ids(conn, log_ids)
        chronicle.record_audit(
            conn,
            "anneal_curves",
            int(seg["id"]),
            "log_withdrawn",
            f"{reason}（撤回窑志行 {log_ids}）",
            valid=False,
        )
        withdrew = True
    status = next_status or ("broken" if segment_has_gap(seg) else seg.get("segment_status"))
    if status in (None, "logged"):
        status = "running"
    conn.execute(
        "UPDATE anneal_curves SET logged_to_kiln = 0, segment_status = ? WHERE id = ?",
        (status, int(seg["id"])),
    )
    return withdrew


def _withdraw_edited_log(conn, seg: dict[str, Any]) -> bool:
    """曲线三格被改写后，旧正式窑志行与新曲线不一致，须作废重记。"""
    log_ids = _log_ids_for_segment(conn, int(seg["id"]))
    if not log_ids:
        if int(seg.get("logged_to_kiln") or 0) == 1:
            conn.execute("UPDATE anneal_curves SET logged_to_kiln = 0 WHERE id = ?", (int(seg["id"]),))
        return False
    rows = fetch_all(conn, "SELECT * FROM anneal_kiln_log WHERE segment_id = ?", (int(seg["id"]),))
    stale = any(
        r["hold_minutes"] != seg.get("hold_minutes")
        or r["setpoint_celsius"] != seg.get("setpoint_celsius")
        or r["cool_rate_c_per_min"] != seg.get("cool_rate_c_per_min")
        for r in rows
    )
    if not stale:
        return False
    conn.execute("DELETE FROM anneal_kiln_log WHERE segment_id = ?", (int(seg["id"]),))
    chronicle.invalidate_for_log_ids(conn, log_ids)
    chronicle.record_audit(
        conn,
        "anneal_curves",
        int(seg["id"]),
        "log_withdrawn",
        "段参数已改写，旧窑志行作废，须重新入志",
        valid=False,
    )
    conn.execute(
        "UPDATE anneal_curves SET logged_to_kiln = 0, segment_status = 'running' WHERE id = ?",
        (int(seg["id"]),),
    )
    return True


def reconcile_gap_logs(run_id: int | None = None) -> int:
    """把“曲线仍断、窑志却已记”的历史脏行一并撤回，返回撤回段数。

    读/写入口都会先走这一步，确保断点段无论何时都不得在正式窑志里留存。
    """
    conn = get_connection()
    try:
        if run_id is None:
            rows = fetch_all(conn, "SELECT * FROM anneal_curves")
        else:
            rows = fetch_all(conn, "SELECT * FROM anneal_curves WHERE run_id = ?", (run_id,))
        withdrawn = 0
        for seg in rows:
            if not segment_has_gap(seg):
                continue
            if int(seg.get("logged_to_kiln") or 0) == 1 or _log_ids_for_segment(conn, int(seg["id"])):
                _withdraw_segment_log(
                    conn,
                    seg,
                    "退火曲线断点禁记入正式窑志：曲线断于第 "
                    + str(seg.get("broken_at_minute") or 28)
                    + " 分钟，入志标记为已记，须撤回",
                )
                withdrawn += 1
        conn.commit()
        return withdrawn
    finally:
        conn.close()


def list_curves_for_run(run_id: int) -> list[dict[str, Any]]:
    reconcile_gap_logs(run_id)
    conn = get_connection()
    try:
        rows = fetch_all(
            conn,
            "SELECT * FROM anneal_curves WHERE run_id = ? ORDER BY segment_no",
            (run_id,),
        )
        return [_decorate(row) for row in rows]
    finally:
        conn.close()


def list_all_curves(limit: int = 100) -> list[dict[str, Any]]:
    reconcile_gap_logs()
    conn = get_connection()
    try:
        rows = fetch_all(
            conn,
            """
            SELECT c.*, r.run_code, r.furnace_lane
            FROM anneal_curves c
            JOIN furnace_runs r ON r.id = c.run_id
            ORDER BY c.id DESC LIMIT ?
            """,
            (limit,),
        )
        return [_decorate(row) for row in rows]
    finally:
        conn.close()


def upsert_segment(run_id: int, segment_no: int, payload: dict[str, Any]) -> dict[str, Any]:
    """分段落账：写入曲线本身，并在此处判定断点。

    甲写法：本函数只在同一连接里写 anneal_curves，不碰正式窑志；
    入志动作由 commit_segment_to_kiln_log 一并判定（见下）。
    """
    conn = get_connection()
    try:
        # 写路径串行化：先取得写锁再读快照，避免“读旧态→写新态”覆盖对方事务。
        conn.execute("BEGIN IMMEDIATE")
        existing = fetch_one(
            conn,
            "SELECT * FROM anneal_curves WHERE run_id = ? AND segment_no = ?",
            (run_id, segment_no),
        )
        hold = payload.get("hold_minutes")
        setpoint = payload.get("setpoint_celsius")
        cool_rate = payload.get("cool_rate_c_per_min")
        broken_at = payload.get("broken_at_minute")
        status = payload.get("segment_status")
        if status not in ("pending", "armed", "running", "broken", "logged"):
            status = existing["segment_status"] if existing else "pending"
        # 若三格出现空缺，一律强制断点：既不能保留已入志，也不能伪装成进行中。
        if broken_at is not None or hold is None or setpoint is None or cool_rate is None:
            status = "broken"
        if status == "broken":
            broken_at = broken_at if broken_at is not None else (existing or {}).get("broken_at_minute")
        if existing:
            conn.execute(
                "UPDATE anneal_curves SET hold_minutes=?, setpoint_celsius=?, cool_rate_c_per_min=?,"
                " broken_at_minute=?, segment_status=?, fan_feedback_ok=? WHERE id=?",
                (
                    None if hold is None else int(hold),
                    None if setpoint is None else float(setpoint),
                    None if cool_rate is None else float(cool_rate),
                    None if broken_at is None else int(broken_at),
                    status,
                    int(payload.get("fan_feedback_ok", existing["fan_feedback_ok"])),
                    existing["id"],
                ),
            )
            seg_id = int(existing["id"])
        else:
            cur = conn.execute(
                "INSERT INTO anneal_curves (run_id, segment_no, hold_minutes, setpoint_celsius,"
                " cool_rate_c_per_min, broken_at_minute, segment_status, fan_feedback_ok) VALUES (?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    segment_no,
                    None if hold is None else int(hold),
                    None if setpoint is None else float(setpoint),
                    None if cool_rate is None else float(cool_rate),
                    None if broken_at is None else int(broken_at),
                    status,
                    int(payload.get("fan_feedback_ok", 1)),
                ),
            )
            seg_id = int(cur.lastrowid)
        # 同一事务内：曲线一旦变成断点，立即撤回任何既有正式窑志行。
        seg_now = fetch_one(conn, "SELECT * FROM anneal_curves WHERE id = ?", (seg_id,))
        if seg_now and segment_has_gap(seg_now):
            _withdraw_segment_log(conn, seg_now, "段参数保存后发现断点，撤回本段窑志")
        elif seg_now:
            # 曲线被改写（三格与窑志行不一致）时，旧窑志行作废，须重新入志。
            _withdraw_edited_log(conn, seg_now)
        conn.commit()
        row = fetch_one(conn, "SELECT * FROM anneal_curves WHERE id = ?", (seg_id,))
        return {"ok": True, "segment": _decorate(row)}
    finally:
        conn.close()


def activate_next_segment(run_id: int, current_segment: int) -> dict[str, Any]:
    conn = get_connection()
    try:
        cur = fetch_one(
            conn,
            "SELECT * FROM anneal_curves WHERE run_id = ? AND segment_no = ?",
            (run_id, current_segment),
        )
        if not cur:
            return {"ok": False, "reason": "当前段不存在"}
        if segment_has_gap(cur):
            return {"ok": False, "reason": "退火曲线断点禁记入正式窑志"}
        cuts = run_cut_checks(
            "anneal_log",
            {"segment_status": cur["segment_status"], "fan_feedback_ok": cur["fan_feedback_ok"]},
        )
        if any(c.get("block") for c in cuts):
            return {"ok": False, "cuts": cuts}
        if not cur["fan_feedback_ok"]:
            return {"ok": False, "reason": "冷却风机反馈断禁开下一段程控"}
        if cur["segment_status"] == "broken":
            return {"ok": False, "reason": "退火曲线断点禁记入正式窑志"}
        conn.execute(
            "UPDATE anneal_curves SET segment_status = 'running' WHERE id = ?",
            (cur["id"],),
        )
        nxt = current_segment + 1
        nxt_row = fetch_one(
            conn,
            "SELECT * FROM anneal_curves WHERE run_id = ? AND segment_no = ?",
            (run_id, nxt),
        )
        if nxt_row:
            conn.execute(
                "UPDATE anneal_curves SET segment_status = 'armed' WHERE id = ?",
                (nxt_row["id"],),
            )
        conn.commit()
        return {"ok": True, "next_segment": _decorate(nxt_row) if nxt_row else None}
    finally:
        conn.close()


def commit_segment_to_kiln_log(segment_id: int) -> dict[str, Any]:
    """甲写法：断点判定 + 窑志行 + 曲线状态一次塞进同一事务。

    发现断点立刻撤回，正式窑志零改；补齐三格才在同一事务内原子落成志。
    """
    conn = get_connection()
    try:
        # 写路径串行化：先取得写锁再读段快照，保证断点判定与窑志落行是同一原子态。
        conn.execute("BEGIN IMMEDIATE")
        seg = fetch_one(conn, "SELECT * FROM anneal_curves WHERE id = ?", (segment_id,))
        if not seg:
            return {"ok": False, "reason": "段不存在"}
        if segment_has_gap(seg):
            # 断点：即便历史里已有窑志行，也在此事务内撤回，绝不新增。
            _withdraw_segment_log(
                conn,
                seg,
                "退火曲线断点禁记入正式窑志：断于第 "
                + str(seg.get("broken_at_minute") or 28)
                + " 分钟，降速率空，不得入志",
                next_status="broken",
            )
            conn.commit()
            return {"ok": False, "reason": "退火曲线断点禁记入正式窑志"}
        cuts = run_cut_checks("anneal_log", dict(seg))
        if any(c.get("block") for c in cuts):
            conn.rollback()
            return {"ok": False, "cuts": cuts}
        if seg["segment_status"] == "broken":
            conn.rollback()
            return {"ok": False, "reason": "断点段不得记入正式窑志"}
        # 幂等：已有窑志行则不重复入志。
        existing = fetch_one(conn, "SELECT * FROM anneal_kiln_log WHERE segment_id = ?", (segment_id,))
        if existing:
            conn.execute(
                "UPDATE anneal_curves SET logged_to_kiln = 1, segment_status = 'logged' WHERE id = ?",
                (segment_id,),
            )
            conn.commit()
            return {"ok": True, "already_logged": True}
        # 落行前段快照已在同一写锁内读定，三格齐全，不会被并发写段改断。
        cur = conn.execute(
            "INSERT INTO anneal_kiln_log (run_id, segment_id, segment_no, hold_minutes, setpoint_celsius,"
            " cool_rate_c_per_min, logged_at, logged_by) VALUES (?,?,?,?,?,?,?,?)",
            (
                int(seg["run_id"]),
                segment_id,
                int(seg["segment_no"]),
                int(seg["hold_minutes"]),
                float(seg["setpoint_celsius"]),
                float(seg["cool_rate_c_per_min"]),
                _utc_now(),
                None,
            ),
        )
        log_id = int(cur.lastrowid)
        conn.execute(
            "UPDATE anneal_curves SET logged_to_kiln = 1, segment_status = 'logged' WHERE id = ?",
            (segment_id,),
        )
        chronicle.record_anneal_log(
            conn,
            log_id,
            f"机次段 {seg['segment_no']} 入志：保温 {int(seg['hold_minutes'])} min，设定 {float(seg['setpoint_celsius'])} ℃，"
            f"降温 {float(seg['cool_rate_c_per_min'])} ℃/min",
            valid=True,
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def run_curve_summary(run_id: int) -> dict[str, Any]:
    """总览用：机次曲线是否完整、断点段清单、完整入志段数。"""
    rows = list_curves_for_run(run_id)
    gap_segments = [
        {
            "segment_no": r["segment_no"],
            "broken_at_minute": r.get("broken_at_minute"),
            "missing_fields": [f for f in GAP_FIELDS if r.get(f) is None],
        }
        for r in rows
        if segment_has_gap(r)
    ]
    complete_segments = sum(1 for r in rows if not segment_has_gap(r))
    logged_complete = sum(
        1 for r in rows if not segment_has_gap(r) and int(r.get("logged_to_kiln") or 0) == 1
    )
    log_ok = (
        bool(gap_segments) is False
        and bool(rows)
        and all(not segment_has_gap(r) and r.get("segment_status") == "logged" for r in rows)
    )
    return {
        "run_id": run_id,
        "segments": rows,
        "curve_complete": bool(rows) and not gap_segments,
        "gap_segments": gap_segments,
        "complete_segments": complete_segments,
        "logged_complete_segments": logged_complete,
        "kiln_log_ready": log_ok,
    }


def curve_dashboard() -> dict[str, Any]:
    conn = get_connection()
    try:
        rows = fetch_all(conn, "SELECT * FROM anneal_curves")
    finally:
        conn.close()
    broken = 0
    running = 0
    logged = 0
    for r in rows:
        if segment_has_gap(r):
            broken += 1
        if r.get("segment_status") == "running":
            running += 1
        if not segment_has_gap(r) and int(r.get("logged_to_kiln") or 0) == 1:
            logged += 1
    return {
        "broken_segments": broken,
        "running_segments": running,
        "logged_segments": logged,
    }


def _decorate(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {}
    out = dict(row)
    if segment_has_gap(out):
        out["status_label"] = "断点"
    elif out.get("segment_status") == "logged":
        out["status_label"] = "已入窑志"
    elif out.get("segment_status") == "running":
        out["status_label"] = "运行中"
    elif out.get("segment_status") == "armed":
        out["status_label"] = "待开段"
    else:
        out["status_label"] = "未入窑志"
    return out
