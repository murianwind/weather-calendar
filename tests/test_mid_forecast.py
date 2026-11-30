"""중기예보 하루 1회(18시) 발표 대응 시나리오 (BDD: Given / When / Then)."""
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


def run_main(monkeypatch, tmp_path, hour, minute=0, unavailable=()):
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
            return EMPTY_SHORT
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
