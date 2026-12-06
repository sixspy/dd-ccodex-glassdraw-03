"""失败测乙：退火曲线页分段表不得把断点行画成已进窑志；总览看板不得画成完整。"""
from __future__ import annotations


def _curves(client, token, run_id):
    r = client.get(f"/api/v1/anneal/runs/{run_id}/curves", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    return r.json()["items"]


def test_segment_table_labels_gap_as_broken(client, token, c19):
    run_id = c19["run"]["id"]
    rows = _curves(client, token, run_id)
    seg3 = next(r for r in rows if r["segment_no"] == 3)
    # 服务端必须给出可渲染的断点状态，页面不得将它画成“已入窑志”。
    assert seg3["segment_status"] == "broken"
    assert seg3["logged_to_kiln"] == 0
    assert seg3["broken_at_minute"] == 28
    assert seg3["status_label"] == "断点"


def test_overview_does_not_draw_run_as_complete(client, token, c19):
    run_id = c19["run"]["id"]
    # 机次 C-19 的第三段断开，总览不得把该机次画成连续完整。
    run_view = _run_curve_summary(client, token, run_id)
    assert run_view["curve_complete"] is False
    assert run_view["gap_segments"], "总览须列出断点段"
    assert run_view["complete_segments"] == 2  # 仅第 1、2 段


def test_shipping_refuses_gap_log_reference(client, token, c19):
    """出窑侧若引用这段志，不可把未补齐的保温当成已走完而提前放行。"""
    r = client.get(
        f"/api/v1/shipping/lots?run_id={c19['run']['id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    lots = r.json()["items"]
    if lots:
        lot = lots[0]
        assert lot.get("kiln_log_ready") is False
        r2 = client.post(
            f"/api/v1/shipping/lots/{lot['id']}/stamp",
            headers={"Authorization": f"Bearer {token}"},
            json={"stress_mpa": 70},
        )
        assert r2.status_code == 400, "断点第三段未补齐前不得盖合格章放行"


def test_chronicle_marks_gap_entry_invalid(client, token, c19):
    """编年审计：断点段的入志留痕必须作废，不得计入无断点入志。"""
    r = client.get("/api/v1/anneal/chronicle", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    items = r.json()["items"]
    gap_entries = [e for e in items if e["entity_id"] == 6 or "第 3 段" in e["detail"]]
    assert gap_entries, "编年里应有该断点段的留痕"
    assert all(e["valid"] is False for e in gap_entries), "断点入志留痕须为无效"


def test_no_valid_log_for_gap_segment(client, token, c19):
    r = client.get("/api/v1/anneal/runs/3/curves", headers={"Authorization": f"Bearer {token}"})
    rows = r.json()["items"]
    assert all(row["logged_to_kiln"] == 0 for row in rows if row["segment_no"] == 3)


def _run_curve_summary(client, token, run_id):
    r = client.get(f"/api/v1/anneal/runs/{run_id}/curve-summary", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    return r.json()
