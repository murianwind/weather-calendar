"""fetch 시도별 결과(weather.ics + result.json)를 구간별로 병합하는 시나리오 (BDD)."""
import json
import os
import sys
from datetime import date, timedelta

from icalendar import Calendar, Event

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import merge_attempts as ma  # noqa: E402

TODAY = date(2026, 12, 8)


def make_ics(entries, name='기상청 날씨'):
    """entries: [(date, uid, summary)] -> ics bytes"""
    cal = Calendar()
    cal.add('X-WR-CALNAME', name)
    for d, uid, summary in entries:
        ev = Event()
        ev.add('summary', summary)
        ev.add('dtstart', d)
        ev.add('dtend', d + timedelta(days=1))
        ev.add('uid', uid)
        cal.add_component(ev)
    return cal.to_ical()


def day(n):
    return TODAY + timedelta(days=n)


def full_calendar(tag):
    """D+0~D+3은 단기, D+4~D+9는 중기 이벤트를 가진 달력"""
    entries = [(day(n), f'{day(n):%Y%m%d}@short_summary', f'{tag}-short{n}') for n in range(4)]
    entries += [(day(n), f'{day(n):%Y%m%d}@mid', f'{tag}-mid{n}') for n in range(4, 10)]
    return make_ics(entries)


def write_attempt(root, n, short, mid, ics, today=TODAY):
    d = root / f'weather-ics-attempt-{n}'
    d.mkdir()
    (d / 'weather.ics').write_bytes(ics)
    (d / 'result.json').write_text(json.dumps({'short': short, 'mid': mid, 'today': f'{today:%Y%m%d}'}))


def summaries(ics_bytes):
    cal = Calendar.from_ical(ics_bytes)
    return {c['dtstart'].dt: str(c['summary']) for c in cal.walk('VEVENT')}


# ---------------------------------------------------------------------------
# Feature: 시도 불러오기
# ---------------------------------------------------------------------------
def test_load_attempts_reads_number_flags_and_today(tmp_path):
    write_attempt(tmp_path, 3, True, False, full_calendar('A'))
    [a] = ma.load_attempts(str(tmp_path))
    assert (a['n'], a['short'], a['mid'], a['today']) == (3, True, False, TODAY)


def test_load_attempts_skips_broken_result_and_sorts_by_number(tmp_path):
    write_attempt(tmp_path, 5, True, True, full_calendar('E'))
    write_attempt(tmp_path, 2, True, True, full_calendar('B'))
    broken = tmp_path / 'weather-ics-attempt-4'
    broken.mkdir()
    (broken / 'weather.ics').write_bytes(full_calendar('X'))
    (broken / 'result.json').write_text('not json')
    assert [a['n'] for a in ma.load_attempts(str(tmp_path))] == [2, 5]


def test_load_attempts_accepts_single_artifact_extracted_without_subdir(tmp_path):
    # Given download-artifact가 하위 폴더 없이 attempts/ 바로 아래에 풀어 놓은 경우
    (tmp_path / 'weather.ics').write_bytes(full_calendar('A'))
    (tmp_path / 'result.json').write_text(json.dumps({'short': True, 'mid': False, 'today': f'{TODAY:%Y%m%d}'}))
    [a] = ma.load_attempts(str(tmp_path))
    assert (a['short'], a['mid'], a['today']) == (True, False, TODAY)


def test_load_attempts_ignores_stray_files_next_to_attempt_dirs(tmp_path):
    write_attempt(tmp_path, 1, True, True, full_calendar('A'))
    (tmp_path / 'notes.txt').write_text('stray')
    assert [a['n'] for a in ma.load_attempts(str(tmp_path))] == [1]


# ---------------------------------------------------------------------------
# Feature: 구간별 소스 선택 (단기는 단기 성공 시도에서, 중기는 중기 성공 시도에서)
# ---------------------------------------------------------------------------
def att(n, short, mid):
    return {'n': n, 'short': short, 'mid': mid, 'ics': b'', 'today': TODAY}


def test_select_prefers_lowest_number_with_fresh_section():
    s = ma.select_sources([att(1, False, True), att(2, True, False), att(3, True, True)])
    assert (s['short']['n'], s['mid']['n']) == (2, 1)
    assert s['short_fresh'] and s['mid_fresh']


def test_select_reports_missing_fresh_section_and_falls_back_to_first_attempt():
    # Given 단기만 성공한 시도 하나 / Then 중기는 신선한 소스가 없음(캐시), 같은 시도에서 가져옴
    s = ma.select_sources([att(4, True, False)])
    assert (s['short']['n'], s['mid']['n']) == (4, 4)
    assert (s['short_fresh'], s['mid_fresh']) == (True, False)


def test_select_returns_none_without_usable_attempts():
    assert ma.select_sources([]) is None
    assert ma.select_sources([att(1, False, False)]) is None


# ---------------------------------------------------------------------------
# Feature: 병합
# ---------------------------------------------------------------------------
def test_merge_takes_short_days_from_short_source_and_rest_from_mid_source():
    merged = ma.merge_calendars(full_calendar('S'), full_calendar('M'), TODAY)
    s = summaries(merged)
    assert [s[day(n)] for n in range(4)] == ['S-short0', 'S-short1', 'S-short2', 'S-short3']
    assert [s[day(n)] for n in range(4, 10)] == [f'M-mid{n}' for n in range(4, 10)]
    assert len(s) == 10


def test_merge_splits_by_date_not_by_uid():
    # Given 자정 직후: 어제의 D+4 캐시 이벤트(uid @mid)가 오늘의 D+3(단기 구간)이 됨
    short_src = make_ics([(day(3), f'{day(3):%Y%m%d}@mid', 'cached-d3')])
    mid_src = make_ics([(day(3), f'{day(3):%Y%m%d}@short_summary', 'other-d3'),
                        (day(4), f'{day(4):%Y%m%d}@mid', 'mid-d4')])
    s = summaries(ma.merge_calendars(short_src, mid_src, TODAY))
    assert s == {day(3): 'cached-d3', day(4): 'mid-d4'}


def test_merge_keeps_calendar_header():
    merged = ma.merge_calendars(full_calendar('S'), full_calendar('M'), TODAY)
    assert str(Calendar.from_ical(merged)['X-WR-CALNAME']) == '기상청 날씨'


def test_merge_same_source_returns_it_unchanged():
    ics = full_calendar('A')
    assert ma.merge_calendars(ics, ics, TODAY) == ics


# ---------------------------------------------------------------------------
# Feature: CLI (GitHub Actions 연동)
# ---------------------------------------------------------------------------
def run_cli(tmp_path, monkeypatch):
    out = tmp_path / 'weather.ics'
    gh_out = tmp_path / 'gh_output'
    monkeypatch.setenv('GITHUB_OUTPUT', str(gh_out))
    code = ma.main([str(tmp_path / 'attempts'), str(out)])
    outputs = dict(line.split('=', 1) for line in gh_out.read_text().splitlines()) if gh_out.exists() else {}
    return code, out, outputs


def test_cli_merges_short_only_and_mid_only_attempts(tmp_path, monkeypatch):
    attempts = tmp_path / 'attempts'
    attempts.mkdir()
    write_attempt(attempts, 1, True, False, full_calendar('A'))
    write_attempt(attempts, 2, False, True, full_calendar('B'))
    code, out, outputs = run_cli(tmp_path, monkeypatch)
    s = summaries(out.read_bytes())
    assert code == 0
    assert (s[day(0)], s[day(9)]) == ('A-short0', 'B-mid9')
    assert outputs == {'any_fresh': 'true', 'short_fresh': 'true', 'mid_fresh': 'true'}


def test_cli_reports_stale_section_when_only_one_section_refreshed(tmp_path, monkeypatch):
    attempts = tmp_path / 'attempts'
    attempts.mkdir()
    write_attempt(attempts, 1, True, False, full_calendar('A'))
    code, out, outputs = run_cli(tmp_path, monkeypatch)
    assert code == 0 and out.exists()
    assert outputs == {'any_fresh': 'true', 'short_fresh': 'true', 'mid_fresh': 'false'}


def test_cli_writes_nothing_when_nothing_is_fresh(tmp_path, monkeypatch):
    attempts = tmp_path / 'attempts'
    attempts.mkdir()
    write_attempt(attempts, 1, False, False, full_calendar('A'))
    code, out, outputs = run_cli(tmp_path, monkeypatch)
    assert code == 0 and not out.exists()
    assert outputs['any_fresh'] == 'false'


def test_cli_handles_missing_attempts_dir(tmp_path, monkeypatch):
    code, out, outputs = run_cli(tmp_path, monkeypatch)
    assert code == 0 and not out.exists()
    assert outputs['any_fresh'] == 'false'
