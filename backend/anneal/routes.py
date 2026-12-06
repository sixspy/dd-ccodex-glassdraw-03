from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from backend.anneal import chronicle
from backend.anneal import service as anneal_svc
from backend.identity.routes import _require_session

router = APIRouter(prefix="/anneal", tags=["anneal"])


class SegmentBody(BaseModel):
    segment_no: int = Field(ge=1, le=20)
    # 三格允许为空：断点曲线必须能如实落库，缺一格即为断点。
    hold_minutes: int | None = Field(default=None, ge=1, le=600)
    setpoint_celsius: float | None = None
    cool_rate_c_per_min: float | None = Field(default=None, gt=0, le=5)
    broken_at_minute: int | None = Field(default=None, ge=0, le=600)
    segment_status: str = "pending"
    fan_feedback_ok: int = 1


@router.get("/curves")
def curves(limit: int = 100, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return {"items": anneal_svc.list_all_curves(limit)}


@router.get("/runs/{run_id}/curves")
def run_curves(run_id: int, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return {"items": anneal_svc.list_curves_for_run(run_id)}


@router.put("/runs/{run_id}/segments")
def put_segment(run_id: int, body: SegmentBody, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return anneal_svc.upsert_segment(run_id, body.segment_no, body.model_dump())


@router.post("/runs/{run_id}/segments/{segment_no}/activate")
def activate(run_id: int, segment_no: int, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    result = anneal_svc.activate_next_segment(run_id, segment_no)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("reason") or result.get("cuts"))
    return result


@router.post("/segments/{segment_id}/kiln-log")
def kiln_log(segment_id: int, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    result = anneal_svc.commit_segment_to_kiln_log(segment_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("reason") or result.get("cuts"))
    return result


@router.get("/runs/{run_id}/curve-summary")
def run_curve_summary(run_id: int, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return anneal_svc.run_curve_summary(run_id)


@router.get("/chronicle")
def chronicle_timeline(limit: int = 50, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return {"items": chronicle.timeline(limit)}


@router.get("/stats")
def stats(authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return anneal_svc.curve_dashboard()