"""AI 추천 회고·자기학습 트래커

비대칭 학습 루프:
  [1] save_snapshot                — today_picks 직후 호출, 진입가/근거 보존
  [2] verify_past_predictions      — 매일 새벽, 만기 지난 미채점분(밀린 것 포함) 만기 종가로 hit 판정
  [3] analyze_failures             — 빗나간 케이스만 Gemini로 root_cause+avoid_rule 생성
  [4] get_active_failure_patterns  — 다음 today_picks 생성 시 회피 규칙 + score 페널티 주입

판정 기준 (1B - 느슨):
  buy   : ret > 0     → hit
  sell  : ret < 0     → hit
  watch : abs(ret) ≥ 1 → hit

페널티 (2B):
  각 종목에 대해 매칭되는 failure_category 수만큼 raw_score × 0.7^N
"""
import logging
import time
import json
import re
from datetime import datetime, date, time, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

from backend.services.db_cache import _get_client, select_all
from backend.utils.gemini import call_gemini

logger = logging.getLogger(__name__)

# 회피 규칙 매칭 — failure_category가 어떤 입력 조건을 의미하는지 하드코딩
# raw_score 페널티 적용 시 사용. Gemini는 자유 카테고리를 생성하지만,
# 페널티는 아래 정의된 카테고리에만 적용된다.
PATTERN_MATCHERS = {
    "과열매수":      lambda p: p.get("pick_type") == "buy"  and (p.get("momentum_30d") or 0) >= 25,
    "역추세진입":    lambda p: p.get("pick_type") == "buy"  and (p.get("momentum_30d") or 0) < -10,
    "감성무시":      lambda p: p.get("pick_type") == "buy"  and (p.get("sentiment") or 0) <= -0.3,
    "급락추격매도":  lambda p: p.get("pick_type") == "sell" and (p.get("momentum_30d") or 0) < -20,
    "변동성무시":    lambda p: abs((p.get("volume_ratio") or 1) - 1) > 2.0,
}

PENALTY_FACTOR = 0.7  # 매칭 패턴당 raw_score 곱셈 페널티
ACTIVE_LESSON_LOOKBACK_DAYS = 30
ACTIVE_LESSON_TOP_N = 3


# ─────────────────────────────────────────────────────────────
# 1. 스냅샷 저장 — today_picks 직후 호출
# ─────────────────────────────────────────────────────────────

def save_snapshot(picks_result: dict) -> int:
    """today_picks 결과를 prediction_snapshots 테이블에 INSERT.
    picks_result: {"buy": [...], "sell": [...], "watch": [...], "generated_at": "..."}
    각 카드: {ticker, name, price, momentum_30d, sentiment, volume_ratio, raw_score, reason}
    Returns: 저장된 row 수
    """
    sb = _get_client()
    if not sb:
        return 0

    today = date.today().isoformat()
    rows = []
    for pick_type in ("buy", "sell", "watch"):
        for card in picks_result.get(pick_type, []):
            ticker = card.get("ticker")
            price = card.get("price")
            if not ticker or price is None:
                continue
            rows.append({
                "snapshot_date": today,
                "ticker":        ticker,
                "pick_type":     pick_type,
                "entry_price":   float(price),
                # 같은 날 다시 저장하면 진입가가 덮이므로 저장 시각도 같이 갱신 — SPY 기준일(_spy_base)이 진입가 시점을 따른다
                "created_at":    datetime.now(timezone.utc).isoformat(),
                "momentum_30d":  card.get("momentum_30d"),
                "sentiment":     card.get("sentiment"),
                "volume_ratio":  card.get("volume_ratio"),
                "raw_score":     card.get("raw_score"),
                "ai_reason":     (card.get("reason") or "")[:500],
            })

    if not rows:
        return 0

    try:
        # 같은 날·같은 종목·같은 타입 중복 방지 — UNIQUE 제약이 있으므로 on_conflict 사용
        sb.table("prediction_snapshots").upsert(
            rows, on_conflict="snapshot_date,ticker,pick_type"
        ).execute()
        logger.info(f"[prediction_tracker] 스냅샷 저장: {len(rows)}건 ({today})")
        return len(rows)
    except Exception as e:
        logger.error(f"[prediction_tracker] 스냅샷 저장 실패: {e}")
        return 0


# ─────────────────────────────────────────────────────────────
# 2. 검증 — 매일 새벽 실행
# ─────────────────────────────────────────────────────────────

def _fetch_closes(ticker: str, start: date, end: date) -> list[tuple[date, float]]:
    """Yahoo Finance chart API로 [start, end] 일봉 종가 조회 → [(거래일, 종가)] 오름차순.
    거래일은 거래소 시간대(meta.gmtoffset) 기준. 실패하면 빈 리스트."""
    import requests
    try:
        p1 = int(datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc).timestamp())
        p2 = int(datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc).timestamp())
        url = f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&period1={p1}&period2={p2}"
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
        r.raise_for_status()
        result = r.json()["chart"]["result"][0]
        off = result["meta"].get("gmtoffset") or 0
        closes = result["indicators"]["quote"][0]["close"]
        return [
            (datetime.fromtimestamp(ts + off, tz=timezone.utc).date(), round(float(c), 4))
            for ts, c in zip(result["timestamp"], closes) if c is not None
        ]
    except Exception:
        return []


def _close_on_or_after(closes: list[tuple[date, float]], target: date) -> float | None:
    """만기 종가 = 만기일 당일 또는 그 이후 첫 거래일 종가. 아직 없으면 None(다음 회차에 채점).
    직전 거래일 종가를 쓰면 금·토·일 스냅샷의 1d 만기가 진입가와 같은 종가가 돼 수익률 0 으로 채점된다."""
    best = None
    for d, c in closes:
        if d >= target and (best is None or d < best[0]):
            best = (d, c)
    return best[1] if best else None


def _is_hit(pick_type: str, ret_pct: float) -> bool:
    """적중 판정 (1B - 느슨, 양수면 적중)"""
    if pick_type == "buy":
        return ret_pct > 0
    if pick_type == "sell":
        return ret_pct < 0
    # watch — 변동폭 1% 이상이면 적중
    return abs(ret_pct) >= 1.0


VERIFY_BATCH_LIMIT = 200  # horizon당 한 회차 채점 상한 — 오래 밀린 경우 며칠에 나눠 따라잡는다
VERIFY_GIVEUP_DAYS = 45   # 만기 후 이 일수가 지나도 미채점이면(상장폐지 등 종가 없음) 포기 — 오래된 순 limit 앞자리를 막지 않게
ANALYZE_MATURITY_DAYS = 30  # 실패 분석은 만기일이 이 일수 안인 것만 (밀려서 늦게 채점된 옛 건 제외)


def verify_past_predictions() -> dict:
    """hit_*d 컬럼이 NULL이고 만기(snapshot_date + N일)가 지난 스냅샷을 검증 (만기 후 VERIFY_GIVEUP_DAYS일 이내).
    서버가 꺼져 있던 날의 만기분도 다음 실행에서 채점된다.
    가격은 오늘 가격이 아니라 만기일(주말·휴장이면 그 이후 첫 거래일) 종가 — 아직 없으면 다음 회차로 미룬다.
    잡은 UTC 22:00(미 장 마감 뒤)에 돌아 당일 일봉도 확정 종가다."""
    sb = _get_client()
    if not sb:
        return {"verified": 0}

    today = date.today()
    horizons = [(1, "1d"), (7, "7d"), (30, "30d")]
    total_verified = 0

    # ticker → [(snapshot_id, horizon_label, pick_type, entry_price, maturity_date), ...]
    candidates: dict[str, list[tuple[int, str, str, float, date]]] = {}

    for days, label in horizons:
        cutoff = (today - timedelta(days=days)).isoformat()
        giveup = (today - timedelta(days=days + VERIFY_GIVEUP_DAYS)).isoformat()
        try:
            r = sb.table("prediction_snapshots") \
                .select("id,ticker,pick_type,entry_price,snapshot_date") \
                .lte("snapshot_date", cutoff) \
                .gte("snapshot_date", giveup) \
                .is_(f"hit_{label}", "null") \
                .order("snapshot_date") \
                .limit(VERIFY_BATCH_LIMIT) \
                .execute()
            for row in (r.data or []):
                maturity = date.fromisoformat(row["snapshot_date"]) + timedelta(days=days)
                candidates.setdefault(row["ticker"], []).append((
                    row["id"], label, row["pick_type"], float(row["entry_price"]), maturity
                ))
        except Exception as e:
            logger.error(f"[prediction_tracker] 만기 조회 실패 ({label}): {e}")

    if not candidates:
        return {"verified": 0}

    # 종목별 종가 병렬 조회 — 가장 이른 만기일부터 오늘까지 (만기가 주말·연휴면 그 뒤 첫 거래일을 찾는다)
    closes: dict[str, list[tuple[date, float]]] = {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {}
        for t, jobs in candidates.items():
            futs[ex.submit(_fetch_closes, t, min(j[4] for j in jobs), today)] = t
        for fut in as_completed(futs):
            closes[futs[fut]] = fut.result()

    # 업데이트
    for ticker, jobs in candidates.items():
        for snapshot_id, label, pick_type, entry, maturity in jobs:
            px = _close_on_or_after(closes.get(ticker, []), maturity)
            if px is None:
                continue
            try:
                ret_pct = round((px - entry) / entry * 100, 2)
                update = {
                    f"price_{label}": px,
                    f"ret_{label}":   ret_pct,
                    f"hit_{label}":   _is_hit(pick_type, ret_pct),
                }
                sb.table("prediction_snapshots").update(update).eq("id", snapshot_id).execute()
                total_verified += 1
            except Exception as e:
                logger.error(f"[prediction_tracker] 업데이트 실패 (id={snapshot_id}, {label}): {e}")

    logger.info(f"[prediction_tracker] 검증 완료: {total_verified}건")
    return {"verified": total_verified}


# ─────────────────────────────────────────────────────────────
# 2-1. S&P 500(SPY) 대비 — 컬럼 저장 없이 읽을 때 계산
# ─────────────────────────────────────────────────────────────

SPY_CACHE_KEY = "spy_closes"   # api_cache: {"YYYY-MM-DD": 종가}
SPY_FETCH_DAYS = 400           # 한 번에 받는 기간 — 기존 캐시와 합쳐 옛 날짜도 남긴다
HORIZON_DAYS = {"1d": 1, "7d": 7, "30d": 30}
# ponytail: 미국장 마감 16:00 ET 를 21:00 UTC(겨울 시간)로 근사 — 서머타임(20:00 UTC)·조기 마감일엔 그 사이 저장분이 하루 앞 종가를 쓴다.
# 정확히 하려면 zoneinfo("America/New_York") 16:00 으로 바꾼다(slim 이미지는 tzdata 필요).
SPY_CLOSE_UTC = time(21, 0)


def refresh_spy_closes() -> int:
    """SPY 일봉 종가를 api_cache 에 저장(기존 값과 합침). 스케줄러 전용 — 요청 경로에서 부르지 않는다.
    받기에 실패하면 캐시를 건드리지 않는다. Returns: 저장한 날짜 수(실패 0)."""
    from backend.services.db_cache import db_get_stale, db_set
    today = date.today()
    closes = _fetch_closes("SPY", today - timedelta(days=SPY_FETCH_DAYS), today)
    if not closes:
        logger.warning("[prediction_tracker] SPY 종가 조회 실패 — 캐시 유지")
        return 0
    merged = {**(db_get_stale(SPY_CACHE_KEY) or {}), **{d.isoformat(): c for d, c in closes}}
    if not db_set(SPY_CACHE_KEY, merged):
        logger.warning("[prediction_tracker] SPY 종가 저장 실패 — 캐시 유지")
        return 0
    return len(merged)


def _spy_base(closes: list[tuple[date, float]], row: dict) -> float | None:
    """진입 기준 SPY 종가 = 추천을 저장한 시각(created_at) 전에 마감된 마지막 거래일 종가. 없으면 None.
    종목 진입가(entry_price)는 저장 순간의 Yahoo 일봉 마지막 값 — 장 마감 전이면 전 거래일 종가(장중이면 그 시각 가격),
    마감 뒤면 그날 종가 — 라서 SPY 도 그 시각에 확정돼 있던 종가로 맞춘다.
    snapshot_date 는 서버(UTC) date.today() 라 미국장 마감 전 저장분에 당일 종가를 쓰면 하루 늦는다.
    created_at 이 없으면 snapshot_date 0시(UTC) 전, 즉 전날 이전 마지막 거래일 종가로 근사한다."""
    ca = row.get("created_at")
    cutoff = (datetime.fromisoformat(ca.replace("Z", "+00:00")) if ca
              else datetime.combine(date.fromisoformat(row["snapshot_date"]), time.min, timezone.utc))
    best = None
    for d, c in closes:   # 오름차순
        if datetime.combine(d, SPY_CLOSE_UTC, timezone.utc) > cutoff:
            break
        best = c
    return best


def attach_spy(rows: list[dict], spy: dict | None) -> list[dict]:
    """채점된 행마다 spy_ret_{h}(%)·hit_vs_spy_{h} 를 붙인다(rows 를 그대로 고쳐 돌려준다).
    spy_ret = (만기일 당일 또는 이후 첫 거래일 SPY 종가) / (저장 시각 전에 마감된 마지막 SPY 종가, _spy_base) - 1, ret_{h} 와 같은 % 단위.
    만기일은 종목 채점과 같이 snapshot_date + N일.
    hit_vs_spy: 매수 ret > spy_ret, 매도 ret < spy_ret. 관심(watch)·미채점·SPY 값 없음은 둘 다 None.
    ponytail: 요청마다 전 행 계산(행 수백 × SPY 수백 일). 수천 행이 넘으면 채점 때 spy_ret 컬럼으로 저장한다."""
    closes = sorted((date.fromisoformat(k), float(v)) for k, v in (spy or {}).items())
    for r in rows:
        snap = date.fromisoformat(r["snapshot_date"])
        base = _spy_base(closes, r) if r.get("pick_type") in ("buy", "sell") else None
        for h, days in HORIZON_DAYS.items():
            spy_ret = hit_vs = None
            ret = r.get(f"ret_{h}")
            if base and ret is not None:
                px = _close_on_or_after(closes, snap + timedelta(days=days))
                if px is not None:
                    spy_ret = round((px / base - 1) * 100, 2)
                    hit_vs = float(ret) > spy_ret if r["pick_type"] == "buy" else float(ret) < spy_ret
            r[f"spy_ret_{h}"], r[f"hit_vs_spy_{h}"] = spy_ret, hit_vs
    return rows


def _pct(n: int, d: int) -> float | None:
    return round(n / d * 100, 1) if d else None


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 2) if xs else None


def _split_case(r: dict | None, h: str) -> dict | None:
    if not r:
        return None
    return {"id": r.get("id"), "ticker": r["ticker"], "pick_type": r["pick_type"], "snapshot_date": r["snapshot_date"],
            "horizon": h, "ret": float(r[f"ret_{h}"]), "spy_ret": r[f"spy_ret_{h}"],
            "hit": r[f"hit_{h}"], "hit_vs_spy": r[f"hit_vs_spy_{h}"]}


def horizon_stats(rows: list[dict]) -> dict:
    """attach_spy 를 거친 행 → 기간별 집계 + 두 기준이 갈린 최근 사례.
    hit_rate·avg_ret 은 채점된 전 행(관심 포함), hit_vs_spy_rate·avg_spy_ret 은 S&P 비교가 된 매수·매도 행만 분모로 쓴다.
    split_case: 두 기준(hit, hit_vs_spy)이 다른 가장 최근 행, split_case_opposite: 그와 반대 방향으로 갈린 가장 최근 행."""
    recent = sorted(rows, key=lambda r: (r["snapshot_date"], r.get("id") or 0), reverse=True)
    out = {}
    for h in HORIZON_DAYS:
        hit, vs = f"hit_{h}", f"hit_vs_spy_{h}"
        graded = [r for r in rows if r.get(hit) is not None]
        compared = [r for r in graded if r.get(vs) is not None]
        split = [r for r in recent if r.get(hit) is not None and r.get(vs) is not None and r[hit] != r[vs]]
        first = split[0] if split else None
        opposite = next((r for r in split if r[hit] != first[hit]), None) if first else None
        out[h] = {
            "graded":          len(graded),
            "hit_rate":        _pct(sum(1 for r in graded if r[hit]), len(graded)),
            "vs_spy_graded":   len(compared),
            "hit_vs_spy_rate": _pct(sum(1 for r in compared if r[vs]), len(compared)),
            "avg_ret":         _avg([float(r[f"ret_{h}"]) for r in graded if r.get(f"ret_{h}") is not None]),
            "avg_spy_ret":     _avg([r[f"spy_ret_{h}"] for r in compared]),
            "split_case":          _split_case(first, h),
            "split_case_opposite": _split_case(opposite, h),
        }
    return out


# ─────────────────────────────────────────────────────────────
# 3. 실패 분석 — Gemini 호출, 빗나간 케이스만
# ─────────────────────────────────────────────────────────────

_FAILURE_SYSTEM = (
    "너는 투자 추천 시스템의 자기 회고를 담당하는 분석가다. "
    "빗나간 추천을 받으면 그 원인을 진단하고 다음에 같은 실수를 피할 회피 규칙을 작성한다. "
    "출력은 항상 한국어 JSON 객체 1개이며, 마크다운 코드펜스를 사용하지 않는다."
)


def _strip_json(text: str) -> str:
    """Gemini 응답에서 ```json ... ``` 같은 코드펜스 제거"""
    text = text.strip()
    m = re.search(r"\{[\s\S]*\}", text)
    return m.group(0) if m else text


def _analyze_one(row: dict, horizon: str, ret_pct: float) -> dict | None:
    """단일 빗나간 추천 → Gemini로 카테고리·원인·회피규칙 생성"""
    prompt = (
        f"빗나간 추천:\n"
        f"- 종목: {row['ticker']}\n"
        f"- 타입: {row['pick_type']}\n"
        f"- 추천일: {row['snapshot_date']}\n"
        f"- 검증 기간: {horizon}\n"
        f"- 진입가 → 현재가: {row['entry_price']} → {row.get(f'price_{horizon}')}\n"
        f"- 실제 수익률: {ret_pct:+.2f}%\n"
        f"- 진입 시점 지표:\n"
        f"  · 30일 모멘텀: {row.get('momentum_30d')}%\n"
        f"  · 뉴스 감성:   {row.get('sentiment')}\n"
        f"  · 거래량 비율: {row.get('volume_ratio')}x\n"
        f"- 당시 추천 이유: {row.get('ai_reason')}\n\n"
        "다음 JSON 구조로만 답해라:\n"
        "{\n"
        '  "failure_category": "과열매수" 또는 "역추세진입" 또는 "감성무시" 또는 "급락추격매도" 또는 "변동성무시" 또는 "거시이벤트누락" 또는 "기타",\n'
        '  "root_cause": "왜 틀렸는지 2~3문장",\n'
        '  "avoid_rule": "다음에 이런 패턴이 보이면 어떻게 할지 1문장 규칙",\n'
        '  "severity": 1~5 정수 (손실 크기·재현 가능성 기반)\n'
        "}"
    )
    try:
        text = call_gemini(prompt, system=_FAILURE_SYSTEM, retries=2)
        data = json.loads(_strip_json(text))
        return {
            "failure_category": str(data.get("failure_category", "기타"))[:40],
            "root_cause":       str(data.get("root_cause", ""))[:600],
            "avoid_rule":       str(data.get("avoid_rule", ""))[:300],
            "severity":         max(1, min(5, int(data.get("severity", 3)))),
        }
    except Exception as e:
        logger.warning(f"[prediction_tracker] 실패분석 파싱 오류 ({row['ticker']}/{horizon}): {e}")
        return None


def analyze_failures(limit_per_horizon: int = 10) -> dict:
    """검증 완료된 빗나간 스냅샷 중 아직 분석되지 않은 것을 Gemini로 처리.
    horizon별로 최대 limit_per_horizon건만 — 토큰·시간 절약."""
    sb = _get_client()
    if not sb:
        return {"analyzed": 0}

    analyzed = 0
    today = date.today()
    for horizon, days in (("1d", 1), ("7d", 7), ("30d", 30)):
        # 만기일(snapshot_date + days)이 최근 ANALYZE_MATURITY_DAYS일 안인 것만 — 밀린 옛 건은 채점만 하고 분석 제외
        oldest = (today - timedelta(days=days + ANALYZE_MATURITY_DAYS)).isoformat()
        hit_col = f"hit_{horizon}"
        ret_col = f"ret_{horizon}"
        try:
            # 빗나간 케이스 (hit=false) + 아직 분석 안 된 (failure_analyses에 없음) 추출
            # SQL: snapshots LEFT JOIN failure_analyses USING horizon WHERE hit=false AND analysis IS NULL
            # Supabase Python SDK는 JOIN 직접 지원이 약하므로 2-step 조회로 처리
            r = sb.table("prediction_snapshots") \
                .select("*") \
                .eq(hit_col, False) \
                .gte("snapshot_date", oldest) \
                .order("snapshot_date", desc=True) \
                .limit(limit_per_horizon * 3) \
                .execute()
            candidates = r.data or []
            if not candidates:
                continue

            # 이미 분석된 snapshot_id 조회
            ids = [c["id"] for c in candidates]
            existing = sb.table("failure_analyses") \
                .select("snapshot_id") \
                .in_("snapshot_id", ids) \
                .eq("horizon", horizon) \
                .execute()
            done_ids = {row["snapshot_id"] for row in (existing.data or [])}

            pending = [c for c in candidates if c["id"] not in done_ids][:limit_per_horizon]
            for row in pending:
                ret_pct = row.get(ret_col)
                if ret_pct is None:
                    continue
                result = _analyze_one(row, horizon, float(ret_pct))
                if not result:
                    continue
                try:
                    sb.table("failure_analyses").insert({
                        "snapshot_id":      row["id"],
                        "horizon":          horizon,
                        "failure_category": result["failure_category"],
                        "root_cause":       result["root_cause"],
                        "avoid_rule":       result["avoid_rule"],
                        "severity":         result["severity"],
                        "active":           True,
                    }).execute()
                    analyzed += 1
                except Exception as e:
                    logger.error(f"[prediction_tracker] failure_analyses INSERT 실패: {e}")
        except Exception as e:
            logger.error(f"[prediction_tracker] analyze_failures 오류 ({horizon}): {e}")

    logger.info(f"[prediction_tracker] 실패 분석 완료: {analyzed}건")
    return {"analyzed": analyzed}


# ─────────────────────────────────────────────────────────────
# 4. 활성 회피 규칙 조회 — today_picks가 호출
# ─────────────────────────────────────────────────────────────

def get_active_failure_patterns(top_n: int = ACTIVE_LESSON_TOP_N,
                                lookback_days: int | None = ACTIVE_LESSON_LOOKBACK_DAYS) -> list[dict]:
    """최근 N일 내 빈도·severity 가중 합산 Top N 카테고리 + 대표 회피 규칙(그 카테고리의 가장 최근 규칙).
    lookback_days=None 이면 전체 기간 — 회고 화면의 '지금까지 자주 나온 규칙'용(프롬프트 주입은 기본값만 쓴다).
    반환: [{"category": "과열매수", "count": 5, "avoid_rule": "...", "avg_severity": 3.4}, ...]"""
    sb = _get_client()
    if not sb:
        return []

    def build():
        q = sb.table("failure_analyses") \
            .select("failure_category,avoid_rule,severity") \
            .eq("active", True)
        if lookback_days is not None:
            q = q.gte("analyzed_at", (date.today() - timedelta(days=lookback_days)).isoformat())
        return q.order("analyzed_at").order("id")   # 오래된 순 → 아래 집계에서 마지막 규칙이 최신

    try:
        rows = select_all(build)   # 끝까지 읽기 — 응답 상한에 잘리면 최신 행이 빠진다
    except Exception as e:
        logger.error(f"[prediction_tracker] 활성 규칙 조회 실패: {e}")
        return []

    # 카테고리별 집계
    buckets: dict[str, dict] = {}
    for row in rows:
        cat = row["failure_category"]
        b = buckets.setdefault(cat, {"category": cat, "count": 0, "sev_sum": 0, "latest_rule": ""})
        b["count"] += 1
        b["sev_sum"] += int(row.get("severity") or 3)
        if row.get("avoid_rule"):
            b["latest_rule"] = row["avoid_rule"]

    # 가중 합산 (count × avg_severity) 기준 정렬
    out = []
    for b in buckets.values():
        avg_sev = b["sev_sum"] / b["count"]
        out.append({
            "category":     b["category"],
            "count":        b["count"],
            "avg_severity": round(avg_sev, 2),
            "weight":       round(b["count"] * avg_sev, 2),
            "avoid_rule":   b["latest_rule"],
        })
    out.sort(key=lambda x: -x["weight"])
    return out[:top_n]


def apply_score_penalty(pick_data: dict, active_patterns: list[dict]) -> tuple[float, list[str]]:
    """raw_score에 패턴 매칭 페널티 적용.
    pick_data: {pick_type, momentum_30d, sentiment, volume_ratio, raw_score}
    Returns: (penalized_score, matched_categories)"""
    score = float(pick_data.get("raw_score") or 0)
    matched = []
    active_cats = {p["category"] for p in active_patterns}
    for cat, matcher in PATTERN_MATCHERS.items():
        if cat in active_cats and matcher(pick_data):
            score *= PENALTY_FACTOR
            matched.append(cat)
    return round(score, 4), matched


def build_lesson_prompt_block(active_patterns: list[dict]) -> str:
    """today_picks 프롬프트 상단에 끼울 회피 규칙 블록"""
    if not active_patterns:
        return ""
    lines = ["[지난 회고에서 도출된 회피 규칙 — 추천 이유 작성 시 반드시 참고]"]
    for i, p in enumerate(active_patterns, 1):
        lines.append(f"{i}. {p['category']} (최근 {p['count']}건): {p['avoid_rule']}")
    return "\n".join(lines) + "\n\n"
