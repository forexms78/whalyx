"""KIS 토큰 재사용 — 프로세스가 바뀌어도(=메모리 캐시가 비어도) Supabase 칸의 토큰을 만료 전까지 쓰고,
동시 호출에도 한 번만 발급하며, 만료는 KIS 응답 값을 따르고, 발급 실패 직후엔 바로 실패한다."""
import threading
import time
from datetime import datetime, timedelta
from unittest import mock

import pytest

from backend.services import kis_trader as kt

FAR = (datetime.now(kt._KST) + timedelta(hours=20)).strftime("%Y-%m-%d %H:%M:%S")


def _reset():
    kt._token_cache.update(token=None, expires_at=None, failed_at=None)


def _fake_kis(token="T1", expired=FAR):
    def slow_post(*a, **k):                   # 발급 응답을 늦춰 경합을 드러낸다(락 없으면 8회)
        time.sleep(0.05)
        r = mock.Mock()
        r.json.return_value = {"access_token": token, "access_token_token_expired": expired}
        return r
    return mock.Mock(side_effect=slow_post)


def _patched(store, post):
    return mock.patch.multiple(kt, KIS_DISABLED=False, db_get_stale=lambda k: store.get(k),
                               db_set=lambda k, v: store.__setitem__(k, v),
                               requests=mock.Mock(post=post))


def test_disabled_never_requests_token():
    post = _fake_kis()
    with _patched({}, post), mock.patch.object(kt, "KIS_DISABLED", True):
        _reset()
        with pytest.raises(RuntimeError):
            kt.get_access_token()
        assert post.call_count == 0


def test_reuses_db_token_after_restart_and_issues_once_under_concurrency():
    store, post = {}, _fake_kis()
    with _patched(store, post):
        _reset()
        threads = [threading.Thread(target=kt.get_access_token) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert post.call_count == 1          # 콜드스타트 병렬 호출에도 1회 발급
        saved = datetime.fromisoformat(store[kt._TOKEN_DB_KEY]["expires_at"])
        assert saved == datetime.strptime(FAR, "%Y-%m-%d %H:%M:%S").replace(tzinfo=kt._KST) - kt._EXPIRY_MARGIN

        _reset()                              # 재시작 흉내 — 메모리 비움
        assert kt.get_access_token() == "T1"
        assert post.call_count == 1          # DB 칸 재사용, 재발급 없음


def test_expired_db_token_is_reissued():
    past = (datetime.now(kt._KST) - timedelta(minutes=1)).isoformat()
    store, post = {kt._TOKEN_DB_KEY: {"token": "OLD", "expires_at": past}}, _fake_kis("NEW")
    with _patched(store, post):
        _reset()
        assert kt.get_access_token() == "NEW"
        assert post.call_count == 1


def test_failure_pauses_retries():
    post = mock.Mock(side_effect=TimeoutError("hang"))
    with _patched({}, post):
        _reset()
        with pytest.raises(TimeoutError):
            kt.get_access_token()
        with pytest.raises(RuntimeError):     # 60초 안 재호출은 네트워크로 나가지 않는다
            kt.get_access_token()
        assert post.call_count == 1
