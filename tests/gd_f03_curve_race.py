"""争用失败测：曲线保存与窑志写入两路同时提交，不得“双双入志成功”。"""
from __future__ import annotations

from race_gd_f03_gaplog import race_save_and_log

SAVE_FILL_GAP = {
    "segment_no": 3,
    "hold_minutes": 40,
    "setpoint_celsius": 620,
    "cool_rate_c_per_min": 0.4,
    "segment_status": "running",
    "fan_feedback_ok": 1,
}

SAVE_GAP_SEGMENT = {
    "segment_no": 3,
    "hold_minutes": 40,
    "setpoint_celsius": 620,
    "cool_rate_c_per_min": None,  # 缺一格即断点，不得用上一段速率补
    "segment_status": "broken",
    "fan_feedback_ok": 1,
}


def _assert_consistent(snapshots, direction: str) -> None:
    for snap in snapshots:
        seg = snap["segment"]
        log_rows = snap["log_rows"]
        has_log = bool(log_rows) or int(seg.get("logged_to_kiln") or 0) == 1
        has_gap = (
            seg["cool_rate_c_per_min"] is None
            or seg["broken_at_minute"] is not None
            or seg["segment_status"] == "broken"
        )
        if has_gap:
            assert not has_log, f"{direction}: 断点曲线不得留有入志标记/窑志行 {snap}"
        else:
            assert len(log_rows) <= 1, f"{direction}: 窑志重复入志 {snap}"


def test_race_filling_gap_never_logs_broken_curve(client, token, c19):
    run_id = c19["run"]["id"]
    snapshots = race_save_and_log(run_id, 3, SAVE_FILL_GAP, token, iterations=20, start_state="gap")
    _assert_consistent(snapshots, "补齐并发")


def test_race_saving_gap_never_leaves_log_without_full_curve(client, token, c19):
    """反向争用：写志一路看到的是“完整未入志”旧态，写段一路同时把曲线打回断点。

    写段的 payload 必定制造断点（broken_at=28/降温速率空），所以正确实现下
    无论两路谁先谁后，终态都不可能是“已入志”；若终态仍 logged，说明窑志写入
    把断点涂掉了。
    """
    run_id = c19["run"]["id"]
    snapshots = race_save_and_log(run_id, 3, SAVE_GAP_SEGMENT, token, iterations=20, start_state="complete")
    for snap in snapshots:
        seg = snap["segment"]
        logged = bool(snap["log_rows"]) or int(seg.get("logged_to_kiln") or 0) == 1
        assert not logged, f"打回并发：断点写入后不得留下任何入志痕 {snap}"
        # 也不能出现“段已断、却仍带已入志状态”的半截记录。
        assert seg["segment_status"] != "logged", snap
        assert seg["broken_at_minute"] is not None or seg["cool_rate_c_per_min"] is None, snap


def test_race_does_not_double_succeed(client, token, c19):
    run_id = c19["run"]["id"]
    # 补齐方向：两路都 200 时，终态允许入志，但曲线必须三格齐全。
    for snap in race_save_and_log(run_id, 3, SAVE_FILL_GAP, token, iterations=20, start_state="gap"):
        if snap["save_status"] == 200 and snap["log_status"] == 200:
            seg = snap["segment"]
            assert seg["broken_at_minute"] is None, snap
            assert seg["cool_rate_c_per_min"] is not None, snap
            assert seg["segment_status"] != "broken", snap
    # 打回方向：两路都 200 也不得双双“入志成功”。
    for snap in race_save_and_log(run_id, 3, SAVE_GAP_SEGMENT, token, iterations=20, start_state="complete"):
        if snap["save_status"] == 200 and snap["log_status"] == 200:
            seg = snap["segment"]
            assert int(seg.get("logged_to_kiln") or 0) == 0, snap
            assert snap["log_rows"] == [], snap
