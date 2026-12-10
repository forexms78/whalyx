"""My Lab 읽기는 /mylab/auth 가 준 출입증, /debug 는 관리자 토큰이 맞을 때만 열린다 — 없거나 틀리거나 서버 값이 비어 있으면 401."""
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


def _get(path, token=None):
    headers = {} if token is None else {"X-MyLab-Token": token}
    return client.get(f"/mylab/{path}", headers=headers)


def _login(pw="비번pw%1"):
    r = client.post("/mylab/auth", json={"password": pw})
    assert r.status_code == 200
    return r.json()["token"]


@pytest.mark.parametrize("path", MYLAB_PATHS)
def test_mylab_requires_token(path):
    token = _login()
    assert _get(path).status_code == 401
    assert _get(path, "wrong").status_code == 401
    assert _get(path, token).status_code == 200


def test_password_header_no_longer_opens():
    assert client.get("/mylab/portfolio", headers={"X-MyLab-Password": "비번pw%1".encode()}).status_code == 401


def test_token_expires_after_12h(monkeypatch):
    t = [1_000_000.0]
    monkeypatch.setattr(main.time, "time", lambda: t[0])
    token = _login()
    t[0] += 12 * 3600 - 1
    assert _get("portfolio", token).status_code == 200
    t[0] += 1
    assert _get("portfolio", token).status_code == 401


def test_forged_token_rejected():
    exp, sig = _login().split(".")
    later = str(int(exp) + 10**6)
    for bad in (f"{later}.{sig}", f"{exp}.{sig[:-1]}0" if sig[-1] != "0" else f"{exp}.{sig[:-1]}1",
                f"{exp}.", f".{sig}", "abc.def", "\u00b2.x".encode("latin-1"), f"{exp}.{sig}.x"):
        assert _get("portfolio", bad).status_code == 401, bad


def test_password_change_invalidates_token(monkeypatch):
    token = _login()
    monkeypatch.setattr(mylab, "MYLAB_PASSWORD", "새비번")
    assert _get("portfolio", token).status_code == 401
    assert _get("portfolio", _login("새비번")).status_code == 200


@pytest.mark.parametrize("path", MYLAB_PATHS)
def test_mylab_fails_closed_without_server_password(monkeypatch, path):
    token = _login()
    monkeypatch.setattr(mylab, "MYLAB_PASSWORD", "")
    assert _get(path, token).status_code == 401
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
