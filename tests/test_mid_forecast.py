"""중기예보 하루 1회(18시) 발표 대응 시나리오 (BDD: Given / When / Then)."""
import json
import os
import sys
from datetime import datetime, timedelta

import pytest
import pytz

os.environ.setdefault('KMA_API_KEY', 'test-key')
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import update_calendar as uc  # noqa: E402

KST = pytz.timezone('Asia/Seoul')


def kst(y, mo, d, h, mi=0):
    return KST.localize(datetime(y, mo, d, h, mi))


# ---------------------------------------------------------------------------
# Feature: 발표시각(tmFc) 후보는 18시 발표만 사용한다
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('now, expected', [
    # Given 18:30 이전 / When 후보 계산 / Then 전날 18시, 그 전날 18시
    (kst(2026, 11, 30, 5, 59), [(2026, 11, 29), (2026, 11, 28)]),
    (kst(2026, 11, 30, 6, 30), [(2026, 11, 29), (2026, 11, 28)]),
    (kst(2026, 11, 30, 18, 29), [(2026, 11, 29), (2026, 11, 28)]),
    # Given 18:30 이후 / Then 당일 18시, 전날 18시
    (kst(2026, 11, 30, 18, 30), [(2026, 11, 30), (2026, 11, 29)]),
    (kst(2026, 11, 30, 23, 59), [(2026, 11, 30), (2026, 11, 29)]),
    # Given 자정 직후 / Then 전날 18시
    (kst(2026, 12, 1, 0, 10), [(2026, 11, 30), (2026, 11, 29)]),
])
def test_tmfc_candidates_use_only_1800(now, expected):
    cands = uc.get_tmfc_candidates(now)
    assert [(c.year, c.month, c.day) for c in cands] == expected
    assert all(c.hour == 18 and c.minute == 0 for c in cands)


# ---------------------------------------------------------------------------
# Feature: 중기예보는 D+4 ~ D+9 까지만 표시한다
# ---------------------------------------------------------------------------
def test_mid_range_is_d4_to_d9():
    assert (uc.MID_START_OFFSET, uc.MID_END_OFFSET) == (4, 9)


# ---------------------------------------------------------------------------
# Feature: 발표일 기준 필드(field N)로 중기 이벤트를 만든다
# ---------------------------------------------------------------------------
def release(first=5, last=10):
    t, l = {'regId': 'T'}, {'regId': 'L'}
    for n in range(first, last + 1):
        t[f'taMin{n}'], t[f'taMax{n}'] = n, n + 5
        if n <= 7:
            for ap in ('Am', 'Pm'):
                l[f'wf{n}{ap}'], l[f'rnSt{n}{ap}'] = '맑음', 10
        else:
            l[f'wf{n}'], l[f'rnSt{n}'] = '흐림', 30
    return t, l


TM_FC_YDAY = kst(2026, 11, 29, 18)
TODAY = kst(2026, 11, 30, 10).replace(hour=0, minute=0)


def test_event_built_from_yesterday_release_d4_is_field5():
    # Given 어제 18시 발표 / When D+4(12/4) / Then field 5 사용
    t, l = release()
    ev = uc.build_mid_event(TODAY + timedelta(days=4), TM_FC_YDAY, t, l, '주소', 'ts')
    assert ev is not None
    assert str(ev['summary']) == '☀️ 5/10°C'
    assert str(ev['uid']) == '20261204@mid'


def test_event_for_d9_is_field10_single_value():
    # Given 어제 18시 발표 / When D+9(12/9) / Then field 10(종일 값)
    t, l = release()
    ev = uc.build_mid_event(TODAY + timedelta(days=9), TM_FC_YDAY, t, l, '주소', 'ts')
    assert str(ev['summary']) == '☁️ 10/15°C'
    assert '[종일]' in str(ev['description'])


def test_event_missing_when_release_lacks_field():
    # Given 오늘 18시 발표(5~10) / When D+4 = field 4 / Then 만들 수 없음(None)
    t, l = release()
    tm_fc_today = kst(2026, 11, 30, 18)
    assert uc.build_mid_event(TODAY + timedelta(days=4), tm_fc_today, t, l, '주소', 'ts') is None


# ---------------------------------------------------------------------------
# Feature: main() — 실제 API 특성(새 발표가 나오면 이전 발표는 조회 불가, 18시 발표는 5~10일 후만 제공)
# ---------------------------------------------------------------------------
EMPTY_SHORT = {'response': {'body': {'items': {'item': []}}}}
D4_TO_D9 = ['20261204', '20261205', '20261206', '20261207', '20261208', '20261209']
TMFC_TODAY, TMFC_YDAY = '202611301800', '202611291800'


def run_main(monkeypatch, tmp_path, hour, minute=0, unavailable=(), short_ok=True):
    """Given 고정 시각과 조회 불가 발표분 / When main() / Then (종료코드, 중기 이벤트 날짜, 요청한 tmFc)."""
    from icalendar import Calendar
    t, l = release()
    requested = []

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return KST.localize(datetime(2026, 11, 30, hour, minute))

    def fake_fetch(url):
        if 'tmFc=' not in url:
            return EMPTY_SHORT if short_ok else None
        tm_fc = url.split('tmFc=')[1][:12]
        if 'getMidTa' in url:
            requested.append(tm_fc)
        if tm_fc in unavailable:
            return None
        item = t if 'getMidTa' in url else l
        return {'response': {'body': {'items': {'item': [item]}}}}

    monkeypatch.setattr(uc, 'datetime', FakeDT)
    monkeypatch.setattr(uc, 'fetch_api', fake_fetch)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        uc.main()
    cal = Calendar.from_ical((tmp_path / 'weather.ics').read_bytes())
    mids = sorted(str(c['uid'])[:8] for c in cal.walk('VEVENT') if str(c['uid']).endswith('@mid'))
    return exit_info.value.code, mids, requested


def test_daytime_uses_only_latest_release(monkeypatch, tmp_path):
    # Given 낮(10시): 어제 18시 발표가 최신 / Then D+4~D+9 완성, 추가 발표분 조회 없음
    code, mids, requested = run_main(monkeypatch, tmp_path, hour=10)
    assert (code, mids, requested) == (0, D4_TO_D9, [TMFC_YDAY])


def test_evening_d4_comes_from_cache_without_failure(monkeypatch, tmp_path):
    # Given 낮 실행으로 D+4~D+9 캐시 생성, 저녁엔 어제 발표 조회 불가 + 새 발표는 5~10일 후만 제공
    run_main(monkeypatch, tmp_path, hour=10)
    code, mids, _ = run_main(monkeypatch, tmp_path, hour=19, unavailable=(TMFC_YDAY,))
    # Then D+4는 캐시로 유지되고 정상 종료(워크플로우가 매일 저녁 실패하면 안 됨)
    assert (code, mids) == (0, D4_TO_D9)


def test_evening_without_cache_flags_missing_d4(monkeypatch, tmp_path):
    # Given 캐시 없음 + 저녁(새 발표엔 D+4 필드 없음)
    code, mids, _ = run_main(monkeypatch, tmp_path, hour=19, unavailable=(TMFC_YDAY,))
    # Then D+5~D+9만 생성되고, 비어 있음을 폴백(종료코드 1)으로 알림
    assert code == 1
    assert mids == D4_TO_D9[1:]


def test_falls_back_to_previous_release_when_newest_not_yet_published(monkeypatch, tmp_path):
    # Given 18:35, 오늘 18시 발표가 아직 조회되지 않음(지연)
    code, mids, requested = run_main(monkeypatch, tmp_path, hour=18, minute=35, unavailable=(TMFC_TODAY,))
    # Then 어제 18시 발표로 D+4~D+9 정상 생성
    assert (code, mids) == (0, D4_TO_D9)
    assert requested == [TMFC_TODAY, TMFC_YDAY]


def test_all_releases_fail_keeps_cache_and_flags_fallback(monkeypatch, tmp_path):
    run_main(monkeypatch, tmp_path, hour=10)
    code, mids, _ = run_main(monkeypatch, tmp_path, hour=11, unavailable=(TMFC_TODAY, TMFC_YDAY, '202611281800'))
    assert (code, mids) == (1, D4_TO_D9)


# ---------------------------------------------------------------------------
# Feature: 시도 결과(result.json) — 단기/중기 각각 API로 갱신했는지 기록
# ---------------------------------------------------------------------------
def read_result(tmp_path):
    return json.loads((tmp_path / 'result.json').read_text())


def test_result_json_both_fresh(monkeypatch, tmp_path):
    run_main(monkeypatch, tmp_path, hour=10)
    assert read_result(tmp_path) == {'short': True, 'mid': True, 'today': '20261130'}


def test_result_json_short_only(monkeypatch, tmp_path):
    run_main(monkeypatch, tmp_path, hour=10, unavailable=(TMFC_TODAY, TMFC_YDAY, '202611281800'))
    assert read_result(tmp_path) == {'short': True, 'mid': False, 'today': '20261130'}


def test_result_json_mid_only(monkeypatch, tmp_path):
    code, _, _ = run_main(monkeypatch, tmp_path, hour=10, short_ok=False)
    assert code == 1
    assert read_result(tmp_path) == {'short': False, 'mid': True, 'today': '20261130'}


def test_result_json_nothing_fresh(monkeypatch, tmp_path):
    run_main(monkeypatch, tmp_path, hour=10, short_ok=False,
             unavailable=(TMFC_TODAY, TMFC_YDAY, '202611281800'))
    assert read_result(tmp_path) == {'short': False, 'mid': False, 'today': '20261130'}


# ---------------------------------------------------------------------------
# Feature: API 타임아웃 — 연결은 짧게(10초), 응답 대기는 길게(30초)
# ---------------------------------------------------------------------------
def test_fetch_api_uses_connect_10_read_30_timeout(monkeypatch):
    seen = {}

    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {'response': {'header': {'resultCode': '00'}}}

    def fake_get(url, timeout):
        seen['timeout'] = timeout
        return Resp()

    monkeypatch.setattr(uc.requests, 'get', fake_get)
    assert uc.fetch_api('https://example.invalid/x?authKey=k') is not None
    assert seen['timeout'] == (10, 30)


# ---------------------------------------------------------------------------
# Feature: 워크플로우가 시도 결과를 올바르게 연결한다 (정적 구조 검사)
# ---------------------------------------------------------------------------
WORKFLOW = os.path.join(os.path.dirname(__file__), '..', '.github', 'workflows', 'update.yml')


def load_workflow():
    import yaml
    with open(WORKFLOW, encoding='utf-8') as f:
        return yaml.safe_load(f)


def load_steps(job):
    return {s['name']: s for s in load_workflow()['jobs'][job]['steps']}


def test_workflow_marks_attempt_failed_only_when_nothing_refreshed():
    steps = load_steps('fetch')
    fail = steps['Fail attempt if nothing was refreshed']
    assert "steps.result.outputs.any != 'true'" in fail['if']
    assert 'exit 1' in fail['run']


def test_workflow_failed_fetch_attempt_does_not_fail_the_run():
    """Given 5개 시도 중 일부가 실패해도 / When 실행 결론을 정할 때 / Then fetch 잡은 실행을 실패시키지 않는다."""
    fetch = load_workflow()['jobs']['fetch']
    assert fetch.get('continue-on-error') is True


def test_workflow_commit_job_decides_the_run_result():
    """Then 실행의 성공·실패는 commit 잡이 정한다: commit 잡은 실패를 삼키지 않고, fetch 결과와 상관없이 돈다."""
    commit = load_workflow()['jobs']['commit']
    assert commit['if'] == 'always()'
    assert 'continue-on-error' not in commit
    for step in commit['steps']:
        if step['name'] in ('Merge attempts by section', 'Commit and Push changes', 'Fail job if nothing was refreshed'):
            assert 'continue-on-error' not in step


def test_workflow_run_fails_when_no_attempt_refreshed_anything():
    """Given 5개 시도가 모두 실패해 커밋할 것이 없으면 / Then 실행은 실패로 남는다."""
    fail = load_steps('commit')['Fail job if nothing was refreshed']
    assert "steps.merge.outputs.any_fresh != 'true'" in fail['if']
    assert 'exit 1' in fail['run']


def test_workflow_uploads_attempt_when_anything_was_refreshed():
    upload = load_steps('fetch')['Upload result (if anything was refreshed)']
    assert "steps.result.outputs.any == 'true'" in upload['if']
    assert 'weather.ics' in upload['with']['path'] and 'result.json' in upload['with']['path']


def test_workflow_commit_job_merges_attempts_and_commits_only_when_fresh():
    steps = load_steps('commit')
    assert 'merge_attempts.py' in steps['Merge attempts by section']['run']
    assert "steps.merge.outputs.any_fresh == 'true'" in steps['Commit and Push changes']['if']
    assert "steps.merge.outputs.any_fresh != 'true'" in steps['Fail job if nothing was refreshed']['if']
    warn = steps['Warn when a section stayed cached']
    assert 'warning::' in warn['run']


def test_workflow_runner_ip_is_validated_before_use_in_shell():
    """외부 서비스가 돌려준 IP는 형식을 검증해야 report 생성 쉘에서 명령으로 해석되지 않는다."""
    run = load_steps('fetch')['Log runner IP']['run']
    assert 'grep -E' in run and 'unknown' in run
