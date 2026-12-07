"""fetch 시도별 결과(weather.ics + result.json)를 구간별로 병합한다.

- 단기 구간(D+0 ~ D+3)은 단기예보를 갱신한 시도에서, 중기 구간(D+4 ~)은 중기예보를 갱신한
  시도에서 가져온다. 갱신한 시도가 없는 구간은 캐시를 그대로 쓴다.
- 구간 구분은 uid가 아니라 날짜로 한다(자정 직후에는 어제의 중기 캐시가 오늘의 D+3이 된다).

사용: python merge_attempts.py ATTEMPTS_DIR OUT_ICS
"""
import json
import os
import sys
from datetime import datetime, timedelta

from icalendar import Calendar

SHORT_DAYS = 4  # D+0 ~ D+3


def _event_date(component):
    value = component['dtstart'].dt
    return value.date() if isinstance(value, datetime) else value


def _read_attempt(path, n):
    with open(os.path.join(path, 'result.json'), encoding='utf-8') as f:
        result = json.load(f)
    with open(os.path.join(path, 'weather.ics'), 'rb') as f:
        ics = f.read()
    return {
        'n': n,
        'short': bool(result['short']),
        'mid': bool(result['mid']),
        'today': datetime.strptime(result['today'], '%Y%m%d').date(),
        'ics': ics,
    }


def load_attempts(attempts_dir):
    """attempts_dir/weather-ics-attempt-N/{weather.ics,result.json}를 번호 순으로 읽는다.

    artifact가 하나뿐이어서 하위 폴더 없이 풀린 경우(attempts_dir/result.json)는 번호 0 하나로 읽는다.
    """
    if not os.path.isdir(attempts_dir):
        return []
    if os.path.exists(os.path.join(attempts_dir, 'result.json')):
        candidates = [(attempts_dir, None)]
    else:
        candidates = [
            (os.path.join(attempts_dir, name), name)
            for name in os.listdir(attempts_dir)
            if os.path.isdir(os.path.join(attempts_dir, name))
        ]
    attempts = []
    for path, name in candidates:
        try:
            number = 0 if name is None else int(name.rsplit('-', 1)[1])
            attempts.append(_read_attempt(path, number))
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            print(f"[병합] {name or path}: 결과를 읽을 수 없어 건너뜁니다.")
    return sorted(attempts, key=lambda a: a['n'])


def select_sources(attempts):
    """구간별 소스 시도를 고른다. 단기/중기 중 하나라도 갱신한 시도만 대상이며, 없으면 None."""
    attempts = [a for a in attempts if a['short'] or a['mid']]
    if not attempts:
        return None
    first_short = next((a for a in attempts if a['short']), None)
    first_mid = next((a for a in attempts if a['mid']), None)
    return {
        'short': first_short or attempts[0],
        'mid': first_mid or attempts[0],
        'short_fresh': first_short is not None,
        'mid_fresh': first_mid is not None,
    }


def merge_calendars(short_ics, mid_ics, today):
    """short_ics의 D+0~D+3 이벤트와 mid_ics의 D+4 이후 이벤트를 합친 ics를 반환."""
    if short_ics == mid_ics:
        return short_ics
    short_cal = Calendar.from_ical(short_ics)
    mid_cal = Calendar.from_ical(mid_ics)
    last_short_day = today + timedelta(days=SHORT_DAYS - 1)

    merged = Calendar()
    for key, value in short_cal.items():
        merged[key] = value
    for component in short_cal.walk('VEVENT'):
        if _event_date(component) <= last_short_day:
            merged.add_component(component)
    for component in mid_cal.walk('VEVENT'):
        if _event_date(component) > last_short_day:
            merged.add_component(component)
    return merged.to_ical()


def _write_github_output(pairs):
    path = os.environ.get('GITHUB_OUTPUT')
    lines = [f"{k}={'true' if v else 'false'}" for k, v in pairs.items()]
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


def main(argv):
    attempts_dir, out_path = argv
    sources = select_sources(load_attempts(attempts_dir))
    if sources is None:
        print("[병합] 갱신된 시도가 없어 weather.ics를 만들지 않습니다.")
        _write_github_output({'any_fresh': False})
        return 0

    today = sources['short']['today']
    merged = merge_calendars(sources['short']['ics'], sources['mid']['ics'], today)
    with open(out_path, 'wb') as f:
        f.write(merged)
    print(f"[병합] 단기=시도 {sources['short']['n']}, 중기=시도 {sources['mid']['n']}")
    _write_github_output({
        'any_fresh': True,
        'short_fresh': sources['short_fresh'],
        'mid_fresh': sources['mid_fresh'],
    })
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
