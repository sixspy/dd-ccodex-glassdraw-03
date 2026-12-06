"""失败测甲：退火曲线服务不得把断点段写成已入志（正式窑志零改）。"""
from __future__ import annotations

from backend.db.connection import fetch_all, get_connection

GAP = {"hold_minutes": 40, "setpoint_celsius": 620, "cool_rate_c_per_min": None, "broken_at_minute": 28}


def _seg3(client, token, run_id):
    r = client.get(f"/api/v1/anneal/runs/{run_id}/curves", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    rows = [r for r in r.json()["items"] if r["segment_no"] == 3]
    assert rows, "机次 C-19 第三段缺失"
    return rows[0]


def _log_rows_for(segment_id: int):
    conn = get_connection()
    try:
        return fetch_all(conn, "SELECT * FROM anneal_kiln_log WHERE segment_id = ?", (segment_id,))
    finally:
        conn.close()


def test_service_withdraws_pre_existing_gap_log(client, token, c19):
    """夹具：段号三、断开分钟 28、入志标记却为已记。服务须先撤回这行。"""
    run_id = c19["run"]["id"]
    seg = _seg3(client, token, run_id)
    assert seg["broken_at_minute"] == 28
    assert seg["cool_rate_c_per_min"] is None  # 三格里缺降温速率，仍算断点
    assert seg["logged_to_kiln"] == 0, "断点段不得保留已入志标记"
    assert seg["segment_status"] == "broken"
    assert _log_rows_for(c19["segment"]["id"]) == [], "正式窑志不得残留断点段的行"


def test_dashboard_does_not_count_gap_as_logged(client, token, c19):
    r = client.get("/api/v1/anneal/stats", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    stats = r.json()
    # 只有第 1、2 段与 run1 第 1 段是完整入志；断点第三段不算“无断点入志”。
    assert stats["logged_segments"] == 3
    assert stats["broken_segments"] >= 1


def test_commit_rejects_gap_segment(client, token, c19):
    seg_id = c19["segment"]["id"]
    r = client.post(
        f"/api/v1/anneal/segments/{seg_id}/kiln-log",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 400, "断点段不得入正式窑志"
    assert _log_rows_for(seg_id) == []
    body = _seg3(client, token, c19["run"]["id"])
    assert body["logged_to_kiln"] == 0


def test_complete_segment_still_logs(client, token, c19):
    """补齐三格后同一落库路径（甲：单事务）才允许入志。"""
    run_id = c19["run"]["id"]
    seg_no = 3
    r = client.put(
        f"/api/v1/anneal/runs/{run_id}/segments",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "segment_no": seg_no,
            "hold_minutes": 40,
            "setpoint_celsius": 620,
            "cool_rate_c_per_min": 0.4,
            "segment_status": "running",
            "fan_feedback_ok": 1,
        },
    )
    assert r.status_code == 200
    seg = r.json()["segment"]
    assert seg["logged_to_kiln"] == 0
    r2 = client.post(
        f"/api/v1/anneal/segments/{seg['id']}/kiln-log",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r2.status_code == 200
    rows = _log_rows_for(seg["id"])
    assert len(rows) == 1
    assert rows[0]["cool_rate_c_per_min"] == 0.4
