"""회고 S&P 500 대비 — spy_ret·hit_vs_spy 계산과 기간별 집계. 외부 호출 없음."""
import os

os.environ.setdefault("GEMINI_API_KEY", "test")   # gemini 클라이언트가 import 시점에 키를 요구한다 (호출은 안 함)

from backend.services import prediction_tracker as pt

# 12-04(금) 100 → 12-07(월) 102 → 12-11(금) 110
SPY = {"2026-12-03": 99.0, "2026-12-04": 100.0, "2026-12-07": 102.0, "2026-12-11": 110.0}


def _row(i, snap, kind, **cols):
    # 기본 저장 시각은 그날 미국장 마감(21:00 UTC) 뒤 — SPY 기준 = 그날(주말이면 직전 거래일) 종가
    base = {"id": i, "ticker": f"T{i}", "pick_type": kind, "snapshot_date": snap, "created_at": f"{snap}T22:00:00+00:00"}
    for h in ("1d", "7d", "30d"):
        base.setdefault(f"ret_{h}", None)
        base.setdefault(f"hit_{h}", None)
    return {**base, **cols}


def test_weekend_snapshot_uses_prior_close_and_on_or_after_maturity():
    # 12-05(토) 스냅샷: 기준 = 직전 거래일 12-04(100), 1d 만기 12-06(일) → 12-07(월) 102, 7d 만기 12-12(토) → 아직 없음
    r = _row(1, "2026-12-05", "buy", ret_1d=1.5, hit_1d=True, ret_7d=5.0, hit_7d=True)
    pt.attach_spy([r], SPY)
    assert r["spy_ret_1d"] == 2.0
    assert r["hit_vs_spy_1d"] is False            # 1.5% 올랐지만 시장 2% → S&P 대비 빗나감
    assert r["spy_ret_7d"] is None and r["hit_vs_spy_7d"] is None
    assert r["spy_ret_30d"] is None               # 미채점


def test_spy_base_is_last_close_before_save_time():
    # 12-07(월) 스냅샷 7d 만기 12-14 → 아직 없음이라 1d(12-08 → 이후 첫 거래일 12-11 110)로 본다
    def spy1d(created_at):
        r = _row(1, "2026-12-07", "buy", ret_1d=1.0, hit_1d=True, created_at=created_at)
        return pt.attach_spy([r], SPY)[0]["spy_ret_1d"]
    assert spy1d("2026-12-07T15:00:00+00:00") == 10.0                # 장 마감 전 저장 → 직전 거래일 12-04(100)
    assert spy1d("2026-12-07T21:30:00.123456+00:00") == 7.84         # 마감 뒤 저장 → 그날 12-07(102)
    assert spy1d("2026-12-07T21:00:00Z") == 7.84                     # 마감 시각 정각은 마감된 것으로
    assert spy1d(None) == 10.0                                       # created_at 없음 → snapshot_date 전날 이전(12-04)
    r = _row(2, "2026-12-03", "buy", ret_1d=1.0, hit_1d=True, created_at="2026-12-03T10:00:00+00:00")
    assert pt.attach_spy([r], SPY)[0]["spy_ret_1d"] is None          # 그 전 종가가 캐시에 없음


def test_buy_sell_judgement_and_watch_excluded():
    rows = [
        _row(1, "2026-12-04", "buy", ret_7d=12.0, hit_7d=True),     # 12-11 110/100 → +10%, 12 > 10
        _row(2, "2026-12-04", "sell", ret_7d=3.0, hit_7d=False),    # 매도는 3% 올라 빗나갔지만 시장(+10%)보다 약함
        _row(3, "2026-12-04", "sell", ret_7d=11.0, hit_7d=False),
        _row(4, "2026-12-04", "watch", ret_7d=12.0, hit_7d=True),
    ]
    pt.attach_spy(rows, SPY)
    assert [r["hit_vs_spy_7d"] for r in rows] == [True, True, False, None]
    assert rows[0]["spy_ret_7d"] == 10.0
    assert rows[3]["spy_ret_7d"] is None


def test_no_spy_data_is_null():
    for spy in (None, {}, {"2026-12-10": 120.0}):   # 없음 / 비었음 / 스냅샷보다 뒤 값만 있음
        r = _row(1, "2026-12-04", "buy", ret_1d=1.0, hit_1d=True)
        pt.attach_spy([r], spy)
        assert r["spy_ret_1d"] is None and r["hit_vs_spy_1d"] is None


def test_horizon_stats_and_split_cases():
    rows = pt.attach_spy([
        _row(1, "2026-12-04", "buy", ret_7d=12.0, hit_7d=True),     # 두 기준 모두 적중
        _row(2, "2026-12-04", "sell", ret_7d=3.0, hit_7d=False),    # 오르면 빗나감 / S&P 대비 적중
        _row(3, "2026-12-04", "buy", ret_7d=4.0, hit_7d=True),      # 오르면 적중 / S&P 대비 빗나감 (id 가 더 커서 최신)
        _row(4, "2026-12-04", "watch", ret_7d=-1.0, hit_7d=True),
        _row(5, "2026-12-04", "buy"),                                # 미채점
    ], SPY)
    s = pt.horizon_stats(rows)["7d"]
    assert s["graded"] == 4 and s["hit_rate"] == 75.0
    assert s["vs_spy_graded"] == 3 and s["hit_vs_spy_rate"] == 66.7     # watch 는 분모에서 빠진다
    assert s["avg_ret"] == 4.5 and s["avg_spy_ret"] == 10.0
    assert s["split_case"] == {"id": 3, "ticker": "T3", "pick_type": "buy", "snapshot_date": "2026-12-04",
                               "horizon": "7d", "ret": 4.0, "spy_ret": 10.0, "hit": True, "hit_vs_spy": False}
    assert s["split_case_opposite"]["id"] == 2

    empty = pt.horizon_stats([])["30d"]
    assert empty == {"graded": 0, "hit_rate": None, "vs_spy_graded": 0, "hit_vs_spy_rate": None,
                     "avg_ret": None, "avg_spy_ret": None, "split_case": None, "split_case_opposite": None}


# ── 주소: 실패 분석 붙이기, 오류 문구 ─────────────────────────
from unittest import mock

from fastapi.testclient import TestClient

from backend.api import main

client = TestClient(main.app)  # with 블록 없이 → lifespan(스케줄러) 안 돈다


class _Q:
    """supabase 체인 흉내 — 어떤 메서드든 자기 자신, execute 는 표에 맞는 행"""
    def __init__(self, data): self.data = data
    def __getattr__(self, _): return lambda *a, **k: self
    def execute(self): return mock.Mock(data=self.data, count=len(self.data))


def test_snapshots_attach_failures_and_spy(monkeypatch):
    tables = {
        "prediction_snapshots": [_row(7, "2026-12-04", "buy", ret_7d=4.0, hit_7d=True)],
        "failure_analyses": [{"snapshot_id": 7, "horizon": "30d", "failure_category": "과열매수",
                              "root_cause": "r", "avoid_rule": "a", "severity": 4, "analyzed_at": "2026-12-09"}],
    }
    monkeypatch.setattr(main, "_sb_review", lambda: mock.Mock(table=lambda t: _Q([dict(x) for x in tables[t]])))
    monkeypatch.setattr(main, "db_get_stale", lambda key: SPY)
    body = client.get("/review/snapshots").json()
    item = body["items"][0]
    assert body["count"] == 1 and "error" not in body
    assert item["spy_ret_7d"] == 10.0 and item["hit_vs_spy_7d"] is False
    assert item["failures"] == [{"horizon": "30d", "failure_category": "과열매수", "root_cause": "r",
                                 "avoid_rule": "a", "severity": 4, "analyzed_at": "2026-12-09"}]


def test_review_errors_hide_exception_text(monkeypatch):
    def _boom(_):
        raise RuntimeError("secret-dsn-detail")
    monkeypatch.setattr(main, "_sb_review", lambda: mock.Mock(table=_boom, from_=_boom))
    for path in ("/review/summary", "/review/snapshots", "/review/weekly-trend"):
        r = client.get(path)
        assert r.status_code == 200
        assert r.json()["error"] == main._REVIEW_ERR and "secret" not in r.text


def test_snapshots_horizon_filter(monkeypatch):
    calls = []

    class _Rec(_Q):
        def __getattr__(self, name):
            if name == "not_":
                calls.append("not_")
                return self
            return lambda *a, **k: (calls.append((name, a)), self)[1]

    monkeypatch.setattr(main, "_sb_review", lambda: mock.Mock(table=lambda t: _Rec([])))
    monkeypatch.setattr(main, "db_get_stale", lambda key: None)
    assert client.get("/review/snapshots?horizon=30d&limit=8").json() == {"items": [], "count": 0}
    i = calls.index("not_")
    assert calls[i + 1] == ("is_", ("hit_30d", "null")) and ("limit", (8,)) in calls
    calls.clear()
    client.get("/review/snapshots")
    assert "not_" not in calls                                        # 파라미터 없으면 예전 그대로
    assert client.get("/review/snapshots?horizon=2d").status_code == 422


class _Pages:
    """select_all 흉내 — range(a, b) 로 자른 행만 준다"""
    def __init__(self, data, log): self.data, self.log, self.cut = data, log, data
    def __getattr__(self, _): return lambda *a, **k: self
    def range(self, a, b):
        self.log.append((a, b)); self.cut = self.data[a:b + 1]; return self
    def execute(self): return mock.Mock(data=self.cut)


def test_select_all_reads_past_row_cap():
    from backend.services.db_cache import select_all
    log = []
    rows = select_all(lambda: _Pages(list(range(2500)), log))
    assert rows == list(range(2500)) and log == [(0, 999), (1000, 1999), (2000, 2999)]
    log.clear()
    assert select_all(lambda: _Pages(list(range(1000)), log)) == list(range(1000)) and len(log) == 2


def test_failure_patterns_read_all_and_latest_rule_wins(monkeypatch):
    # 1,200행(오래된 순) — 상한에 잘리면 마지막(최신) 규칙이 빠진다
    data = [{"failure_category": "과열매수", "avoid_rule": f"r{i}", "severity": 3} for i in range(1200)]
    monkeypatch.setattr(pt, "_get_client", lambda: mock.Mock(table=lambda t: _Pages(data, [])))
    top = pt.get_active_failure_patterns()
    assert top[0]["count"] == 1200 and top[0]["avoid_rule"] == "r1199"


def test_refresh_spy_reports_save_failure(monkeypatch):
    from backend.services import db_cache
    monkeypatch.setattr(pt, "_fetch_closes", lambda *a: [(pt.date(2026, 12, 4), 100.0)])
    monkeypatch.setattr(db_cache, "db_get_stale", lambda key: {})
    monkeypatch.setattr(db_cache, "db_set", lambda key, data: False)
    assert pt.refresh_spy_closes() == 0
    monkeypatch.setattr(db_cache, "db_set", lambda key, data: True)
    assert pt.refresh_spy_closes() == 1
