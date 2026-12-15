"""단기 예보(D+0~D+3) 이벤트 생성 시나리오 (BDD: Given / When / Then)."""
import os
import sys
from datetime import datetime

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


def build(raw_items, now=NOW):
    forecast_map = uc.parse_short_items(raw_items)
    return uc.build_short_events(forecast_map, now, TODAY, SHORT_END, '주소', 'ts')


def by_uid(events):
    return {str(e['uid']): e for e in events}


def test_parse_groups_items_by_date_time_and_category():
    parsed = uc.parse_short_items(items('20261130', 9, TMP=3, SKY=1) + items('20261201', 0, TMP=5))
    assert parsed == {'20261130': {'0900': {'TMP': '3', 'SKY': '1'}}, '20261201': {'0000': {'TMP': '5'}}}


def test_summary_uses_min_max_and_noon_emoji():
    raw = (items('20261130', 6, TMP=-2, SKY=4, PTY=0) + items('20261130', 12, TMP=7, SKY=1, PTY=0)
           + items('20261130', 18, TMP=4, SKY=4, PTY=0))
    ev = by_uid(build(raw))['20261130@short_summary']
    assert str(ev['summary']) == '☀️ -2°C/7°C'


def test_hours_before_now_are_excluded_from_description():
    raw = items('20261130', 9, TMP=1, SKY=1, PTY=0) + items('20261130', 12, TMP=5, SKY=1, PTY=0)
    desc = str(by_uid(build(raw))['20261130@short_summary']['description'])
    assert '[09시]' not in desc
    assert '[10시]' in desc


def test_missing_categories_carry_over_from_previous_hour():
    # Given 12시에는 SKY/PTY 없이 TMP만 있음 / Then 직전 값(흐림)을 이어받음
    raw = items('20261201', 0, TMP=3, SKY=4, PTY=0, REH=60, WSD=2.0, POP=0) + items('20261201', 1, TMP=2)
    desc = str(by_uid(build(raw))['20261201@short_summary']['description'])
    assert '[01시] ☁️ 흐림 2°C (💧60% 🚩2.0m/s)' in desc


def test_rain_probability_shown_only_when_precipitating():
    raw = items('20261201', 0, TMP=3, SKY=4, PTY=1, REH=90, WSD=1.0, POP=70)
    desc = str(by_uid(build(raw))['20261201@short_summary']['description'])
    assert '[00시] 🌧️ 비 3°C (☔70% 💧90% 🚩1.0m/s)' in desc


def test_days_outside_short_range_are_skipped():
    raw = items('20261129', 12, TMP=1) + items('20261204', 12, TMP=1) + items('20261203', 12, TMP=1)
    assert set(by_uid(build(raw))) == {'20261203@short_summary'}


def test_day_without_future_hours_or_temperatures_is_skipped():
    late = KST.localize(datetime(2026, 11, 30, 23, 30))  # 오늘 남은 시각 없음
    past = items('20261130', 9, TMP=1, SKY=1, PTY=0)
    no_tmp = items('20261201', 9, SKY=1)
    assert build(past + no_tmp, now=late) == []


def test_empty_forecast_builds_nothing():
    assert build([]) == []


def test_values_carry_over_across_midnight():
    # Given D+0 마지막 시각(23시)이 흐림 / When D+1 00시에 SKY가 없음 / Then 전날 값을 이어받음
    raw = (items('20261130', 23, TMP=3, SKY=4, PTY=0, REH=70, WSD=1.5, POP=0)
           + items('20261201', 0, TMP=2) + items('20261201', 12, TMP=6, SKY=4, PTY=0))
    desc = str(by_uid(build(raw))['20261201@short_summary']['description'])
    assert '[00시] ☁️ 흐림 2°C (💧70% 🚩1.5m/s)' in desc


def test_hours_before_first_value_are_left_out():
    # Given 오늘 첫 예보가 12시부터(10~11시는 값이 하나도 없음)
    # When 이벤트를 만듦 / Then 값이 없는 시각은 줄이 없고 임의 기본값(15°C 등)도 보이지 않음
    raw = items('20261130', 12, TMP=7, SKY=4, PTY=0, REH=60, WSD=2.0, POP=0)
    desc = str(by_uid(build(raw))['20261130@short_summary']['description'])
    assert '[10시]' not in desc and '[11시]' not in desc
    assert '15°C' not in desc
    assert '[12시] ☁️ 흐림 7°C (💧60% 🚩2.0m/s)' in desc


def test_missing_values_without_previous_value_show_dash():
    # Given 첫 시각에 TMP만 있고 SKY/PTY/REH/WSD는 이어받을 직전 값도 없음
    # When 이벤트를 만듦 / Then 날씨는 정보없음, 빠진 숫자는 '-', 강수확률은 안 보임
    raw = items('20261201', 0, TMP=3) + items('20261201', 1, SKY=1, PTY=0, REH=55, WSD=1.2)
    desc = str(by_uid(build(raw))['20261201@short_summary']['description'])
    assert '[00시] 🌡️ 정보없음 3°C (💧- 🚩-)' in desc
    assert '[01시] ☀️ 맑음 3°C (💧55% 🚩1.2m/s)' in desc


def test_clear_sky_without_known_precipitation_shows_sky_and_hides_rain_probability():
    # Given SKY=맑음만 있고 이어받을 PTY도 없음 / When 이벤트를 만듦
    # Then 하늘 상태(맑음)로 표시하고, 강수 형태를 모르니 강수확률은 안 보임
    raw = items('20261201', 0, TMP=3, SKY=1, REH=40, WSD=1.0, POP=20)
    desc = str(by_uid(build(raw))['20261201@short_summary']['description'])
    assert '[00시] ☀️ 맑음 3°C (💧40% 🚩1.0m/s)' in desc


def test_precipitation_without_probability_shows_dash():
    # Given 비(PTY=1)인데 강수확률(POP)은 이어받을 값도 없음 / When 이벤트를 만듦 / Then ☔-
    raw = items('20261201', 0, TMP=3, SKY=4, PTY=1, REH=90, WSD=1.0)
    desc = str(by_uid(build(raw))['20261201@short_summary']['description'])
    assert '[00시] 🌧️ 비 3°C (☔- 💧90% 🚩1.0m/s)' in desc


def test_day_without_temperature_builds_no_event():
    # Given 오늘은 기온 없이 하늘 상태만 있고, 내일 00시에는 모든 값이 있음
    # When 이벤트를 만듦 / Then 오늘 이벤트는 없고, 내일 00시 줄은 내일 값으로 표시
    raw = (items('20261130', 12, SKY=1)
           + items('20261201', 0, TMP=2, SKY=4, PTY=0, REH=70, WSD=1.5))
    events = by_uid(build(raw))
    assert '20261130@short_summary' not in events
    assert '[00시] ☁️ 흐림 2°C (💧70% 🚩1.5m/s)' in str(events['20261201@short_summary']['description'])


def test_past_hour_values_carry_into_first_future_hour():
    # Given 9시(지난 시각)에만 값이 있고 지금은 10시 / When 이벤트를 만듦
    # Then 9시 줄은 없고, 10시 줄은 9시 값을 이어받아 표시
    raw = items('20261130', 9, TMP=1, SKY=4, PTY=0, REH=80, WSD=0.5) + items('20261130', 12, TMP=5)
    desc = str(by_uid(build(raw))['20261130@short_summary']['description'])
    assert '[09시]' not in desc
    assert '[10시] ☁️ 흐림 1°C (💧80% 🚩0.5m/s)' in desc


def test_summary_emoji_is_unknown_without_sky_or_precipitation():
    # Given 대표 시각(12시)에 SKY·PTY가 없고 이어받을 값도 없음 / When 이벤트를 만듦
    # Then 요약 제목은 맑음(☀️)을 지어내지 않고 🌡️로 표시
    raw = items('20261130', 12, TMP=7)
    ev = by_uid(build(raw))['20261130@short_summary']
    assert str(ev['summary']) == '🌡️ 7°C/7°C'
