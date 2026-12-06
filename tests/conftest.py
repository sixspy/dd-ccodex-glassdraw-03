from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
TEST_DB = str(ROOT / "data" / "test_glassdraw.db")

# 在任何 backend 模块被导入之前锁定数据库路径，避免与 test_smoke 互相踩踏。
os.environ.setdefault("GLASSDRAW_DB", TEST_DB)

from backend.db.connection import fetch_all, fetch_one, get_connection, reset_database  # noqa: E402
from backend.main import app  # noqa: E402


@pytest.fixture()
def client() -> TestClient:
    # 不使用 with 触发 lifespan：断点夹具要保持“被写错时的原始状态”，由服务层按需撤回。
    return TestClient(app)


@pytest.fixture()
def token(client: TestClient, fresh_db) -> str:
    r = client.post("/api/v1/auth/login", json={"username": "op01", "password": "op01"})
    assert r.status_code == 200
    return r.json()["token"]


@pytest.fixture()
def fresh_db():
    reset_database()
    return None


@pytest.fixture()
def c19(fresh_db):
    conn = get_connection()
    try:
        run = fetch_one(conn, "SELECT * FROM furnace_runs WHERE run_code = 'C-19'")
        assert run, "断点夹具须含机次 C-19"
        seg = fetch_one(
            conn,
            "SELECT * FROM anneal_curves WHERE run_id = ? AND segment_no = 3",
            (run["id"],),
        )
        assert seg, "机次 C-19 须含第三段"
        return {"run": run, "segment": seg}
    finally:
        conn.close()


__all__ = ["client", "token", "fresh_db", "c19", "fetch_all", "fetch_one", "get_connection"]
