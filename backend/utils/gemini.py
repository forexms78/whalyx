import json
import os
import re
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "..", ".env"))

_client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(timeout=60000),  # 60초 — 긴 JSON 응답 잘림 방지
)

MOCK_MODE = os.getenv("MOCK_MODE", "false").lower() == "true"

# 무료 등급 Flash-Lite(500 RPD) 기준. GEMINI_MODEL 로 덮어쓸 수 있다(빈 값이면 기본값).
_MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.1-flash-lite"
# 하루 호출 상한 — 500 RPD 대비 여유. 넘기면 호출하지 않고 예외(호출자는 폴백 처리). 빈 값이면 기본값.
_DAILY_LIMIT = int(os.getenv("GEMINI_DAILY_LIMIT") or "450")
# Google RPD 는 태평양 시간 자정에 리셋된다 — 카운터도 같은 날짜 기준으로 센다
_RPD_TZ = ZoneInfo("America/Los_Angeles")
_usage = {"day": "", "n": 0}  # ponytail: 프로세스 메모리 카운터 — 재시작하면 0부터(영속화는 필요해지면)
_usage_lock = threading.Lock()


class GeminiDailyLimitError(RuntimeError):
    """하루 호출 상한 초과 — 호출 없이 던진다."""


def _count_call() -> None:
    """태평양 시간 날짜가 바뀌면 리셋, 상한이면 예외, 아니면 1 증가. 재시도도 요청이므로 매 시도마다 센다."""
    today = datetime.now(_RPD_TZ).strftime("%Y-%m-%d")
    with _usage_lock:
        if _usage["day"] != today:
            _usage.update(day=today, n=0)
        if _usage["n"] >= _DAILY_LIMIT:
            raise GeminiDailyLimitError(f"Gemini 하루 호출 상한({_DAILY_LIMIT}) 초과")
        _usage["n"] += 1


def parse_json_list(raw: str) -> list[dict]:
    """묶음 응답 파싱 — [..] 또는 {"items":[..]} 어느 쪽이든 첫 '['~마지막 ']' 배열의 dict 원소만 돌려준다.
    배열이 없거나 JSON 이 깨졌으면 ValueError (호출자가 항목별 폴백)."""
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if not match:
        raise ValueError("묶음 응답에 JSON 배열 없음")
    try:
        data = json.loads(match.group())
    except json.JSONDecodeError as e:
        raise ValueError(f"묶음 응답 JSON 파싱 실패: {e}") from e
    return [x for x in data if isinstance(x, dict)]

_MOCK_RESPONSES = {
    "analyzer": """{
  "events": [
    {
      "event_type": "제재",
      "countries": ["미국", "중국"],
      "affected_sectors": ["반도체", "기술"],
      "severity": "높음",
      "summary": "미-중 반도체 수출 규제 강화로 공급망 위기 가중"
    }
  ],
  "sentiment": {
    "overall_sentiment": "부정",
    "fear_index": 65,
    "key_concern": "미-중 기술 패권 경쟁 심화"
  },
  "risk_scores": {
    "sector_risk": {
      "반도체": {"score": 8, "reason": "미-중 수출 규제 직격탄"},
      "에너지": {"score": 5, "reason": "중동 긴장 지속"},
      "금융": {"score": 4, "reason": "상대적 안전"},
      "방산": {"score": 3, "reason": "수혜 가능성"},
      "기술": {"score": 7, "reason": "공급망 리스크 노출"},
      "원자재": {"score": 5, "reason": "불확실성 유지"}
    },
    "overall_risk_level": "높음",
    "top_threat": "미-중 반도체 수출 규제"
  }
}""",
    "report": """## 요약
현재 포트폴리오는 미-중 기술 패권 경쟁으로 인해 높은 지정학적 리스크에 노출되어 있습니다.""",
}

_last_call_time: float = 0.0
_MIN_INTERVAL = 4.0
_call_count = 0


def _parse_retry_after(err_msg: str) -> float:
    match = re.search(r"retry in ([\d.]+)s", err_msg)
    return float(match.group(1)) + 2.0 if match else 30.0


def call_gemini(prompt: str, system: str = "", retries: int = 3, json_mode: bool = False) -> str:
    global _last_call_time, _call_count

    if MOCK_MODE:
        time.sleep(0.5)
        _call_count += 1
        if _call_count % 2 == 1:
            return _MOCK_RESPONSES["analyzer"]
        return _MOCK_RESPONSES["report"]

    config_kwargs: dict = {"system_instruction": system or None}
    if json_mode:
        config_kwargs["response_mime_type"] = "application/json"
    # Flash-Lite 3.x 는 기본이 minimal thinking 이라 thinking_budget 을 따로 주지 않는다
    # (공식 문서는 thinking_level 만 안내 — thinking_budget=0 수용 여부 미확인이라 제거)
    config = types.GenerateContentConfig(**config_kwargs)

    for attempt in range(retries):
        elapsed = time.time() - _last_call_time
        if elapsed < _MIN_INTERVAL:
            time.sleep(_MIN_INTERVAL - elapsed)

        _count_call()  # 상한 초과 시 예외 — 아래 재시도 루프 밖으로 그대로 나간다
        try:
            _last_call_time = time.time()
            response = _client.models.generate_content(
                model=_MODEL,
                contents=prompt,
                config=config,
            )
            return response.text.strip()
        except Exception as e:
            err = str(e)
            if "429" in err or "RESOURCE_EXHAUSTED" in err:
                wait = _parse_retry_after(err)
                print(f"[Gemini] 429 — {wait:.0f}초 후 재시도 ({attempt+1}/{retries})")
                time.sleep(wait)
            elif "503" in err or "UNAVAILABLE" in err:
                wait = 20.0
                print(f"[Gemini] 503 서버 과부하 — {wait:.0f}초 후 재시도 ({attempt+1}/{retries})")
                time.sleep(wait)
            else:
                raise
    raise RuntimeError("Gemini 호출 최대 재시도 횟수 초과")
