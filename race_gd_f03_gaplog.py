"""并发双请求：一路写段（补降温速率），一路写窑志，同时提交。

正确性口径只取一条落库路径：断点未被补齐前，窑志行不得成立；
补齐与入志并发时也不得出现“窑志有行、曲线仍断”的中间态。
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from fastapi.testclient import TestClient


def _gap_state(conn, run_id: int, segment_no: int) -> dict[str, Any]:
    from backend.db.connection import fetch_one

    return fetch_one(
        conn,
        "SELECT * FROM anneal_curves WHERE run_id = ? AND segment_no = ?",
        (run_id, segment_no),
    )


def reset_segment_to_gap(run_id: int, segment_no: int) -> None:
    """把目标段打回断点夹具状态：保温 40、设定 620、降温速率空、断于第 28 分钟。"""
    _reset_segment(run_id, segment_no, broken=True)


def reset_segment_complete_unlogged(run_id: int, segment_no: int) -> None:
    """把目标段置为三格齐全、尚未入志的“可入志”状态。

    这样并发的写志一路若基于这条旧状态放行，就会和写段一路制造的断点叠加，
    形成“窑志有行、曲线仍断”的错误中间态。
    """
    _reset_segment(run_id, segment_no, broken=False)


def _reset_segment(run_id: int, segment_no: int, *, broken: bool) -> None:
    from backend.db.connection import get_connection

    conn = get_connection()
    try:
        if broken:
            conn.execute(
                "UPDATE anneal_curves SET hold_minutes = 40, setpoint_celsius = 620,"
                " cool_rate_c_per_min = NULL, broken_at_minute = 28, segment_status = 'broken',"
                " logged_to_kiln = 0 WHERE run_id = ? AND segment_no = ?",
                (run_id, segment_no),
            )
        else:
            conn.execute(
                "UPDATE anneal_curves SET hold_minutes = 40, setpoint_celsius = 620,"
                " cool_rate_c_per_min = 0.4, broken_at_minute = NULL, segment_status = 'running',"
                " logged_to_kiln = 0 WHERE run_id = ? AND segment_no = ?",
                (run_id, segment_no),
            )
        conn.execute(
            "DELETE FROM anneal_kiln_log WHERE run_id = ? AND segment_no = ?",
            (run_id, segment_no),
        )
        conn.execute(
            "UPDATE chronicle_entries SET valid = 0 WHERE entity_type = 'anneal_kiln_log'"
            " AND entity_id IN (SELECT id FROM anneal_kiln_log WHERE run_id = ? AND segment_no = ?)",
            (run_id, segment_no),
        )
        conn.commit()
    finally:
        conn.close()


def _run_pair(call_save: Callable[[], Any], call_log: Callable[[], Any]) -> tuple[Any, Any]:
    barrier = threading.Barrier(2)
    out: dict[str, Any] = {}

    def wrapped(name: str, fn: Callable[[], Any]) -> None:
        try:
            barrier.wait()
            out[name] = fn()
        except Exception as exc:  # noqa: BLE001 - 记录异常作为结果
            out[name] = exc

    t1 = threading.Thread(target=wrapped, args=("save", call_save))
    t2 = threading.Thread(target=wrapped, args=("log", call_log))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    return out.get("save"), out.get("log")


def race_save_and_log(
    run_id: int,
    segment_no: int,
    save_payload: dict[str, Any],
    token: str,
    iterations: int = 20,
    start_state: str = "gap",
) -> list[dict[str, Any]]:
    """并发发起“写段”与“写志”两条请求，返回每轮结果快照。

    start_state="gap"：从断点态起步，写段一路补齐全三格；
    start_state="complete"：从完整未入志态起步，写段一路把曲线打回断点。
    """
    results: list[dict[str, Any]] = []
    headers = {"Authorization": f"Bearer {token}"}

    for _ in range(iterations):
        if start_state == "complete":
            reset_segment_complete_unlogged(run_id, segment_no)
        else:
            reset_segment_to_gap(run_id, segment_no)

        target = _fetch_segment_id(run_id, segment_no)

        def do_save() -> Any:
            return TestClient(_app()).put(
                f"/api/v1/anneal/runs/{run_id}/segments",
                headers=headers,
                json=save_payload,
            )

        def do_log() -> Any:
            return TestClient(_app()).post(
                f"/api/v1/anneal/segments/{target}/kiln-log",
                headers=headers,
            )

        save_res, log_res = _run_pair(do_save, do_log)

        from backend.db.connection import fetch_all, get_connection

        conn = get_connection()
        try:
            seg = _gap_state(conn, run_id, segment_no)
            logs = fetch_all(
                conn,
                "SELECT * FROM anneal_kiln_log WHERE run_id = ? AND segment_no = ?",
                (run_id, segment_no),
            )
        finally:
            conn.close()

        results.append(
            {
                "save_status": getattr(save_res, "status_code", None),
                "log_status": getattr(log_res, "status_code", None),
                "segment": seg,
                "log_rows": logs,
            }
        )

    return results


def _fetch_segment_id(run_id: int, segment_no: int) -> int:
    from backend.db.connection import fetch_one, get_connection

    conn = get_connection()
    try:
        seg = fetch_one(
            conn,
            "SELECT id FROM anneal_curves WHERE run_id = ? AND segment_no = ?",
            (run_id, segment_no),
        )
        return int(seg["id"])
    finally:
        conn.close()


def _app():
    from backend.main import app

    return app
