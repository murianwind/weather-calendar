import json
import os
import re
import sys
import requests
import pytz
from datetime import datetime, timedelta
from icalendar import Calendar, Event

# --- [1. 설정] ---
def env_or_default(name, default):
    """환경변수 값(앞뒤 공백 제거). 없거나 비어 있으면(공백만 있어도) 기본값.

    워크플로는 시크릿을 등록하지 않아도 env에 빈 문자열을 넣으므로 os.environ.get의 기본값이 쓰이지 않는다.
    """
    value = os.environ.get(name, '').strip()
    return value or default

NX = int(env_or_default('KMA_NX', 60))
NY = int(env_or_default('KMA_NY', 127))
LOCATION_NAME = env_or_default('LOCATION_NAME', '내 위치')
REG_ID_TEMP = env_or_default('REG_ID_TEMP', '11B10101')
REG_ID_LAND = env_or_default('REG_ID_LAND', '11B00000')
API_KEY = os.environ['KMA_API_KEY']
SEOUL_TZ = pytz.timezone('Asia/Seoul')

# 중기예보 표시 범위(D+N). 18시 1회 발표라 낮에는 D+10이 없으므로 D+9로 고정.
MID_START_OFFSET = 4
MID_END_OFFSET = 9

def get_weather_info(sky, pty):
    sky, pty = str(sky), str(pty)
    if pty == '1': return "🌧️", "비"
    if pty == '2': return "🌨️", "비/눈(진눈깨비)"
    if pty == '3': return "❄️", "눈"
    if pty == '4': return "☔", "소나기"
    if pty == '5': return "💧", "빗방울"
    if pty == '6': return "🌨️", "빗방울/눈날림"
    if pty == '7': return "❄️", "눈날림"
    if sky == '1': return "☀️", "맑음"
    if sky == '3': return "⛅", "구름많음"
    if sky == '4': return "☁️", "흐림"
    return "🌡️", "정보없음"

def get_mid_emoji(wf):
    if not wf: return "🌡️"
    wf = wf.replace(" ", "")
    if '소나기' in wf: return "☔"
    if '비' in wf: return "🌧️"
    if '눈' in wf or '진눈깨비' in wf: return "🌨️"
    if '구름많음' in wf: return "⛅"
    if '흐림' in wf: return "☁️"
    if '맑음' in wf: return "☀️"
    return "☀️"

def _val(value, suffix=''):
    """값이 없으면 '-', 있으면 값+단위."""
    return '-' if value is None else f"{value}{suffix}"

_AUTHKEY_PARAM = re.compile(r"(authKey=)[^&\s'\"]+")

def redact(text):
    """로그에 찍히는 문자열에서 API 인증키를 가린다.

    requests가 URL을 재인코딩해 예외 메시지에 넣어도 가려지도록 authKey 파라미터 값을 패턴으로 가리고,
    키 원문이 다른 곳에 있으면 그것도 가린다. 키가 비어 있으면 원문 치환은 하지 않는다.
    """
    text = _AUTHKEY_PARAM.sub(r"\1***", str(text))
    return text.replace(API_KEY, '***') if API_KEY else text

def fetch_api(url, retries=1, timeout=(10, 30)):
    # IP 차단성 문제라면 같은 러너 안에서 재시도해봐야 어차피 같은 IP라 소용없음.
    # 대신 워크플로우(matrix)에서 job 자체를 여러 러너로 병렬 실행해 다른 IP를 노림.
    # 그래서 재시도는 최소화하고(기본 1회), 연결 타임아웃은 짧게(10초) 잡아 막힌 경우 빨리 넘어간다.
    # 서버가 연결은 받았지만 응답이 느린 경우(ReadTimeout)가 잦아서 응답 대기만 30초로 둔다.
    safe_url = redact(url)
    for attempt in range(1, retries + 1):
        try:
            res = requests.get(url, timeout=timeout)
            if res.status_code != 200:
                print(f"[API FAIL] attempt={attempt}/{retries} status={res.status_code} url={safe_url} body={redact(res.text[:300])}")
            else:
                data = res.json()
                result_code = data.get('response', {}).get('header', {}).get('resultCode')
                if result_code == '00':
                    return data
                result_msg = data.get('response', {}).get('header', {}).get('resultMsg')
                print(f"[API FAIL] attempt={attempt}/{retries} resultCode={result_code} resultMsg={result_msg} url={safe_url}")
        except Exception as e:
            print(f"[API EXCEPTION] attempt={attempt}/{retries} {type(e).__name__}: {redact(e)} url={safe_url}")

    print(f"[API GIVEUP] {retries}회 시도 모두 실패 url={safe_url}")
    return None

def get_base_datetime(now):
    release_hours = [2, 5, 8, 11, 14, 17, 20, 23]
    effective_now = now - timedelta(minutes=10)
    valid = [h for h in release_hours if h <= effective_now.hour]
    if valid:
        base_h = max(valid)
        return effective_now.strftime('%Y%m%d'), f"{base_h:02d}00"
    else:
        prev = effective_now - timedelta(days=1)
        return prev.strftime('%Y%m%d'), "2300"

def extract_short_items(short_res):
    """단기예보 응답에서 item 목록을 꺼낸다. 응답이 없거나 형식이 어긋나면 None."""
    if short_res is None:
        return None
    try:
        return short_res['response']['body']['items']['item']
    except (KeyError, TypeError) as e:
        print(f"[단기예보] 응답 형식 오류: {type(e).__name__}: {e}")
        return None

def parse_short_items(items):
    """단기예보 item 목록을 {날짜: {시각: {카테고리: 값}}} 으로 묶는다."""
    forecast_map = {}
    for it in items:
        day = forecast_map.setdefault(it['fcstDate'], {})
        day.setdefault(it['fcstTime'], {})[it['category']] = it['fcstValue']
    return forecast_map

SHORT_URL = "https://apihub.kma.go.kr/api/typ02/openApi/VilageFcstInfoService_2.0/getVilageFcst"
SHORT_ROWS = 1000
SHORT_MAX_PAGES = 5
# 오늘 02시 발표 추가 조회는 응답 대기를 짧게 둔다(실패해도 캐시로 보충하므로, 스텝 제한 시간을 아끼는 쪽을 택함).
EXTREMES_TIMEOUT = (10, 15)

def _total_count(res):
    try:
        return int(res['response']['body']['totalCount'])
    except (KeyError, TypeError, ValueError):
        return None

def fetch_short_items(base_date, base_time, rows=SHORT_ROWS, max_pages=SHORT_MAX_PAGES, timeout=None):
    """base_date/base_time 발표분 단기예보 item 전부. 한 페이지에 다 안 들어오면 totalCount까지 다음 페이지를 받는다.

    페이지 하나라도 실패하면 일부만 받은 예보를 쓰지 않도록 None(캐시 재사용).
    totalCount가 없는 응답은 첫 페이지만 쓴다. timeout을 주면 fetch_api의 기본 제한 시간 대신 쓴다.
    """
    options = {} if timeout is None else {'timeout': timeout}
    collected = []
    for page_no in range(1, max_pages + 1):
        res = fetch_api(
            f"{SHORT_URL}?dataType=JSON&base_date={base_date}&base_time={base_time}"
            f"&nx={NX}&ny={NY}&numOfRows={rows}&pageNo={page_no}&authKey={API_KEY}",
            **options,
        )
        page_items = extract_short_items(res)
        if page_items is None:
            return None
        collected += page_items
        total = _total_count(res)
        if total is None or len(collected) >= total or len(page_items) < rows:
            return collected
    if max_pages > 1:
        print(f"[단기예보] {max_pages}페이지까지만 받았습니다 (base_date={base_date}, base_time={base_time})")
    return collected

def extremes_from_forecast(forecast_map, d_str):
    """d_str 날짜의 일 최저(TMN)/최고(TMX) 예보. 없는 쪽은 None."""
    day = forecast_map.get(d_str, {})
    tmn = [float(v['TMN']) for v in day.values() if 'TMN' in v]
    tmx = [float(v['TMX']) for v in day.values() if 'TMX' in v]
    return (min(tmn) if tmn else None, max(tmx) if tmx else None)

_SUMMARY_EXTREMES = re.compile(r'(-?\d+)°C/(-?\d+)°C')

def extremes_from_cached_event(raw_ical):
    """캐시된 단기 이벤트 제목('☀️ -2°C/9°C')의 최저/최고. 읽을 수 없으면 (None, None)."""
    event = event_from_cache(raw_ical)
    match = _SUMMARY_EXTREMES.search(str(event.get('summary', ''))) if event is not None else None
    return (float(match[1]), float(match[2])) if match else (None, None)

def _fill_missing(primary, fallback):
    """primary(최신)의 빈 쪽만 fallback 값으로 채운다. 남은 시각 기온과의 비교는 build_short_events가 한다."""
    return tuple(p if p is not None else f for p, f in zip(primary, fallback))

def today_extremes(forecast_map, today_str, base_date, base_time, cached_raw):
    """오늘 하루 전체의 최저/최고.

    최저·최고 각각 앞 순위에 값이 있으면 그 값을 쓰고, 빈 쪽만 다음 순위로 채운다.
    1순위: 지금 받은 발표분의 오늘 TMN/TMX(새벽 발표에 들어 있음)
    2순위: 오늘 02시 발표분의 TMN/TMX(지금이 그 뒤의 발표일 때 한 번 더 조회)
    3순위: 직전 캐시의 오늘 제목 최저/최고
    """
    result = extremes_from_forecast(forecast_map, today_str)
    if None in result and base_date == today_str and base_time != '0200':
        # 오늘 TMN(06시)·TMX(15시)는 02시 발표 첫 페이지(1000건, 약 80시간분) 안에 있다.
        release = fetch_short_items(today_str, '0200', max_pages=1, timeout=EXTREMES_TIMEOUT)
        if release is None:
            print("[단기예보] 오늘 02시 발표 조회 실패 -> 오늘 최저/최고는 캐시로 보충")
        else:
            result = _fill_missing(result, extremes_from_forecast(parse_short_items(release), today_str))
    if None in result and cached_raw is not None:
        result = _fill_missing(result, extremes_from_cached_event(cached_raw))
    return result

def build_short_events(forecast_map, now, today_str, short_end_str, location, update_ts, extremes=None):
    """D+0~D+3 날짜별 시간별 상세 이벤트 목록.

    값이 빠진 시각은 직전 값을 이어받는다. 이어받을 값도 없으면 '-'로 보이고,
    값이 하나도 없는 시각은 줄을 만들지 않는다(임의 기본값을 예보처럼 보이지 않기 위해).
    그날 받은 예보의 마지막 시각 뒤로는 줄을 만들지 않는다(응답이 끝난 뒤를 마지막 값으로 채우지 않기 위해).
    extremes({날짜: (최저, 최고)})가 있으면 제목의 최저/최고는 그 값과 시간별 기온을 함께 본다
    (오늘은 남은 시각만 응답에 있어 하루 전체의 최저/최고를 따로 넘겨받는다).
    """
    events = []
    carried = dict.fromkeys(('TMP', 'SKY', 'PTY', 'REH', 'WSD', 'POP'))
    for d_str in sorted(forecast_map):
        if d_str < today_str or d_str > short_end_str:
            continue
        day_data = forecast_map[d_str]
        tmps = [float(day_data[t]['TMP']) for t in day_data if 'TMP' in day_data[t]]
        if not tmps:
            continue
        low, high = (extremes or {}).get(d_str, (None, None))
        t_min = min(tmps) if low is None else min(min(tmps), low)
        t_max = max(tmps) if high is None else max(max(tmps), high)
        last_t = max(day_data)
        rep_t = '1200' if '1200' in day_data else sorted(day_data)[0]
        rep_emoji, _ = get_weather_info(
            day_data[rep_t].get('SKY', carried['SKY']),
            day_data[rep_t].get('PTY', carried['PTY'])
        )
        desc = []
        for h in range(24):
            t_str = f"{h:02d}00"
            if t_str > last_t:
                break
            event_time = SEOUL_TZ.localize(datetime.strptime(f"{d_str}{t_str}", '%Y%m%d%H%M'))
            carried.update({c: v for c, v in day_data.get(t_str, {}).items() if c in carried})
            if event_time < now or all(v is None for v in carried.values()):
                continue
            emoji, wf_str = get_weather_info(carried['SKY'], carried['PTY'])
            details = [f"☔{_val(carried['POP'], '%')}"] if carried['PTY'] not in ('0', None) else []
            details += [f"💧{_val(carried['REH'], '%')}", f"🚩{_val(carried['WSD'], 'm/s')}"]
            desc.append(f"[{t_str[:2]}시] {emoji} {wf_str} {_val(carried['TMP'], '°C')} ({' '.join(details)})")
        if not desc:
            continue
        day = datetime.strptime(d_str, '%Y%m%d').date()
        event = Event()
        event.add('summary', f"{rep_emoji} {int(t_min)}°C/{int(t_max)}°C")
        event.add('location', location)
        desc.append(f"\n최종 업데이트: {update_ts} (KST)")
        event.add('description', "\n".join(desc))
        event.add('dtstart', day)
        event.add('dtend', day + timedelta(days=1))
        event.add('uid', f"{d_str}@short_summary")
        events.append(event)
    return events

def get_tmfc_candidates(now):
    """중기예보는 매일 18시 1회 발표(2026-11-27~). 최신 발표 -> 직전 발표 순서."""
    effective_now = now - timedelta(minutes=30)
    latest = effective_now.replace(hour=18, minute=0, second=0, microsecond=0)
    if effective_now < latest:
        latest -= timedelta(days=1)
    return [latest, latest - timedelta(days=1)]

def _mid_line(label, wf, rn):
    return f"[{label}] {get_mid_emoji(wf)} {_val(wf)} (☔{_val(rn, '%')})"

def build_mid_event(cur_dt, tm_fc_dt, t_items, l_items, location, update_ts):
    """발표일(tm_fc_dt) 기준 field(N일 후)로 cur_dt의 중기 이벤트를 만든다. 필드가 없으면 None."""
    field_i = (cur_dt.date() - tm_fc_dt.date()).days
    t_min = t_items.get(f'taMin{field_i}')
    t_max = t_items.get(f'taMax{field_i}')
    wf_rep = l_items.get(f'wf{field_i}Pm') if field_i <= 7 else l_items.get(f'wf{field_i}')
    if t_min is None or t_max is None or wf_rep is None:
        return None

    if field_i <= 7:
        wf_am = l_items.get(f'wf{field_i}Am')
        wf_pm = l_items.get(f'wf{field_i}Pm')
        rn_am = l_items.get(f'rnSt{field_i}Am')
        rn_pm = l_items.get(f'rnSt{field_i}Pm')
        mid_desc = [_mid_line('오전', wf_am, rn_am), _mid_line('오후', wf_pm, rn_pm)]
    else:
        wf_val = l_items.get(f'wf{field_i}')
        rn_st = l_items.get(f'rnSt{field_i}')
        mid_desc = [_mid_line('종일', wf_val, rn_st)]
    mid_desc.append(f"\n최종 업데이트: {update_ts} (KST)")

    event = Event()
    event.add('summary', f"{get_mid_emoji(wf_rep)} {t_min}/{t_max}°C")
    event.add('location', location)
    event.add('description', "\n".join(mid_desc))
    event.add('dtstart', cur_dt.date())
    event.add('dtend', (cur_dt + timedelta(days=1)).date())
    event.add('uid', f"{cur_dt.strftime('%Y%m%d')}@mid")
    return event

def fetch_mid_release(tm_fc_dt):
    """tm_fc_dt 발표분의 (tm_fc_dt, 기온 item, 육상 item). 실패하면 None."""
    tm_fc_str = tm_fc_dt.strftime('%Y%m%d%H%M')
    base = "https://apihub.kma.go.kr/api/typ02/openApi/MidFcstInfoService"
    t_res = fetch_api(f"{base}/getMidTa?dataType=JSON&regId={REG_ID_TEMP}&tmFc={tm_fc_str}&authKey={API_KEY}")
    if t_res is None:
        print(f"[중기예보] tmFc={tm_fc_str} 온도 API 실패 -> 육상 API 호출은 생략")
        return None
    l_res = fetch_api(f"{base}/getMidLandFcst?dataType=JSON&regId={REG_ID_LAND}&tmFc={tm_fc_str}&authKey={API_KEY}")
    if l_res is None:
        return None
    try:
        return (tm_fc_dt,
                t_res['response']['body']['items']['item'][0],
                l_res['response']['body']['items']['item'][0])
    except (KeyError, IndexError, TypeError) as e:
        print(f"[중기예보] tmFc={tm_fc_str} 파싱 실패: {type(e).__name__}: {e}")
        return None

def load_cached_events(ics_path):
    """기존 weather.ics에서 날짜별 이벤트를 raw 바이트로 캐싱"""
    cache = {}
    if not os.path.exists(ics_path):
        return cache
    try:
        with open(ics_path, 'rb') as f:
            cal = Calendar.from_ical(f.read())
        for component in cal.walk():
            if component.name == 'VEVENT':
                dtstart = component.get('dtstart')
                if dtstart:
                    d = dtstart.dt
                    if hasattr(d, 'strftime'):
                        d_str = d.strftime('%Y%m%d')
                        cache[d_str] = component.to_ical()
    except Exception as e:
        print(f"[캐시] {ics_path} 읽기 실패 -> 빈 캐시로 진행: {type(e).__name__}: {e}")
        return {}
    return cache

def event_from_cache(raw_ical):
    """raw 바이트에서 VEVENT 객체를 새로 파싱해서 반환"""
    try:
        wrapped = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + raw_ical + b"\r\nEND:VCALENDAR"
        cal = Calendar.from_ical(wrapped)
        for component in cal.walk():
            if component.name == 'VEVENT':
                return component
    except Exception as e:
        print(f"[캐시] 이벤트 파싱 실패 -> 건너뜀: {type(e).__name__}: {e}")
    return None

def main():
    now = datetime.now(SEOUL_TZ)
    today_str = now.strftime('%Y%m%d')
    update_ts = now.strftime('%Y-%m-%d %H:%M:%S')

    today_dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
    short_end_str = (today_dt + timedelta(days=3)).strftime('%Y%m%d')  # D+0~D+3 단기
    mid_start_dt  = today_dt + timedelta(days=MID_START_OFFSET)         # D+4부터 중기
    mid_end_dt    = today_dt + timedelta(days=MID_END_OFFSET)           # D+9까지

    cal = Calendar()
    cal.add('X-WR-CALNAME', '기상청 날씨')
    cal.add('X-WR-TIMEZONE', 'Asia/Seoul')
    processed_dates = set()
    api_fallback_occurred = False

    # --- [2. 기존 캐시 로드] ---
    cached_events = load_cached_events('weather.ics')
    print("캐시된 날짜들:", sorted(cached_events.keys()))

    # --- [3. 단기 예보: D+0 ~ D+3 시간별 상세] ---
    base_date, base_time = get_base_datetime(now)
    print(f"[단기예보] 요청 base_date={base_date} base_time={base_time} (now={now.strftime('%Y-%m-%d %H:%M:%S')})")
    short_items = fetch_short_items(base_date, base_time)
    if short_items is None:
        print(f"[단기예보] API 실패 (base_date={base_date}, base_time={base_time}) -> 캐시 재사용 예정")
        api_fallback_occurred = True
    forecast_map = parse_short_items(short_items or [])
    extremes = {}
    if any('TMP' in v for v in forecast_map.get(today_str, {}).values()):
        extremes[today_str] = today_extremes(forecast_map, today_str, base_date, base_time,
                                             cached_events.get(today_str))
    for event in build_short_events(forecast_map, now, today_str, short_end_str, LOCATION_NAME, update_ts,
                                    extremes):
        cal.add_component(event)
        processed_dates.add(str(event['uid'])[:8])

    # 단기 API 실패시 D+0~D+3 캐시 재사용
    for delta in range(4):
        d_str = (today_dt + timedelta(days=delta)).strftime('%Y%m%d')
        if d_str not in processed_dates and d_str in cached_events:
            event = event_from_cache(cached_events[d_str])
            if event:
                cal.add_component(event)
                processed_dates.add(d_str)

    # --- [4. 중기 예보: D+4 ~ D+9] ---
    # 발표분은 새 발표가 나오면 조회할 수 없으므로 "최신 -> 직전" 순으로 처음 성공한 하나만 쓴다.
    release = next(filter(None, map(fetch_mid_release, get_tmfc_candidates(now))), None)
    if release is None:
        print("[중기예보] 발표분 조회 전부 실패 -> 캐시 재사용 예정")
        api_fallback_occurred = True

    cur_dt = mid_start_dt
    while cur_dt <= mid_end_dt:
        d_str = cur_dt.strftime('%Y%m%d')

        # 1순위: 중기 API 데이터 (18시 발표는 5일 후부터라 18:30 이후 D+4는 필드가 없음)
        event = build_mid_event(cur_dt, *release, LOCATION_NAME, update_ts) if release else None

        # 2순위: 캐시 재사용 (낮에 만든 D+4 등)
        if event is None and d_str in cached_events:
            event = event_from_cache(cached_events[d_str])

        if event is not None:
            cal.add_component(event)
            processed_dates.add(d_str)
        else:
            api_fallback_occurred = True  # API로도 캐시로도 못 채운 날이 있음

        cur_dt += timedelta(days=1)

    print("최종 processed_dates:", sorted(processed_dates))
    with open('weather.ics', 'wb') as f:
        f.write(cal.to_ical())
    # 워크플로우가 시도 결과를 구간별로 병합할 수 있도록 단기/중기 API 갱신 여부를 남긴다.
    with open('result.json', 'w', encoding='utf-8') as f:
        json.dump({'short': short_items is not None, 'mid': release is not None, 'today': today_str}, f)

    if api_fallback_occurred:
        print("[결과] 일부 예보를 API에서 못 받아 캐시로 대체했습니다 (fallback 발생).")
        sys.exit(1)
    else:
        print("[결과] 모든 예보를 정상적으로 갱신했습니다.")
        sys.exit(0)

if __name__ == "__main__":
    main()
