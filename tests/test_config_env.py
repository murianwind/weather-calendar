"""설정 환경변수 기본값 시나리오 (BDD: Given / When / Then).

워크플로는 시크릿을 등록하지 않아도 env에 빈 문자열을 넣으므로, 빈 값도 기본값으로 처리해야 한다.
"""
import ast
import os
import subprocess
import sys

import pytest

os.environ.setdefault('KMA_API_KEY', 'test-key')
ROOT = os.path.join(os.path.dirname(__file__), '..')
sys.path.insert(0, ROOT)

import update_calendar as uc  # noqa: E402

CONFIG_NAMES = ('KMA_NX', 'KMA_NY', 'LOCATION_NAME', 'REG_ID_TEMP', 'REG_ID_LAND')
DEFAULTS = {'NX': 60, 'NY': 127, 'LOCATION_NAME': '내 위치',
            'REG_ID_TEMP': '11B10101', 'REG_ID_LAND': '11B00000'}


@pytest.mark.parametrize('raw', [None, '', '   '])
def test_unset_blank_or_whitespace_env_falls_back_to_default(monkeypatch, raw):
    # Given 환경변수가 없거나 빈 값(공백만 포함) / When 읽음 / Then 기본값
    if raw is None:
        monkeypatch.delenv('WC_TEST_SETTING', raising=False)
    else:
        monkeypatch.setenv('WC_TEST_SETTING', raw)
    assert uc.env_or_default('WC_TEST_SETTING', 'fallback') == 'fallback'


def test_set_env_value_is_used_as_is(monkeypatch):
    # Given 값이 등록됨 / When 읽음 / Then 등록한 값
    monkeypatch.setenv('WC_TEST_SETTING', '11H20201')
    assert uc.env_or_default('WC_TEST_SETTING', 'fallback') == '11H20201'


def test_surrounding_whitespace_is_trimmed(monkeypatch):
    # Given 시크릿을 붙여넣다 앞뒤에 공백이 들어감 / When 읽음 / Then 공백을 뺀 값
    monkeypatch.setenv('WC_TEST_SETTING', ' 11H20201 ')
    assert uc.env_or_default('WC_TEST_SETTING', 'fallback') == '11H20201'


def _run_import(env_overrides):
    """주어진 환경으로 update_calendar를 새 프로세스에서 import하고 설정 값을 출력한 결과."""
    env = {k: v for k, v in os.environ.items() if k not in CONFIG_NAMES}
    env.update(KMA_API_KEY='test-key', **env_overrides)
    code = ('import update_calendar as uc; '
            'print(repr((uc.NX, uc.NY, uc.LOCATION_NAME, uc.REG_ID_TEMP, uc.REG_ID_LAND)))')
    return subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env,
                          capture_output=True, text=True)


def _import_config(env_overrides):
    out = _run_import(env_overrides)
    assert out.returncode == 0, out.stderr
    return dict(zip(DEFAULTS, ast.literal_eval(out.stdout)))


def test_unregistered_secrets_passed_as_blank_use_defaults():
    # Given 워크플로가 등록 안 된 시크릿 다섯 개를 빈 문자열로 넘김
    # When 스크립트를 import / Then 멈추지 않고 모두 기본값
    assert _import_config({name: '' for name in CONFIG_NAMES}) == DEFAULTS


def test_registered_secrets_override_defaults():
    # Given 다섯 설정을 모두 등록 / When import / Then 등록 값(좌표는 정수)
    config = _import_config({'KMA_NX': '98', 'KMA_NY': '76', 'LOCATION_NAME': '부산',
                             'REG_ID_TEMP': '11H20201', 'REG_ID_LAND': '11H20000'})
    assert config == {'NX': 98, 'NY': 76, 'LOCATION_NAME': '부산',
                      'REG_ID_TEMP': '11H20201', 'REG_ID_LAND': '11H20000'}


def test_non_numeric_coordinate_stops_at_import():
    # Given 좌표에 숫자가 아닌 값이 등록됨 / When import
    # Then 기본 좌표로 바꾸지 않고 ValueError로 멈춤(엉뚱한 지역 예보를 막기 위해)
    out = _run_import({'KMA_NX': 'abc'})
    assert out.returncode != 0
    assert 'ValueError' in out.stderr
