"""Gemini 호출 예산 — 묶음 응답 파서, 누락 항목 폴백(직전 값 유지), 태평양 시간 하루 상한 동작.
외부 호출은 전부 monkeypatch (실제 API 호출 없음)."""
import os
from unittest import mock

import pytest

os.environ.setdefault("GEMINI_API_KEY", "test-key")  # gemini.py 가 import 시점에 클라이언트를 만든다
from backend.services import ai_summary, etf_launches, today_picks  # noqa: E402
from backend.utils import gemini  # noqa: E402


def test_parse_json_list_variants():
    arr = '[{"id": "A", "insight": "x"}, {"id": "B", "insight": "y"}]'
    assert [r["id"] for r in gemini.parse_json_list(arr)] == ["A", "B"]
    assert len(gemini.parse_json_list('```json\n' + arr + '\n```')) == 2      # 코드블록
    assert len(gemini.parse_json_list('{"items": ' + arr + '}')) == 2          # 객체로 감싼 경우
    assert gemini.parse_json_list('[1, {"id": "A"}]') == [{"id": "A"}]         # dict 아닌 원소 제외
    for bad in ("", "no json", '[{"id": "A",'):
        with pytest.raises(ValueError):
            gemini.parse_json_list(bad)


def test_batch_insights_falls_back_per_item(monkeypatch):
    blocks = {"A": "a", "B": "b", "C": "c"}
    fallback = {"A": "fa", "B": "fb", "C": "fc"}
    # B 누락, C 는 빈 문자열 -> 둘 다 폴백, A 만 응답값
    monkeypatch.setattr(ai_summary, "call_gemini",
                        lambda *a, **k: '[{"id": "A", "insight": "ok"}, {"id": "C", "insight": ""}]')
    assert ai_summary._batch_insights("t", blocks, fallback) == {"A": "ok", "B": "fb", "C": "fc"}

    # 파싱 불가 응답 / 호출 예외(상한 초과 포함) -> 전부 폴백
    monkeypatch.setattr(ai_summary, "call_gemini", lambda *a, **k: "깨진 응답")
    assert ai_summary._batch_insights("t", blocks, fallback) == fallback

    def boom(*a, **k):
        raise gemini.GeminiDailyLimitError("limit")
    monkeypatch.setattr(ai_summary, "call_gemini", boom)
    assert ai_summary._batch_insights("t", blocks, fallback) == fallback


def test_failed_batch_keeps_previous_values(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(ai_summary, "call_gemini", boom)
    # 인사이트: 직전 캐시 값이 있으면 유지, 없을 때만 '분석 중'
    out = ai_summary.generate_stock_insights([
        {"ticker": "A", "name": "A사", "change_pct": 1.0, "news_titles": [], "prev_insight": "직전 분석"},
        {"ticker": "B", "name": "B사", "change_pct": -1.0, "news_titles": [], "prev_insight": None},
    ])
    assert out == {"A": "직전 분석", "B": "B사 종목 분석 중입니다."}

    # ETF 카드 한줄: 묶음 실패면 직전 목록 캐시의 같은 티커 한줄을 이어받는다
    monkeypatch.setattr(etf_launches, "_gemini_oneliners", lambda items: {})
    monkeypatch.setattr(etf_launches, "db_get", lambda key, ttl: {
        "recent": [{"ticker": "AAA", "ai_oneliner": "이전 한줄"}], "upcoming": []})
    recent = [{"ticker": "aaa", "status": "recent"}, {"ticker": "BBB", "status": "recent"}]
    etf_launches._apply_gemini_oneliners([[], recent], 8, "k")
    assert [it["ai_oneliner"] for it in recent] == ["이전 한줄", ""]

    # 추천 이유: 응답 값이 null 이면 'None' 이 아니라 폴백
    monkeypatch.setattr(today_picks, "call_gemini", lambda *a, **k: '[{"id": "A", "reason": null}]')
    row = {"ticker": "A", "name": "A", "momentum": 1.0, "sentiment": 0.0, "volume_ratio": 1.0, "pick_type": "buy"}
    assert today_picks._gemini_reasons([row]) == {"A": "데이터 분석 중"}


def test_daily_limit_blocks_call_and_resets_next_day(monkeypatch):
    fake = mock.Mock()
    fake.models.generate_content.return_value = mock.Mock(text=" ok ")
    monkeypatch.setattr(gemini, "_client", fake)
    monkeypatch.setattr(gemini, "MOCK_MODE", False)
    monkeypatch.setattr(gemini, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(gemini, "_DAILY_LIMIT", 2)
    monkeypatch.setattr(gemini, "_usage", {"day": "", "n": 0})

    assert gemini.call_gemini("p") == "ok"
    assert gemini.call_gemini("p") == "ok"
    with pytest.raises(gemini.GeminiDailyLimitError):
        gemini.call_gemini("p")
    assert fake.models.generate_content.call_count == 2          # 3번째는 API 를 부르지 않는다
    assert fake.models.generate_content.call_args.kwargs["model"] == gemini._MODEL

    # 카운터 날짜는 태평양 시간 기준 (Google RPD 리셋 시각)
    assert gemini._usage["day"] == gemini.datetime.now(gemini._RPD_TZ).strftime("%Y-%m-%d")
    gemini._usage["day"] = "1999-01-01"                          # 날짜가 바뀌면 카운터 리셋
    assert gemini.call_gemini("p") == "ok"


def test_etf_detail_reuse_rules(monkeypatch):
    """7일 재사용은 해설 있음 + 상태 같음 + (상장이면 구성종목 있음)일 때만 — 아니면 다시 만든다"""
    import asyncio
    from backend.services import scheduler
    cases = {
        "KEEP": {"ai_explanation": "x", "status": "recent", "holdings": [{"name": "a"}]},
        "NOEXP": {"ai_explanation": "", "status": "recent", "holdings": [{"name": "a"}]},
        "WASUP": {"ai_explanation": "x", "status": "upcoming", "holdings": []},
        "NOHOLD": {"ai_explanation": "x", "status": "recent", "holdings": []},
    }
    from backend.services import etf_launches, db_cache
    built = []
    items = [{"ticker": t, "status": "recent"} for t in cases]
    monkeypatch.setattr(etf_launches, "collect_us_launches", lambda: {"upcoming": [], "recent": [{"ticker": "KEEP"}], "_raw_top": items})
    monkeypatch.setattr(db_cache, "db_set", lambda k, v: None)
    monkeypatch.setattr(db_cache, "db_get", lambda k, ttl=None: cases.get(k.rsplit("_", 1)[-1]))
    monkeypatch.setattr(db_cache, "db_get_stale", lambda k: None)
    monkeypatch.setattr(etf_launches, "build_detail", lambda m, t, it: built.append(t) or {"ai_explanation": "new"})
    asyncio.run(scheduler._refresh_etf_launches("us"))
    assert sorted(built) == ["NOEXP", "NOHOLD", "WASUP"]
