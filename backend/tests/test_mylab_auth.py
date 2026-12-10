"""My Lab 읽기·/debug 는 비밀값 헤더가 맞을 때만 열린다 — 없거나 틀리거나 서버 값이 비어 있으면 401."""
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from backend.api import main
from backend.services import mylab

client = TestClient(main.app)  # with 블록 없이 → lifespan(스케줄러) 안 돈다

MYLAB_PATHS = ["portfolio", "analyses", "analyses/a.md", "rebalance", "snapshots", "snapshots/2026-12-01.md"]


@pytest.fixture(autouse=True)
def _no_github(monkeypatch):
    monkeypatch.setattr(mylab, "MYLAB_PASSWORD", "비번pw%1")
    for fn in ("parse_portfolio", "get_latest_rebalance"):
        monkeypatch.setattr(mylab, fn, lambda: {"ok": True})
    for fn in ("list_analyses", "list_snapshots"):
        monkeypatch.setattr(mylab, fn, lambda: [])
    for fn in ("get_analysis_content", "get_snapshot_content"):
        monkeypatch.setattr(mylab, fn, lambda name: {"content": ""})


def _get(path, pw=None):
    headers = {} if pw is None else {"X-MyLab-Password": quote(pw)}
    return client.get(f"/mylab/{path}", headers=headers)


@pytest.mark.parametrize("path", MYLAB_PATHS)
def test_mylab_requires_password(path):
    assert _get(path).status_code == 401
    assert _get(path, "wrong").status_code == 401
    assert _get(path, "비번pw%1").status_code == 200


@pytest.mark.parametrize("path", MYLAB_PATHS)
def test_mylab_fails_closed_without_server_password(monkeypatch, path):
    monkeypatch.setattr(mylab, "MYLAB_PASSWORD", "")
    assert _get(path, "").status_code == 401


def test_auth_endpoint_still_checks_body():
    assert client.post("/mylab/auth", json={"password": "비번pw%1"}).status_code == 200
    assert client.post("/mylab/auth", json={"password": "wrong"}).status_code == 401
    assert client.post("/mylab/auth", json={"password": 123}).status_code == 401


@pytest.mark.parametrize("path", ["/debug/env", "/debug/kis", "/debug/kis-vs-yahoo", "/debug/gemini"])
def test_debug_requires_admin_token(monkeypatch, path):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert client.get(path, headers={"X-Admin-Token": ""}).status_code == 401  # 미설정 → 거부
    monkeypatch.setenv("ADMIN_TOKEN", "tok")
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-Admin-Token": "nope"}).status_code == 401


def test_debug_env_opens_with_admin_token(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "tok")
    assert client.get("/debug/env", headers={"X-Admin-Token": "tok"}).status_code == 200
