"""단기예보 점검 항목 시나리오 (BDD: Given / When / Then).

- #20 받은 예보가 끝난 뒤의 시각은 줄을 만들지 않고, 응답이 여러 페이지면 모두 받는다.
- #15 오늘 일정 제목의 최저/최고 기온은 오늘 하루 전체 기준(02시 발표 TMN/TMX, 없으면 직전 캐시)으로 만든다.
"""
import json
import os
import sys
from datetime import datetime

import pytest
import pytz

os.environ.setdefault('KMA_API_KEY', 'test-key')
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import update_calendar as uc  # noqa: E402

KST = pytz.timezone('Asia/Seoul')
NOW = KST.localize(datetime(2026, 11, 30, 10, 0))
TODAY, SHORT_END = '20261130', '20261203'


def items(date, hour, **cats):
    return [{'fcstDate': date, 'fcstTime': f'{hour:02d}00', 'category': c, 'fcstValue': str(v)}
            for c, v in cats.items()]


def hours(date, start, end, **cats):
    return [i for h in range(start, end + 1) for i in items(date, h, **cats)]


def build(raw_items, now=NOW, extremes=None):
    forecast_map = uc.parse_short_items(raw_items)
    return uc.build_short_events(forecast_map, now, TODAY, SHORT_END, '주소', 'ts', extremes)


def by_uid(events):
    return {str(e['uid']): e for e in events}


FULL = {'SKY': 1, 'PTY': 0, 'REH': 50, 'WSD': 1.0, 'POP': 0}


# ---------------------------------------------------------------------------
# Feature: 받은 예보가 끝난 뒤의 시각은 실제 예보처럼 채우지 않는다 (#20)
# ---------------------------------------------------------------------------
def test_lines_stop_at_last_received_hour_of_the_day():
    # Given D+3 예보가 12시에서 끝남
    raw = hours('20261203', 0, 12, TMP=4, **FULL)
    # When 이벤트를 만들면
    desc = str(by_uid(build(raw))['20261203@short_summary']['description'])
    # Then 12시 줄까지만 있고 13시 이후는 마지막 값을 복사해 만들지 않는다
    assert '[12시]' in desc
    assert '[13시]' not in desc and '[23시]' not in desc


def test_gap_before_last_received_hour_still_carries_previous_value():
    # Given 하루 중간에 빈 시각이 있고 그 뒤에도 예보가 있음
    raw = items('20261201', 0, TMP=3, **FULL) + items('20261201', 3, TMP=5)
    desc = str(by_uid(build(raw))['20261201@short_summary']['description'])
    # Then 마지막 예보 시각(03시)까지는 직전 값을 이어받고, 그 뒤는 비운다
    assert '[02시] ☀️ 맑음 3°C' in desc
    assert '[03시] ☀️ 맑음 5°C' in desc
    assert '[04시]' not in desc


def page(item_list, total):
    return {'response': {'header': {'resultCode': '00'},
                         'body': {'totalCount': total, 'items': {'item': item_list}}}}


def test_all_pages_are_fetched_when_total_count_exceeds_one_page(monkeypatch):
    # Given 전체 1100건이 1000건 + 100건 두 페이지로 나뉨
    first = [{'n': i} for i in range(1000)]
    second = [{'n': i} for i in range(1000, 1100)]
    requested = []

    def fake_fetch(url):
        requested.append(url)
        return page(first if 'pageNo=1' in url else second, 1100)
    monkeypatch.setattr(uc, 'fetch_api', fake_fetch)
    # When 단기예보를 받으면 / Then 두 페이지를 모두 받아 합친다
    result = uc.fetch_short_items('20261130', '0200')
    assert len(result) == 1100
    assert len(requested) == 2
    assert all('numOfRows=1000' in u for u in requested)


def test_single_page_when_total_count_fits(monkeypatch):
    requested = []

    def fake_fetch(url):
        requested.append(url)
        return page([{'n': 1}], 1)
    monkeypatch.setattr(uc, 'fetch_api', fake_fetch)
    assert uc.fetch_short_items('20261130', '0800') == [{'n': 1}]
    assert len(requested) == 1


def test_missing_later_page_fails_the_whole_short_forecast(monkeypatch):
    # Given 두 번째 페이지 요청이 실패함
    monkeypatch.setattr(uc, 'fetch_api',
                        lambda url: page([{'n': 0}] * 1000, 1100) if 'pageNo=1' in url else None)
    # Then 일부만 받은 예보를 쓰지 않고 실패로 본다(캐시 재사용)
    assert uc.fetch_short_items('20261130', '0200') is None


def test_response_without_total_count_uses_first_page_only(monkeypatch):
    requested = []

    def fake_fetch(url):
        requested.append(url)
        return {'response': {'body': {'items': {'item': [{'n': 1}]}}}}
    monkeypatch.setattr(uc, 'fetch_api', fake_fetch)
    assert uc.fetch_short_items('20261130', '0800') == [{'n': 1}]
    assert len(requested) == 1


# ---------------------------------------------------------------------------
# Feature: 오늘 제목의 최저/최고 기온은 오늘 하루 전체 기준이다 (#15)
# ---------------------------------------------------------------------------
EVENING = KST.localize(datetime(2026, 11, 30, 20, 30))


def test_today_summary_uses_whole_day_extremes_when_given():
    # Given 저녁이라 남은 시각(21~23시)은 모두 2°C, 오늘 최저 -3°C·최고 8°C를 알고 있음
    raw = hours(TODAY, 21, 23, TMP=2, **FULL)
    ev = by_uid(build(raw, now=EVENING, extremes={TODAY: (-3.0, 8.0)}))[f'{TODAY}@short_summary']
    # Then 제목은 남은 시각만이 아니라 하루 전체의 최저/최고
    assert str(ev['summary']) == '☀️ -3°C/8°C'


def test_remaining_hour_outside_known_extremes_still_counts():
    raw = hours(TODAY, 21, 23, TMP=-5, **FULL)
    ev = by_uid(build(raw, now=EVENING, extremes={TODAY: (-3.0, 8.0)}))[f'{TODAY}@short_summary']
    assert str(ev['summary']) == '☀️ -5°C/8°C'


def test_partially_known_extremes_use_hours_for_the_other_side():
    raw = hours(TODAY, 21, 23, TMP=2, **FULL)
    ev = by_uid(build(raw, now=EVENING, extremes={TODAY: (None, 8.0)}))[f'{TODAY}@short_summary']
    assert str(ev['summary']) == '☀️ 2°C/8°C'


def test_tmn_tmx_in_current_release_are_used_for_today():
    # Given 새벽 발표라 오늘 TMN/TMX가 응답에 들어 있음
    forecast_map = uc.parse_short_items(items(TODAY, 6, TMN=-4) + items(TODAY, 15, TMX=9))
    assert uc.extremes_from_forecast(forecast_map, TODAY) == (-4.0, 9.0)
    assert uc.extremes_from_forecast(forecast_map, '20261201') == (None, None)


def test_extremes_from_cached_summary():
    event = by_uid(build(hours(TODAY, 10, 23, TMP=1, **FULL) + items(TODAY, 14, TMP=7, **FULL)))
    raw_ical = event[f'{TODAY}@short_summary'].to_ical()
    assert uc.extremes_from_cached_event(raw_ical) == (1.0, 7.0)
    assert uc.extremes_from_cached_event(b'garbage') == (None, None)


# 아래는 main 전체 흐름 시나리오
def run_main(monkeypatch, tmp_path, hour, current_items, release_0200=None, minute=30):
    """Given 고정 시각, 현재 발표 응답, 오늘 02시 발표 응답(None이면 실패)
    When main() / Then (오늘 제목, 요청한 단기 base_time 목록)."""
    from icalendar import Calendar
    requested = []

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return KST.localize(datetime(2026, 11, 30, hour, minute))

    def fake_fetch(url, **kw):
        if 'tmFc=' in url:
            return None
        base_time = url.split('base_time=')[1][:4]
        requested.append(base_time)
        if base_time == '0200' and hour >= 3:
            return None if release_0200 is None else page(release_0200, len(release_0200))
        return page(current_items, len(current_items))

    monkeypatch.setattr(uc, 'datetime', FakeDT)
    monkeypatch.setattr(uc, 'fetch_api', fake_fetch)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        uc.main()
    cal = Calendar.from_ical((tmp_path / 'weather.ics').read_bytes())
    summaries = {str(c['uid']): str(c['summary']) for c in cal.walk('VEVENT')}
    return summaries.get(f'{TODAY}@short_summary'), requested


def test_evening_run_takes_today_extremes_from_0200_release(monkeypatch, tmp_path):
    # Given 20:30 실행(20시 발표엔 오늘 21~23시만 있음), 오늘 02시 발표엔 TMN -3, TMX 8
    current = hours(TODAY, 21, 23, TMP=2, **FULL)
    release_0200 = items(TODAY, 6, TMN=-3) + items(TODAY, 15, TMX=8) + hours(TODAY, 3, 23, TMP=0)
    summary, requested = run_main(monkeypatch, tmp_path, 20, current, release_0200)
    # Then 오늘 제목은 하루 전체의 최저/최고
    assert summary == '☀️ -3°C/8°C'
    assert requested == ['2000', '0200']


def test_early_run_with_tmn_tmx_in_current_release_needs_no_extra_request(monkeypatch, tmp_path):
    # Given 05:30 실행, 05시 발표에 오늘 TMN/TMX가 들어 있음
    current = hours(TODAY, 6, 23, TMP=2, **FULL) + items(TODAY, 6, TMN=-1) + items(TODAY, 15, TMX=6)
    summary, requested = run_main(monkeypatch, tmp_path, 5, current)
    assert summary == '☀️ -1°C/6°C'
    assert requested == ['0500']


def test_failed_0200_request_falls_back_to_cached_today_extremes(monkeypatch, tmp_path):
    # Given 낮 실행에서 오늘 제목이 -2°C/9°C로 저장돼 있음
    noon = hours(TODAY, 12, 23, TMP=3, **FULL) + items(TODAY, 13, TMP=9, **FULL) + items(TODAY, 12, TMP=-2, **FULL)
    first, _ = run_main(monkeypatch, tmp_path, 11, noon,
                        release_0200=items(TODAY, 6, TMN=-2) + items(TODAY, 15, TMX=9))
    assert first == '☀️ -2°C/9°C'
    # When 저녁 실행에서 02시 발표 조회가 실패하면
    summary, _ = run_main(monkeypatch, tmp_path, 20, hours(TODAY, 21, 23, TMP=2, **FULL), release_0200=None)
    # Then 직전 캐시의 최저/최고를 이어 쓴다
    assert summary == '☀️ -2°C/9°C'


def test_failed_0200_request_without_cache_uses_remaining_hours(monkeypatch, tmp_path):
    summary, _ = run_main(monkeypatch, tmp_path, 20, hours(TODAY, 21, 23, TMP=2, **FULL), release_0200=None)
    assert summary == '☀️ 2°C/2°C'


def test_extra_0200_request_does_not_change_short_result_flag(monkeypatch, tmp_path):
    # Given 02시 발표 조회만 실패 / Then 단기예보 갱신 여부(result.json short)는 현재 발표 기준으로 true
    run_main(monkeypatch, tmp_path, 20, hours(TODAY, 21, 23, TMP=2, **FULL), release_0200=None)
    assert json.loads((tmp_path / 'result.json').read_text())['short'] is True


# ---------------------------------------------------------------------------
# Feature: 오늘 최저/최고는 최신 발표 값을 우선하고, 빈 쪽만 이전 값으로 채운다 (리뷰 ed679f8)
# ---------------------------------------------------------------------------
def test_newer_lower_tmx_is_not_overridden_by_0200_release(monkeypatch):
    # Given 현재 발표에 TMX=6만 있고, 02시 발표엔 TMN -3, TMX 8
    forecast_map = uc.parse_short_items(items(TODAY, 15, TMX=6))
    release = items(TODAY, 6, TMN=-3) + items(TODAY, 15, TMX=8)
    monkeypatch.setattr(uc, 'fetch_api', lambda url, **kw: page(release, len(release)))
    # When / Then 최고는 최신 발표의 6, 최저만 02시 발표로 채운다
    assert uc.today_extremes(forecast_map, TODAY, TODAY, '1100', None) == (-3.0, 6.0)


def test_newer_tmx_is_not_overridden_by_cache_when_0200_fails(monkeypatch):
    forecast_map = uc.parse_short_items(items(TODAY, 15, TMX=6))
    cached = by_uid(build(items(TODAY, 12, TMP=-2, **FULL) + items(TODAY, 13, TMP=9, **FULL)))
    raw_ical = cached[f'{TODAY}@short_summary'].to_ical()
    monkeypatch.setattr(uc, 'fetch_api', lambda url, **kw: None)
    assert uc.today_extremes(forecast_map, TODAY, TODAY, '1100', raw_ical) == (-2.0, 6.0)


# ---------------------------------------------------------------------------
# Feature: 요청이 늘어도 스텝 제한 시간 안에 끝난다 (리뷰 ed679f8)
# ---------------------------------------------------------------------------
def test_0200_lookup_uses_short_read_timeout(monkeypatch):
    seen = []

    def fake_fetch(url, **kw):
        seen.append(kw.get('timeout'))
        return page([], 0)
    monkeypatch.setattr(uc, 'fetch_api', fake_fetch)
    uc.today_extremes({}, TODAY, TODAY, '2000', None)
    assert seen == [uc.EXTREMES_TIMEOUT]
    assert uc.EXTREMES_TIMEOUT[1] < 30


def test_update_script_step_allows_worst_case_request_time():
    import yaml
    path = os.path.join(os.path.dirname(__file__), '..', '.github', 'workflows', 'update.yml')
    with open(path, encoding='utf-8') as f:
        steps = {s['name']: s for s in yaml.safe_load(f)['jobs']['fetch']['steps']}
    # 단기 2페이지(각 최대 40초) + 02시 발표(25초) + 중기 4회(각 40초) = 265초
    assert steps['Run update script']['timeout-minutes'] * 60 >= 265
