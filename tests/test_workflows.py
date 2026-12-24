"""워크플로 점검 항목(#16 최신 커밋 체크아웃·push 재시도, #17 변경 없음 분기, #18 테스트 워크플로,
#19 Node 24 액션) 시나리오 (BDD: Given / When / Then)."""
import os
import re
import subprocess

import pytest
import yaml

ROOT = os.path.join(os.path.dirname(__file__), '..')
WORKFLOWS = os.path.join(ROOT, '.github', 'workflows')
SHA_PIN = re.compile(r'^[\w.-]+/[\w.-]+@[0-9a-f]{40}$')


def load(name):
    with open(os.path.join(WORKFLOWS, name), encoding='utf-8') as f:
        return yaml.safe_load(f)


def raw(name):
    with open(os.path.join(WORKFLOWS, name), encoding='utf-8') as f:
        return f.read()


def all_steps(workflow):
    for job in workflow['jobs'].values():
        yield from job['steps']


def step(workflow, job, name):
    return next(s for s in workflow['jobs'][job]['steps'] if s['name'] == name)


def on(workflow):
    # PyYAML은 키 on을 True로 읽는다.
    return workflow.get('on', workflow.get(True))


# ---------------------------------------------------------------------------
# Feature: 액션은 Node 24를 기본 지원하는 버전을 커밋 SHA로 고정해 쓴다 (#19)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('name', ['update.yml', 'tests.yml'])
def test_every_action_is_pinned_to_a_commit_sha_with_version_comment(name):
    uses = [s['uses'] for s in all_steps(load(name)) if 'uses' in s]
    assert uses
    for ref in uses:
        assert SHA_PIN.match(ref), ref
    # 사람이 읽을 수 있게 줄 끝에 버전 주석을 남긴다.
    for line in raw(name).splitlines():
        if 'uses:' in line:
            assert re.search(r'# v\d+\.\d+\.\d+$', line), line


@pytest.mark.parametrize('name', ['update.yml', 'tests.yml'])
def test_node24_force_variable_is_gone(name):
    assert 'FORCE_JAVASCRIPT_ACTIONS_TO_NODE24' not in raw(name)


def test_dependabot_watches_github_actions_weekly():
    with open(os.path.join(ROOT, '.github', 'dependabot.yml'), encoding='utf-8') as f:
        config = yaml.safe_load(f)
    actions = [u for u in config['updates'] if u['package-ecosystem'] == 'github-actions']
    assert actions and actions[0]['schedule']['interval'] == 'weekly'


def test_dependabot_watches_pinned_requirements_weekly():
    # Given Dependabot 설정의 pip 항목은
    with open(os.path.join(ROOT, '.github', 'dependabot.yml'), encoding='utf-8') as f:
        config = yaml.safe_load(f)
    pip = [u for u in config['updates'] if u['package-ecosystem'] == 'pip']
    # Then 루트의 requirements.txt 고정 버전을 매주 확인한다
    assert len(pip) == 1
    assert pip[0]['directory'] == '/'
    assert pip[0]['schedule']['interval'] == 'weekly'
    # And 갱신은 한 PR로 묶는다
    assert any(group.get('patterns') == ['*'] for group in pip[0].get('groups', {}).values())


# ---------------------------------------------------------------------------
# Feature: 대기하던 실행도 실행 시점의 브랜치 최신 커밋을 받는다 (#16)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('job', ['fetch', 'commit'])
def test_checkout_uses_branch_head_not_trigger_sha(job):
    checkout = step(load('update.yml'), job, 'Checkout code')
    assert checkout['with']['ref'] == '${{ github.ref_name }}'


def test_fetch_job_does_not_keep_push_credentials():
    checkout = step(load('update.yml'), 'fetch', 'Checkout code')
    assert checkout['with']['persist-credentials'] is False


# ---------------------------------------------------------------------------
# Feature: 커밋 스텝은 weather.ics 변경만 보고, push가 거절되면 최신 커밋 위로 다시 올린다 (#16, #17)
# ---------------------------------------------------------------------------
def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_repo(tmp_path, shallow=False):
    """원격(bare)과 그것을 클론한 작업 폴더. weather.ics가 이미 커밋돼 있다."""
    remote = tmp_path / 'remote.git'
    git(tmp_path, 'init', '-q', '--bare', '-b', 'main', str(remote))
    seed = tmp_path / 'seed'
    git(tmp_path, 'clone', '-q', str(remote), str(seed))
    git(seed, 'config', 'user.name', 't')
    git(seed, 'config', 'user.email', 't@t')
    (seed / 'weather.ics').write_text('old\n')
    git(seed, 'add', '.')
    git(seed, 'commit', '-q', '-m', 'seed')
    git(seed, 'push', '-q', 'origin', 'HEAD:main')
    work = tmp_path / 'work'
    # 실제 checkout처럼 얕은 클론(--depth 1)도 만들 수 있다.
    source = f'file://{remote}' if shallow else str(remote)
    git(tmp_path, 'clone', '-q', *(['--depth', '1'] if shallow else []), source, str(work))
    return {'remote': remote, 'seed': seed, 'work': work}


@pytest.fixture
def repo(tmp_path):
    """Given 원격(bare)과 그것을 클론한 작업 폴더."""
    return make_repo(tmp_path)


def push_from_seed(repo, path, content, message):
    (repo['seed'] / path).write_text(content)
    git(repo['seed'], 'add', '.')
    git(repo['seed'], 'commit', '-q', '-m', message)
    git(repo['seed'], 'push', '-q', 'origin', 'HEAD:main')


def run_commit_step(work, path_prefix=None):
    script = step(load('update.yml'), 'commit', 'Commit and Push changes')['run']
    env = dict(os.environ, BRANCH='main', GIT_TERMINAL_PROMPT='0')
    if path_prefix:
        env['PATH'] = f"{path_prefix}{os.pathsep}{env['PATH']}"
    return subprocess.run(['bash', '-e', '-c', script], cwd=work, env=env,
                          capture_output=True, text=True, check=False)


def remote_log(repo):
    return git(repo['remote'], 'log', '--format=%s', 'main').splitlines()


def test_unchanged_calendar_with_untracked_download_folders_is_not_committed(repo):
    # Given weather.ics는 그대로이고, 병합 스텝이 만든 추적 안 되는 attempts/·reports/만 있다
    (repo['work'] / 'attempts').mkdir()
    (repo['work'] / 'attempts' / 'x.json').write_text('{}')
    (repo['work'] / 'reports').mkdir()
    # When 커밋 스텝을 실행하면
    result = run_commit_step(repo['work'])
    # Then 실패하지 않고 '변경 없음'으로 끝나며 새 커밋이 없다
    assert result.returncode == 0, result.stderr
    assert 'No changes to commit' in result.stdout
    assert remote_log(repo) == ['seed']


def test_changed_calendar_is_committed_and_pushed(repo):
    (repo['work'] / 'weather.ics').write_text('new\n')
    result = run_commit_step(repo['work'])
    assert result.returncode == 0, result.stderr
    log = remote_log(repo)
    assert len(log) == 2 and log[0].startswith('Update weather.ics [')
    assert git(repo['remote'], 'show', 'main:weather.ics') == 'new'


def test_push_rejected_by_newer_remote_commit_is_retried_on_top_of_it(repo):
    # Given 작업 폴더를 받은 뒤 원격에 다른 커밋(코드 변경)이 올라왔다
    push_from_seed(repo, 'update_calendar.py', '# changed\n', 'code change')
    (repo['work'] / 'weather.ics').write_text('new\n')
    # When 커밋 스텝을 실행하면
    result = run_commit_step(repo['work'])
    # Then 원격 최신 커밋 위로 다시 올려 push에 성공한다
    assert result.returncode == 0, result.stderr + result.stdout
    log = remote_log(repo)
    assert log[0].startswith('Update weather.ics [') and log[1] == 'code change'
    assert git(repo['remote'], 'show', 'main:weather.ics') == 'new'


def test_retry_works_from_shallow_clone_after_several_remote_commits(tmp_path):
    # Given 실제 checkout처럼 얕은 클론(--depth 1)이고, 그 뒤 원격에 커밋이 두 개 올라왔다
    repo = make_repo(tmp_path, shallow=True)
    push_from_seed(repo, 'a.txt', 'a\n', 'remote 1')
    push_from_seed(repo, 'b.txt', 'b\n', 'remote 2')
    (repo['work'] / 'weather.ics').write_text('new\n')
    # When 커밋 스텝을 실행하면 / Then 그 위로 다시 올려 push에 성공한다
    result = run_commit_step(repo['work'])
    assert result.returncode == 0, result.stderr + result.stdout
    assert remote_log(repo)[1:3] == ['remote 2', 'remote 1']
    assert git(repo['remote'], 'show', 'main:weather.ics') == 'new'


def test_conflicting_remote_calendar_fails_without_leaving_rebase(repo):
    # Given 원격에서 weather.ics의 같은 줄이 먼저 바뀌었다
    push_from_seed(repo, 'weather.ics', 'other\n', 'other calendar')
    (repo['work'] / 'weather.ics').write_text('new\n')
    # When 커밋 스텝을 실행하면
    result = run_commit_step(repo['work'])
    # Then 충돌로 실패하고, 원격은 그대로이며, 작업 폴더에 진행 중인 rebase가 남지 않는다
    assert result.returncode == 1
    assert '충돌' in result.stdout
    assert git(repo['remote'], 'show', 'main:weather.ics') == 'other'
    git_dir = repo['work'] / '.git'
    assert not (git_dir / 'rebase-merge').exists() and not (git_dir / 'rebase-apply').exists()


def test_push_rejected_every_time_gives_up_after_three_tries(repo):
    # Given 원격이 push를 항상 거절한다
    hook = repo['remote'] / 'hooks' / 'pre-receive'
    hook.write_text('#!/bin/sh\nexit 1\n')
    hook.chmod(0o755)
    (repo['work'] / 'weather.ics').write_text('new\n')
    # When 커밋 스텝을 실행하면 / Then 3번 시도한 뒤 실패로 끝난다
    result = run_commit_step(repo['work'])
    assert result.returncode == 1
    assert result.stdout.count('::warning::push가 거절됐습니다') == 3
    assert 'push를 3번 시도했지만' in result.stdout
    assert remote_log(repo) == ['seed']


def test_failed_fetch_moves_on_to_next_try_instead_of_reporting_conflict(repo):
    # Given 원격 fetch가 잠깐 실패한다(원격 주소를 없는 곳으로 바꿔 push·fetch 모두 실패)
    git(repo['work'], 'remote', 'set-url', 'origin', str(repo['remote']) + '-missing')
    (repo['work'] / 'weather.ics').write_text('new\n')
    result = run_commit_step(repo['work'])
    # Then '충돌'로 바로 끝내지 않고 남은 시도를 이어 간 뒤 실패로 끝난다
    assert result.returncode == 1
    assert '충돌' not in result.stdout
    assert result.stdout.count('::warning::원격 최신 커밋을 받지 못했습니다') == 3


def test_fetch_failing_once_recovers_on_next_try(repo, tmp_path):
    # Given 원격에 다른 커밋이 있고, 첫 git fetch만 실패한다
    push_from_seed(repo, 'update_calendar.py', '# changed\n', 'code change')
    real_git = subprocess.run(['bash', '-c', 'command -v git'], capture_output=True, text=True,
                              check=True).stdout.strip()
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    marker = tmp_path / 'fetch-failed-once'
    (bin_dir / 'git').write_text(
        '#!/bin/sh\n'
        f'if [ "$1" = fetch ] && [ ! -e "{marker}" ]; then touch "{marker}"; exit 1; fi\n'
        f'exec "{real_git}" "$@"\n')
    (bin_dir / 'git').chmod(0o755)
    (repo['work'] / 'weather.ics').write_text('new\n')
    # When 커밋 스텝을 실행하면
    result = run_commit_step(repo['work'], path_prefix=bin_dir)
    # Then 다음 시도에서 받아 다시 올린 뒤 push에 성공한다
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.count('::warning::원격 최신 커밋을 받지 못했습니다') == 1
    log = remote_log(repo)
    assert log[0].startswith('Update weather.ics [') and log[1] == 'code change'


def test_commit_step_does_not_change_global_git_config():
    script = step(load('update.yml'), 'commit', 'Commit and Push changes')['run']
    assert '--global' not in script


def test_commit_step_receives_branch_name():
    commit = step(load('update.yml'), 'commit', 'Commit and Push changes')
    assert commit['env']['BRANCH'] == '${{ github.ref_name }}'


# ---------------------------------------------------------------------------
# Feature: push와 pull_request에서 테스트가 자동으로 돈다 (#18)
# ---------------------------------------------------------------------------
def test_tests_workflow_runs_pytest_on_push_and_pull_request():
    workflow = load('tests.yml')
    triggers = on(workflow)
    assert 'push' in triggers and 'pull_request' in triggers
    runs = ' '.join(s.get('run', '') for s in all_steps(workflow))
    assert 'pip install -r requirements-dev.txt' in runs
    assert 'pytest' in runs


def test_tests_workflow_skips_calendar_only_commits_and_reads_only():
    workflow = load('tests.yml')
    # 3시간마다 올라오는 weather.ics 갱신 커밋으로는 돌지 않는다
    assert on(workflow)['push']['paths-ignore'] == ['weather.ics']
    assert workflow['permissions'] == {'contents': 'read'}


def test_tests_workflow_uses_same_python_as_update_workflow():
    def python_version(name, job):
        return next(s['with']['python-version'] for s in load(name)['jobs'][job]['steps']
                    if 'setup-python' in s.get('uses', ''))
    assert python_version('tests.yml', 'test') == python_version('update.yml', 'fetch')
