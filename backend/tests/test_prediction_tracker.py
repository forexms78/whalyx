"""AI 추천 채점 — 적중 판정, 수익률, 만기일 종가 고르기, 밀린 행 선택. 외부 호출 없음."""
import os
from datetime import date, timedelta
from unittest import mock

import pytest

os.environ.setdefault("GEMINI_API_KEY", "test")   # gemini 클라이언트가 import 시점에 키를 요구한다 (호출은 안 함)

from backend.services import prediction_tracker as pt

D = date.fromisoformat


@pytest.mark.parametrize("kind,ret,hit", [
    ("buy", 0.01, True), ("buy", 0.0, False), ("buy", -3, False),
    ("sell", -0.01, True), ("sell", 0.0, False), ("sell", 3, False),
    ("watch", 1.0, True), ("watch", -1.0, True), ("watch", 0.99, False), ("watch", 0, False),
])
def test_is_hit(kind, ret, hit):
    assert pt._is_hit(kind, ret) is hit


def test_close_on_or_after_weekend():
    # 2026-12-04(금) 다음 거래일은 12-07(월). 토·일 만기면 월요일 종가.
    closes = [(D("2026-12-03"), 10.0), (D("2026-12-04"), 11.0), (D("2026-12-07"), 12.0)]
    assert pt._close_on_or_after(closes, D("2026-12-05")) == 12.0   # 토
    assert pt._close_on_or_after(closes, D("2026-12-06")) == 12.0   # 일
    assert pt._close_on_or_after(closes, D("2026-12-04")) == 11.0   # 정확히 거래일
    assert pt._close_on_or_after(closes, D("2026-12-08")) is None   # 아직 그 거래일 종가 없음
    assert pt._close_on_or_after([], D("2026-12-02")) is None


class _Query:
    """supabase 체인 흉내 — lte / is_null / order / limit 만 구현"""
    def __init__(self, rows, log):
        self.rows, self.log, self.f, self.n = rows, log, [], None

    def select(self, *_): return self
    def lte(self, col, v): self.f.append(lambda r: r[col] <= v); return self
    def gte(self, col, v): self.f.append(lambda r: r[col] >= v); return self
    def is_(self, col, v): self.f.append(lambda r: r[col] is None); return self
    def order(self, col): self.rows = sorted(self.rows, key=lambda r: r[col]); return self
    def limit(self, n): self.n = n; return self
    def eq(self, col, v): self.f.append(lambda r: r[col] == v); return self

    def update(self, payload): self.payload = payload; return self

    def execute(self):
        if hasattr(self, "payload"):
            for r in self.rows:
                if all(f(r) for f in self.f):
                    r.update(self.payload)
            return mock.Mock(data=None)
        out = [r for r in self.rows if all(f(r) for f in self.f)]
        return mock.Mock(data=out[: self.n] if self.n else out)


class _Sb:
    def __init__(self, rows): self.rows, self.log = rows, []
    def table(self, _): return _Query(self.rows, self.log)


def _row(i, snap, ticker="AAA", kind="buy", entry=100.0, **hit):
    return {"id": i, "snapshot_date": snap, "ticker": ticker, "pick_type": kind,
            "entry_price": entry, "hit_1d": None, "hit_7d": None, "hit_30d": None, **hit}


def _run(rows, closes, today=D("2026-12-10")):
    fake_date = mock.Mock(wraps=date)
    fake_date.today.return_value = today
    with mock.patch.object(pt, "_get_client", return_value=_Sb(rows)), \
         mock.patch.object(pt, "date", fake_date), \
         mock.patch.object(pt, "_fetch_closes", side_effect=lambda t, s, e: closes.get(t, [])):
        return pt.verify_past_predictions()


def test_late_row_graded_with_maturity_close_not_today():
    # 11-01(일) 스냅샷의 7d 만기 = 11-08(일) → 그 뒤 첫 거래일 11-09 종가(120)로 채점, 12-10 가격(150)이 아님
    rows = [_row(1, "2026-11-01", entry=100.0)]
    closes = {"AAA": [(D("2026-11-02"), 105.0), (D("2026-11-06"), 110.0), (D("2026-11-09"), 120.0),
                      (D("2026-12-01"), 130.0), (D("2026-12-09"), 150.0)]}
    res = _run(rows, closes)
    r = rows[0]
    assert res["verified"] == 3
    assert r["price_1d"] == 105.0                     # 만기 11-02(월) 당일 종가
    assert (r["price_7d"], r["ret_7d"], r["hit_7d"]) == (120.0, 20.0, True)
    assert r["price_30d"] == 130.0                    # 만기 12-01 당일 종가


def test_friday_snapshot_1d_uses_next_trading_day():
    # 12-04(금) 스냅샷 1d 만기 12-05(토) → 월요일 12-07 종가. 금요일 종가(=진입가)로 수익률 0 가짜 실패가 나면 안 된다
    rows = [_row(1, "2026-12-04", entry=100.0)]
    closes = {"AAA": [(D("2026-12-04"), 100.0), (D("2026-12-07"), 103.0)]}
    _run(rows, closes)
    assert (rows[0]["price_1d"], rows[0]["ret_1d"], rows[0]["hit_1d"]) == (103.0, 3.0, True)


def test_maturity_close_not_yet_available_is_deferred():
    # 12-05(토) 스냅샷 1d 만기 12-06(일) — 다음 거래일 12-07(월) 종가가 아직 없으면 채점을 미룬다
    rows = [_row(1, "2026-12-05")]
    _run(rows, {"AAA": [(D("2026-12-04"), 100.0)]}, today=D("2026-12-07"))
    assert rows[0]["hit_1d"] is None


def test_stale_unpriceable_row_does_not_block_limit():
    # 만기 후 45일이 지나도 종가가 없는 행(상장폐지 등)은 대상에서 빠져 limit 앞자리를 막지 않는다
    rows = [_row(1, "2026-09-01", ticker="DEAD"), _row(2, "2026-12-01")]
    closes = {"AAA": [(D("2026-12-02"), 101.0)]}
    with mock.patch.object(pt, "VERIFY_BATCH_LIMIT", 1):
        _run(rows, closes)
    assert rows[0]["hit_1d"] is None
    assert rows[1]["hit_1d"] is True


def test_selection_only_matured_and_unverified():
    rows = [
        _row(1, "2026-12-09"),                         # 1d 만기 12-10 (오늘) → 1d 만 대상
        _row(2, "2026-12-10"),                         # 오늘 스냅샷 → 대상 아님
        _row(3, "2026-12-01", hit_1d=True, hit_7d=False),   # 1d·7d 이미 채점, 30d 미만기
        _row(4, "2026-11-01", hit_1d=True, hit_7d=True),    # 30d 만기 12-01 지남 → 30d 만 대상
    ]
    closes = {"AAA": [(D("2026-12-09"), 100.0), (D("2026-12-10"), 101.0), (D("2026-12-01"), 99.0)]}
    res = _run(rows, closes)
    assert res["verified"] == 2
    assert rows[0]["hit_1d"] is True and rows[0]["hit_7d"] is None
    assert rows[1]["hit_1d"] is None
    assert rows[2]["hit_30d"] is None
    assert rows[3]["hit_30d"] is not None and rows[3]["price_30d"] == 99.0


def test_batch_limit_oldest_first():
    # 만기 후 45일 안쪽(11-01~)에 하루 10건씩 250건
    rows = [_row(i, (D("2026-11-01") + timedelta(days=i // 10)).isoformat()) for i in range(250)]
    closes = {"AAA": [(D("2026-11-01") + timedelta(days=i), 101.0) for i in range(40)]}
    with mock.patch.object(pt, "VERIFY_BATCH_LIMIT", 5):
        _run(rows, closes)
    done = [r["id"] for r in rows if r["hit_1d"] is not None]
    assert done == [0, 1, 2, 3, 4]


def test_no_price_leaves_row_pending():
    rows = [_row(1, "2026-11-01")]
    assert _run(rows, {})["verified"] == 0
    assert rows[0]["hit_7d"] is None
