"""공개 주소 정리 — ETF 상세 DB-Only, /admin/* fail closed, My Lab 대입 제한."""
import pytest
from fastapi.testclient import TestClient

from backend.api import main
from backend.services import etf_launches, mylab, scheduler

client = TestClient(main.app)  # with 블록 없이 → lifespan(스케줄러) 안 돈다


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(mylab, "MYLAB_PASSWORD", "pw")
    monkeypatch.setattr(mylab, "parse_portfolio", lambda: {"ok": True})
    main._AUTH_FAILS.clear()
    yield
    main._AUTH_FAILS.clear()


# ── 1. ETF 신규상장 상세 ─────────────────────────────

def test_etf_launch_detail_miss_is_404_without_live_build(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("라이브 빌드 호출됨")
    monkeypatch.setattr(etf_launches, "build_detail", _boom)
    monkeypatch.setattr(main, "db_get_stale", lambda key: None)
    assert client.get("/etf-launches/us/ABCD").status_code == 404


def test_etf_launch_detail_hit_returns_cache(monkeypatch):
    seen = []
    monkeypatch.setattr(main, "db_get_stale", lambda key: seen.append(key) or {"ticker": "ABCD"})
    r = client.get("/etf-launches/KR/abcd")
    assert r.status_code == 200 and r.json() == {"ticker": "ABCD"}
    assert seen == ["etf_launch_detail_kr_ABCD"]


def test_etf_launch_detail_rejects_unknown_market(monkeypatch):
    monkeypatch.setattr(main, "db_get_stale", lambda key: {"x": 1})
    assert client.get("/etf-launches/jp/ABCD").status_code == 404


# ── 2. /admin/* fail closed ─────────────────────────

ADMIN_PATHS = ["/admin/refresh-etf-signals", "/admin/refresh-daily-signal"]


@pytest.fixture
def _no_refresh(monkeypatch):
    calls = []

    async def _fake():
        calls.append(1)
    monkeypatch.setattr(scheduler, "refresh_etf_signals", _fake)
    monkeypatch.setattr(scheduler, "refresh_daily_signal", _fake)
    monkeypatch.setattr(main, "db_get_stale", lambda key: None)
    return calls


@pytest.mark.parametrize("path", ADMIN_PATHS)
def test_admin_refresh_fails_closed(monkeypatch, _no_refresh, path):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert client.post(path).status_code == 401  # 미설정 → 쿨다운으로 열리지 않는다
    assert client.post(path, headers={"X-Admin-Token": ""}).status_code == 401
    monkeypatch.setenv("ADMIN_TOKEN", "tok")
    assert client.post(path, headers={"X-Admin-Token": "nope"}).status_code == 401
    assert _no_refresh == []
    assert client.post(path, headers={"X-Admin-Token": "tok"}).status_code == 200
    assert _no_refresh == [1]


# ── 4. My Lab 대입 제한 ─────────────────────────────

def _auth(pw, ip="1.1.1.1"):
    return client.post("/mylab/auth", json={"password": pw}, headers={"X-Forwarded-For": f"{ip}, 10.0.0.1"})


def test_auth_locks_after_5_failures_per_ip():
    for _ in range(5):
        assert _auth("wrong").status_code == 401
    assert _auth("wrong").status_code == 429
    assert _auth("pw").status_code == 429  # 잠긴 동안엔 맞는 비밀번호도 막는다
    assert _auth("pw", ip="2.2.2.2").status_code == 200  # 다른 IP 는 영향 없음


def test_success_clears_counter():
    for _ in range(4):
        _auth("wrong")
    assert _auth("pw").status_code == 200
    for _ in range(5):
        assert _auth("wrong").status_code == 401  # 성공으로 지워졌으니 다시 5회까지


def test_window_expires(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(main.time, "time", lambda: t[0])
    for _ in range(5):
        _auth("wrong")
    assert _auth("pw").status_code == 429
    t[0] += 601
    assert _auth("pw").status_code == 200


def test_reads_ignore_rate_limit():
    """합산 상한이 찬 상태(로그인 429)에서도 이미 받은 출입증으로는 읽힌다 — 주인 읽기가 공격에 막히지 않게"""
    token = _auth("pw").json()["token"]
    for i in range(30):
        _auth("nope", ip=f"10.1.{i}.1")
    assert _auth("pw", ip="4.4.4.4").status_code == 429
    r = client.get("/mylab/portfolio", headers={"X-MyLab-Token": token, "X-Forwarded-For": "4.4.4.4"})
    assert r.status_code == 200
    assert client.get("/mylab/portfolio", headers={"X-MyLab-Token": "1.x"}).status_code == 401  # 틀린 출입증도 세지 않는다
    assert len(main._AUTH_FAILS["*"]) == 30


def test_global_cap_blocks_rotating_ips():
    """IP 를 바꿔 가며 틀려도 전체 합산 30회에서 막힌다"""
    for i in range(30):
        r = client.post("/mylab/auth", json={"password": "nope"}, headers={"X-Forwarded-For": f"10.0.{i}.1"})
        assert r.status_code == 401
    r = client.post("/mylab/auth", json={"password": "nope"}, headers={"X-Forwarded-For": "10.9.9.9"})
    assert r.status_code == 429
