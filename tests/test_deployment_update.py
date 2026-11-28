import os
from pathlib import Path
import shlex
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / 'linux' / 'update-website.sh'


def command(*args, cwd=None, env=None, check=True):
    return subprocess.run(
        args, cwd=cwd, env=env, check=check, text=True, capture_output=True
    )


def executable(path, text):
    path.write_text('#!/bin/sh\n' + text)
    path.chmod(0o755)


def setup_update(tmp_path):
    remote = tmp_path / 'remote.git'
    source = tmp_path / 'source'
    repo = tmp_path / 'website'
    tools = tmp_path / 'tools'
    venvs = tmp_path / 'venvs'
    state = tmp_path / 'state'
    for path in (tools, venvs, state):
        path.mkdir()
    command('git', 'init', '--bare', str(remote))
    command('git', 'init', '-b', 'master', str(source))
    command('git', 'config', 'user.email', 'test@example.invalid', cwd=source)
    command('git', 'config', 'user.name', 'Test', cwd=source)
    (source / 'requirements.txt').write_text('example==1\n')
    (source / 'application.py').write_text('first\n')
    command('git', 'add', '.', cwd=source)
    command('git', 'commit', '-m', 'initial', cwd=source)
    command('git', 'remote', 'add', 'origin', str(remote), cwd=source)
    command('git', 'push', 'origin', 'master', cwd=source)
    command('git', 'clone', '-b', 'master', str(remote), str(repo))
    (source / 'application.py').write_text('second\n')
    command('git', 'commit', '-am', 'update', cwd=source)
    command('git', 'push', 'origin', 'master', cwd=source)

    executable(tools / 'runuser', 'shift 3\nexec "$@"\n')
    executable(tools / 'flock', 'exit 0\n')
    executable(tools / 'systemctl', 'echo "$*" >> "$CALLS"\n'
               '[ "${FAIL_RESTART:-0}" != 1 ]\n')
    executable(tools / 'mv', shlex.quote(sys.executable) +
               ' -c \'import os, sys; os.replace(sys.argv[1], sys.argv[2])\' "$2" "$3"\n')
    executable(tools / 'python3', '''mkdir -p "$3/bin"
cat > "$3/bin/python" <<'EOF'
#!/bin/sh
[ "${FAIL_PIP:-0}" != 1 ]
EOF
chmod +x "$3/bin/python"
''')
    env = {
        **os.environ,
        'PATH': str(tools) + os.pathsep + os.environ['PATH'],
        'WEBSITE_DIR': str(repo),
        'WEBSITE_VENVS': str(venvs),
        'WEBSITE_STATE': str(state),
        'WEBSITE_LOCK': str(tmp_path / 'lock'),
        'CALLS': str(tmp_path / 'calls'),
    }
    return source, repo, state, env


def run_update(env):
    return command('bash', str(SCRIPT), env=env, check=False)


def test_updates_once_and_retries_failed_restart(tmp_path):
    source, repo, state, env = setup_update(tmp_path)
    target = command('git', 'rev-parse', 'HEAD', cwd=source).stdout.strip()

    failed = run_update({**env, 'FAIL_RESTART': '1'})
    assert failed.returncode != 0
    assert not (state / 'applied-commit').exists()
    assert (repo / 'application.py').read_text() == 'second\n'

    assert run_update(env).returncode == 0
    assert (state / 'applied-commit').read_text().strip() == target
    assert (repo / '.venv').resolve() == Path(env['WEBSITE_VENVS']) / target
    assert run_update(env).returncode == 0
    assert Path(env['CALLS']).read_text().splitlines() == [
        'restart pirates-website.service',
        'restart pirates-website.service',
    ]


def test_dependency_failure_does_not_change_checkout(tmp_path):
    _, repo, state, env = setup_update(tmp_path)
    failed = run_update({**env, 'FAIL_PIP': '1'})
    assert failed.returncode != 0
    assert (repo / 'application.py').read_text() == 'first\n'
    assert not (state / 'applied-commit').exists()
    assert not Path(env['CALLS']).exists()
    assert run_update(env).returncode == 0


def test_tracked_local_changes_are_not_overwritten(tmp_path):
    _, repo, _, env = setup_update(tmp_path)
    (repo / 'application.py').write_text('local edit\n')
    result = run_update(env)
    assert result.returncode != 0
    assert 'tracked local changes' in result.stderr
    assert (repo / 'application.py').read_text() == 'local edit\n'
    assert not Path(env['CALLS']).exists()


def test_existing_venv_directory_is_not_replaced(tmp_path):
    _, repo, _, env = setup_update(tmp_path)
    (repo / '.venv').mkdir()
    result = run_update(env)
    assert result.returncode != 0
    assert 'must be a symlink' in result.stderr
    assert (repo / '.venv').is_dir()
    assert (repo / 'application.py').read_text() == 'first\n'
    assert not Path(env['CALLS']).exists()
