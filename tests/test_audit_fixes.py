"""주간 점검 항목(보안 로그 노출, 캐시 예외 처리, 중기 None 표시, 워크플로우 설정) 시나리오."""
import os
import sys

import pytest
import requests
import yaml

os.environ.setdefault('KMA_API_KEY', 'test-key')
ROOT = os.path.join(os.path.dirname(__file__), '..')
sys.path.insert(0, ROOT)

import update_calendar as uc  # noqa: E402


# ---------------------------------------------------------------------------
# Feature: API 인증키는 로그에 남지 않는다
# ---------------------------------------------------------------------------
def test_redact_replaces_api_key():
    assert uc.redact(f"url?authKey={uc.API_KEY}&x=1") == "url?authKey=***&x=1"


def test_exception_message_with_key_is_not_printed(monkeypatch, capsys):
    # Given 예외 메시지에 인증키가 포함된 URL이 들어있는 네트워크 오류
    def boom(url, timeout):
        raise requests.exceptions.ConnectTimeout(f"Max retries exceeded with url: /x?authKey={uc.API_KEY}")
    monkeypatch.setattr(uc.requests, 'get', boom)
    # When 호출 / Then 실패를 알리되 키는 출력되지 않음
    assert uc.fetch_api(f"https://h/x?a=1&authKey={uc.API_KEY}") is None
    out = capsys.readouterr().out
    assert 'ConnectTimeout' in out
    assert uc.API_KEY not in out


def test_response_body_with_key_is_not_printed(monkeypatch, capsys):
    class Res:
        status_code = 500
        text = f"error for authKey={uc.API_KEY}"
    monkeypatch.setattr(uc.requests, 'get', lambda url, timeout: Res())
    uc.fetch_api(f"https://h/x?authKey={uc.API_KEY}")
    assert uc.API_KEY not in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Feature: 캐시 로드 실패는 삼키지 않고 로그로 남긴다
# ---------------------------------------------------------------------------
def test_corrupt_cache_file_is_reported_and_yields_empty_cache(tmp_path, capsys):
    bad = tmp_path / 'weather.ics'
    bad.write_bytes(b'not an ics \x00\xff')
    assert uc.load_cached_events(str(bad)) == {}
    assert '[캐시]' in capsys.readouterr().out


def test_unparsable_cached_event_returns_none_and_is_reported(capsys):
    assert uc.event_from_cache(b'garbage') is None
    assert '[캐시]' in capsys.readouterr().out


def test_cache_loading_does_not_swallow_keyboard_interrupt(tmp_path, monkeypatch):
    path = tmp_path / 'weather.ics'
    path.write_bytes(b'BEGIN:VCALENDAR\r\nEND:VCALENDAR')

    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(uc.Calendar, 'from_ical', interrupt)
    with pytest.raises(KeyboardInterrupt):
        uc.load_cached_events(str(path))


# ---------------------------------------------------------------------------
# Feature: 중기 예보 값이 일부 비어 있어도 'None'을 표시하지 않는다
# ---------------------------------------------------------------------------
def _mid_event(land_overrides, field=5):
    from datetime import datetime, timedelta
    import pytz
    kst = pytz.timezone('Asia/Seoul')
    tm_fc = kst.localize(datetime(2026, 11, 29, 18))
    cur = tm_fc.replace(hour=0) + timedelta(days=field)
    temps = {f'taMin{field}': 1, f'taMax{field}': 9}
    land = {f'wf{field}Pm': '맑음', f'wf{field}': '맑음'}
    land.update(land_overrides)
    return uc.build_mid_event(cur, tm_fc, temps, land, '주소', 'ts')


def test_missing_am_values_are_shown_as_dash():
    ev = _mid_event({'wf5Pm': '맑음', 'rnSt5Pm': 10})  # 오전 값 전부 없음
    desc = str(ev['description'])
    assert 'None' not in desc
    assert '[오전] 🌡️ - (☔-)' in desc
    assert '[오후] ☀️ 맑음 (☔10%)' in desc


def test_missing_rain_probability_of_single_day_is_dash():
    ev = _mid_event({'wf9': '흐림'}, field=9)  # rnSt9 없음
    desc = str(ev['description'])
    assert 'None' not in desc
    assert '[종일] ☁️ 흐림 (☔-)' in desc


# ---------------------------------------------------------------------------
# Feature: 워크플로우는 동시 실행을 직렬화하고, 의존성은 고정하며, 권한은 최소로 둔다
# ---------------------------------------------------------------------------
def _workflow():
    with open(os.path.join(ROOT, '.github', 'workflows', 'update.yml'), encoding='utf-8') as f:
        return yaml.safe_load(f)


def test_workflow_serializes_runs_without_cancelling_in_progress():
    concurrency = _workflow()['concurrency']
    assert concurrency['group'] == 'update-weather'
    assert concurrency['cancel-in-progress'] is False


def test_workflow_permissions_are_minimal():
    assert _workflow()['permissions'] == {'contents': 'write'}


def test_runtime_requirements_are_pinned():
    with open(os.path.join(ROOT, 'requirements.txt'), encoding='utf-8') as f:
        lines = [l.strip() for l in f if l.strip() and not l.startswith('#')]
    names = {l.split('==')[0].lower() for l in lines}
    assert names == {'requests', 'pytz', 'icalendar'}
    assert all('==' in l for l in lines)


def test_workflow_installs_from_requirements_file():
    for job in ('fetch', 'commit'):
        install = next(s for s in _workflow()['jobs'][job]['steps'] if s['name'] == 'Install dependencies')
        assert 'pip install -r requirements.txt' in install['run']


# ---------------------------------------------------------------------------
# Feature: redact는 빈 키·인코딩된 키에도 안전하다 (리뷰 8f9e332)
# ---------------------------------------------------------------------------
def test_redact_with_empty_key_leaves_text_unchanged(monkeypatch):
    monkeypatch.setattr(uc, 'API_KEY', '')
    assert uc.redact('abc') == 'abc'


def test_encoded_key_in_exception_message_is_not_printed(monkeypatch, capsys):
    key = 'a+b c=d/e'
    monkeypatch.setattr(uc, 'API_KEY', key)

    def boom(url, timeout):
        raise requests.exceptions.ConnectTimeout("Max retries exceeded with url: /x?authKey=a+b%20c=d/e&z=1")
    monkeypatch.setattr(uc.requests, 'get', boom)
    uc.fetch_api(f"https://h/x?authKey={key}&z=1")
    out = capsys.readouterr().out
    assert 'b%20c' not in out and key not in out
    assert 'z=1' in out  # 키 외의 정보는 남는다


# ---------------------------------------------------------------------------
# Feature: 형식이 어긋난 단기 응답은 실패로 보고 캐시로 대체한다 (리뷰 8f9e332)
# ---------------------------------------------------------------------------
def test_extract_short_items_returns_none_for_malformed_response(capsys):
    assert uc.extract_short_items({'response': {'body': {}}}) is None
    assert uc.extract_short_items(None) is None
    assert uc.extract_short_items({'response': {'body': {'items': {'item': [1]}}}}) == [1]
    assert '[단기예보]' in capsys.readouterr().out


def test_main_treats_malformed_short_response_as_failure(monkeypatch, tmp_path):
    import json
    from datetime import datetime
    import pytz
    kst = pytz.timezone('Asia/Seoul')

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return kst.localize(datetime(2026, 11, 30, 10, 0))

    monkeypatch.setattr(uc, 'datetime', FakeDT)
    monkeypatch.setattr(uc, 'fetch_api', lambda url: {'response': {'body': {}}} if 'tmFc=' not in url else None)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        uc.main()
    assert exit_info.value.code == 1
    assert json.loads((tmp_path / 'result.json').read_text())['short'] is False
