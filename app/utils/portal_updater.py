"""In-App Portal-Updater (Git pull/replace + pip + DB-Migrationen + Wartungsmodus)."""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import shutil
import signal
import site
import subprocess
import sys
import sysconfig
import threading
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MAINTENANCE_LOCK_FILE = 'update_maintenance.lock'
UPDATE_STATUS_FILE = 'update_status.json'
_MAINTENANCE_STALE_SECONDS = 900  # 15 Minuten Sicherheits-Timeout

_update_thread_lock = threading.Lock()
_active_update_thread: threading.Thread | None = None

_GIT_CREDENTIAL_RE = re.compile(r'(https?://)[^/@\s]+@')

OPTIONAL_MIGRATIONS_DONE_FILE = 'optional_migrations_done.json'

OPTIONAL_MIGRATIONS: tuple[dict[str, str], ...] = (
    {
        'id': 'hycanvas',
        'script': 'migrations/migrate_hycanvas.sh',
        'env_profile': 'hycanvas',
        'env_flag': 'HYCANVAS_ENABLED',
        'label_key': 'settings.admin.system.updater.optional_migrations.hycanvas_label',
        'help_key': 'settings.admin.system.updater.optional_migrations.hycanvas_help',
    },
    {
        'id': 'rspamd',
        'script': 'migrations/migrate_rspamd.sh',
        'env_profile': 'rspamd',
        'env_flag': 'RSPAMD_ENABLED',
        'label_key': 'settings.admin.system.updater.optional_migrations.rspamd_label',
        'help_key': 'settings.admin.system.updater.optional_migrations.rspamd_help',
    },
)


def _read_dotenv_values(project_root: str) -> dict[str, str]:
    env_path = os.path.join(project_root, '.env')
    values: dict[str, str] = {}
    if not os.path.isfile(env_path):
        return values
    try:
        with open(env_path, 'r', encoding='utf-8', errors='replace') as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                k, v = line.split('=', 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def _optional_migrations_done_path(instance_path: str) -> str:
    return os.path.join(instance_path, OPTIONAL_MIGRATIONS_DONE_FILE)


def _get_recorded_optional_migrations(instance_path: str | None) -> set[str]:
    if not instance_path:
        return set()
    data = _read_json_file(_optional_migrations_done_path(instance_path))
    if not data:
        return set()
    completed = data.get('completed')
    if isinstance(completed, list):
        return {str(item).strip() for item in completed if str(item).strip()}
    return set()


def _mark_optional_migration_done(instance_path: str, mig_id: str) -> None:
    path = _optional_migrations_done_path(instance_path)
    recorded = _get_recorded_optional_migrations(instance_path)
    recorded.add(mig_id)
    try:
        _write_json_atomic(path, {
            'completed': sorted(recorded),
            'updated_at': _utc_iso(),
        })
    except OSError as exc:
        logger.warning('Konnte %s nicht aktualisieren: %s', path, exc)


def is_optional_migration_done(
    item: dict[str, str],
    project_root: str,
    instance_path: str | None = None,
    *,
    docker_containers: list[dict] | None = None,
    _dotenv: dict[str, str] | None = None,
    _recorded: set[str] | None = None,
) -> bool:
    """Prüft, ob eine optionale Migration bereits vollständig ausgeführt wurde."""
    profile = item.get('env_profile', '').strip().lower()
    if docker_containers is not None and profile:
        has_container = any(
            str(c.get('compose_service') or '').strip().lower() == profile
            or profile in str(c.get('name') or '').strip().lower()
            for c in docker_containers
        )
        if not has_container:
            return False

    recorded = _recorded if _recorded is not None else _get_recorded_optional_migrations(instance_path)
    if item['id'] in recorded:
        return True
    dotenv = _dotenv if _dotenv is not None else _read_dotenv_values(project_root)
    flag = item.get('env_flag', '').strip()
    if profile and flag:
        profiles = {p.strip().lower() for p in dotenv.get('COMPOSE_PROFILES', '').split(',') if p.strip()}
        flag_val = dotenv.get(flag, '').strip().lower()
        if profile in profiles and flag_val in ('1', 'true', 'yes', 'on'):
            return True
    return False


def get_optional_migrations(
    project_root: str,
    instance_path: str | None = None,
    *,
    docker_containers: list[dict] | None = None,
    include_completed: bool = False,
) -> list[dict[str, str]]:
    """Gibt verfügbare optionale Shell-Migrationen zurück (standardmäßig nur noch nicht ausgeführte)."""
    dotenv = _read_dotenv_values(project_root) if not include_completed else {}
    recorded = _get_recorded_optional_migrations(instance_path) if not include_completed else set()
    available: list[dict[str, str]] = []
    for item in OPTIONAL_MIGRATIONS:
        script_abs = os.path.join(project_root, item['script'])
        if not os.path.isfile(script_abs):
            continue
        if not include_completed and is_optional_migration_done(
            item,
            project_root,
            instance_path,
            docker_containers=docker_containers,
            _dotenv=dotenv,
            _recorded=recorded,
        ):
            continue
        available.append(dict(item))
    return available


def _normalize_optional_migrations(
    optional_migrations: list[str] | tuple[str, ...] | None,
    *,
    run_rspamd_migration: bool = False,
) -> list[str]:
    valid_ids = {item['id'] for item in OPTIONAL_MIGRATIONS}
    selected: list[str] = []
    for raw_id in (optional_migrations or []):
        mid = str(raw_id).strip()
        if mid in valid_ids and mid not in selected:
            selected.append(mid)
    if run_rspamd_migration and 'rspamd' not in selected:
        selected.append('rspamd')
    return selected


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _maintenance_lock_path(instance_path: str) -> str:
    return os.path.join(instance_path, MAINTENANCE_LOCK_FILE)


def _status_file_path(instance_path: str) -> str:
    return os.path.join(instance_path, UPDATE_STATUS_FILE)


def _sanitize_remote_url(url: str) -> str:
    return _GIT_CREDENTIAL_RE.sub(r'\1***@', (url or '').strip())


def _extract_repo_slug(url: str) -> str:
    """Extrahiert 'benutzername/reponame' aus einer Git-Remote-URL."""
    raw = (url or '').strip().rstrip('/')
    if not raw:
        return ''
    if raw.endswith('.git'):
        raw = raw[:-4]
    if '://' not in raw and ':' in raw:
        raw = raw.split(':', 1)[1]
    elif '://' in raw:
        from urllib.parse import urlparse
        parsed = urlparse(raw)
        raw = parsed.path or ''
    parts = [p for p in raw.strip('/').split('/') if p]
    if len(parts) >= 2:
        return f'{parts[-2]}/{parts[-1]}'
    return ''


def _is_gunicorn() -> bool:
    if os.environ.get('SERVER_SOFTWARE', '').lower().startswith('gunicorn'):
        return True
    try:
        ppid = os.getppid()
        cmdline_path = f'/proc/{ppid}/cmdline'
        if os.path.isfile(cmdline_path):
            with open(cmdline_path, 'rb') as fh:
                raw = fh.read().decode('utf-8', errors='ignore')
            return 'gunicorn' in raw.lower()
    except OSError:
        pass
    return False


def _read_json_file(path: str) -> dict | None:
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json_atomic(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f'{path}.tmp.{os.getpid()}'
    with open(tmp_path, 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _remove_file_quiet(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _collect_site_packages_dirs(python_exec: str) -> list[str]:
    """Ermittelt site-packages-Verzeichnisse für den verwendeten Python-Interpreter."""
    candidates: list[str] = []

    try:
        same_python = os.path.realpath(python_exec) == os.path.realpath(sys.executable)
    except OSError:
        same_python = False

    if same_python:
        try:
            candidates.extend(site.getsitepackages())
        except Exception:
            pass
        for key in ('purelib', 'platlib'):
            p = sysconfig.get_path(key)
            if p:
                candidates.append(p)

    # Fallback / explizites venv-Layout relativ zu python_exec
    venv_root = os.path.dirname(os.path.dirname(os.path.abspath(python_exec)))
    candidates.extend(glob.glob(os.path.join(venv_root, 'lib', 'python*', 'site-packages')))
    candidates.append(os.path.join(venv_root, 'Lib', 'site-packages'))

    seen: set[str] = set()
    result: list[str] = []
    for raw in candidates:
        if not raw:
            continue
        try:
            real = os.path.realpath(raw)
        except OSError:
            continue
        if real in seen or not os.path.isdir(real):
            continue
        if os.path.basename(real) not in ('site-packages', 'dist-packages'):
            continue
        seen.add(real)
        result.append(real)
    return result


def _cleanup_pip_leftovers(python_exec: str) -> int:
    """Entfernt unvollständige `~`-Verzeichnisse aus site-packages (Best-Effort)."""
    removed = 0
    for sp_dir in _collect_site_packages_dirs(python_exec):
        try:
            entries = list(os.scandir(sp_dir))
        except OSError:
            continue
        for entry in entries:
            if not entry.name.startswith('~'):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)
                removed += 1
            except OSError as exc:
                logger.debug('Konnte pip-Rest %s nicht entfernen: %s', entry.path, exc)
    return removed


def _summarize_pip_error(stderr: str, stdout: str, max_len: int = 800) -> str:
    """Extrahiert die eigentliche pip-Fehlermeldung ohne lange WARNING-Listen."""
    combined = ((stderr or '') + '\n' + (stdout or '')).strip()
    if not combined:
        return 'pip install fehlgeschlagen'

    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    error_lines = [line for line in lines if line.lower().startswith('error:')]
    if error_lines:
        summary = '\n'.join(error_lines)
    else:
        non_warning = [line for line in lines if not line.lower().startswith('warning:')]
        chosen = non_warning[-8:] if non_warning else lines[-8:]
        summary = '\n'.join(chosen)

    if len(summary) > max_len:
        summary = '…' + summary[-(max_len - 1):]
    return summary


def is_maintenance_mode_active(instance_path: str) -> bool:
    """True, solange ein Portal-Update läuft oder auf den Neustart wartet."""
    lock_path = _maintenance_lock_path(instance_path)
    if not os.path.exists(lock_path):
        return False
    try:
        age = time.time() - os.path.getmtime(lock_path)
        if age > _MAINTENANCE_STALE_SECONDS:
            with _update_thread_lock:
                thread_alive = _active_update_thread is not None and _active_update_thread.is_alive()
            if not thread_alive:
                _remove_file_quiet(lock_path)
                return False
    except OSError:
        return False
    return True


def get_update_status(instance_path: str) -> dict:
    """Aktueller Update-Status aus instance/update_status.json."""
    data = _read_json_file(_status_file_path(instance_path))
    if not data:
        return {
            'state': 'idle',
            'progress': 0,
            'step': '',
            'message': '',
            'error': None,
            'log': [],
            'maintenance': is_maintenance_mode_active(instance_path),
        }
    data['maintenance'] = is_maintenance_mode_active(instance_path)
    return data


def finalize_pending_update_on_boot(instance_path: str) -> None:
    """Räumt Wartungs-Lock nach erfolgreichem Server-Neustart auf."""
    status_path = _status_file_path(instance_path)
    lock_path = _maintenance_lock_path(instance_path)
    data = _read_json_file(status_path)

    if data and data.get('state') == 'restarting':
        _remove_file_quiet(lock_path)
        data['state'] = 'completed'
        data['progress'] = 100
        data['step'] = 'done'
        data['message'] = 'Update erfolgreich abgeschlossen.'
        data['finished_at'] = _utc_iso()
        log_lines = list(data.get('log') or [])
        log_lines.append('Server erfolgreich neu gestartet.')
        data['log'] = log_lines[-80:]
        try:
            _write_json_atomic(status_path, data)
        except OSError as exc:
            logger.warning('Konnte update_status.json nach Neustart nicht aktualisieren: %s', exc)
        return

    # Sicherheitsnetz für abgestürzte Updates
    if os.path.exists(lock_path):
        try:
            if (time.time() - os.path.getmtime(lock_path)) > _MAINTENANCE_STALE_SECONDS:
                _remove_file_quiet(lock_path)
        except OSError:
            pass


def _find_git_binary() -> str | None:
    found = shutil.which('git')
    if found:
        return found
    for candidate in ('/usr/bin/git', '/usr/local/bin/git', '/bin/git'):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _find_bash_binary() -> str | None:
    found = shutil.which('bash')
    if found:
        return found
    candidates = ['/bin/bash', '/usr/bin/bash', '/usr/local/bin/bash']
    if os.name == 'nt':
        program_files = os.environ.get('ProgramFiles', r'C:\Program Files')
        program_files_x86 = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
        candidates.extend([
            os.path.join(program_files, 'Git', 'bin', 'bash.exe'),
            os.path.join(program_files, 'Git', 'usr', 'bin', 'bash.exe'),
            os.path.join(program_files_x86, 'Git', 'bin', 'bash.exe'),
        ])
    for candidate in candidates:
        if os.path.isfile(candidate) and (os.name == 'nt' or os.access(candidate, os.X_OK)):
            return candidate
    return None


def _find_sudo_binary() -> str | None:
    if os.name == 'nt':
        return None
    found = shutil.which('sudo')
    if found:
        return found
    for candidate in ('/usr/bin/sudo', '/bin/sudo', '/usr/local/bin/sudo'):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _enriched_subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    if os.name != 'nt':
        path_val = env.get('PATH', '')
        for extra_dir in ('/usr/local/bin', '/usr/bin', '/bin'):
            if extra_dir not in path_val.split(os.pathsep):
                path_val = f'{path_val}{os.pathsep}{extra_dir}' if path_val else extra_dir
        env['PATH'] = path_val
    return env


def _run_git(project_root: str, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    git_bin = _find_git_binary() or 'git'
    cmd = [git_bin, '-c', f'safe.directory={project_root}', *args]
    env = os.environ.copy()
    path_val = env.get('PATH', '')
    for extra_dir in ('/usr/local/bin', '/usr/bin', '/bin'):
        if extra_dir not in path_val.split(os.pathsep):
            path_val = f'{path_val}{os.pathsep}{extra_dir}' if path_val else extra_dir
    env['PATH'] = path_val
    return subprocess.run(
        cmd,
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
    )


def get_updater_environment(project_root: str) -> dict:
    """Prüft, ob In-App-Updates in dieser Laufzeitumgebung möglich sind."""
    in_docker = os.path.exists('/.dockerenv') or os.environ.get('PRISMATEAMS_IN_DOCKER') == '1'
    git_bin = _find_git_binary()
    has_git_dir = os.path.isdir(os.path.join(project_root, '.git'))

    reason = None
    if in_docker:
        reason = 'docker'
    elif not has_git_dir:
        reason = 'no_git'
    elif not git_bin:
        reason = 'no_git_binary'

    info = {
        'available': reason is None,
        'reason': reason,
        'in_docker': in_docker,
        'has_git_dir': has_git_dir,
        'has_git_binary': bool(git_bin),
        'can_restart': _is_gunicorn(),
        'branch': '',
        'commit': '',
        'commit_date': '',
        'dirty': False,
        'remote_url': '',
        'repo_slug': '',
    }

    if git_bin and has_git_dir:
        try:
            res_branch = _run_git(project_root, ['rev-parse', '--abbrev-ref', 'HEAD'], timeout=10)
            if res_branch.returncode == 0:
                info['branch'] = res_branch.stdout.strip()

            res_commit = _run_git(project_root, ['rev-parse', '--short', 'HEAD'], timeout=10)
            if res_commit.returncode == 0:
                info['commit'] = res_commit.stdout.strip()

            res_date = _run_git(project_root, ['log', '-1', '--format=%ci'], timeout=10)
            if res_date.returncode == 0:
                info['commit_date'] = res_date.stdout.strip()

            res_status = _run_git(project_root, ['status', '--porcelain'], timeout=10)
            if res_status.returncode == 0:
                info['dirty'] = bool(res_status.stdout.strip())

            res_remote = _run_git(project_root, ['remote', 'get-url', 'origin'], timeout=10)
            if res_remote.returncode == 0:
                info['remote_url'] = _sanitize_remote_url(res_remote.stdout)
                info['repo_slug'] = _extract_repo_slug(info['remote_url'])
        except Exception as exc:
            logger.warning('Git-Status konnte nicht gelesen werden: %s', exc)

    return info


def check_for_updates(project_root: str) -> dict:
    """Führt git fetch aus und vergleicht HEAD mit origin/<branch>."""
    env = get_updater_environment(project_root)
    if not env['available']:
        return {'ok': False, 'error': env['reason'] or 'unavailable', 'env': env}

    branch = env['branch']
    if not branch or branch == 'HEAD':
        return {'ok': False, 'error': 'detached_head', 'env': env}

    fetch_res = _run_git(project_root, ['fetch', 'origin', branch, '--quiet'], timeout=45)
    if fetch_res.returncode != 0:
        err = (fetch_res.stderr or fetch_res.stdout or 'git fetch failed').strip()
        return {'ok': False, 'error': err, 'env': env}

    remote_ref = f'origin/{branch}'
    count_res = _run_git(project_root, ['rev-list', '--count', f'HEAD..{remote_ref}'], timeout=15)
    if count_res.returncode != 0:
        err = (count_res.stderr or 'git rev-list failed').strip()
        return {'ok': False, 'error': err, 'env': env}

    try:
        commits_behind = int(count_res.stdout.strip() or '0')
    except ValueError:
        commits_behind = 0

    commits = []
    if commits_behind > 0:
        log_res = _run_git(
            project_root,
            ['log', f'HEAD..{remote_ref}', '--format=%h\x1f%s\x1f%an\x1f%cr', '-n', '20'],
            timeout=15,
        )
        if log_res.returncode == 0:
            for line in log_res.stdout.splitlines():
                parts = line.split('\x1f')
                if len(parts) >= 4:
                    commits.append({
                        'hash': parts[0],
                        'subject': parts[1],
                        'author': parts[2],
                        'date': parts[3],
                    })

    diff_res = _run_git(project_root, ['diff', '--name-only', f'HEAD..{remote_ref}'], timeout=15)
    changed_files = [f.strip() for f in diff_res.stdout.splitlines() if f.strip()] if diff_res.returncode == 0 else []

    remote_commit_res = _run_git(project_root, ['rev-parse', '--short', remote_ref], timeout=10)
    remote_commit = remote_commit_res.stdout.strip() if remote_commit_res.returncode == 0 else ''

    has_migrations = any(
        f.startswith('migrations/migrate_') and f.endswith('.py')
        for f in changed_files
    )
    has_requirements = 'requirements.txt' in changed_files

    return {
        'ok': True,
        'up_to_date': commits_behind == 0,
        'commits_behind': commits_behind,
        'commits': commits,
        'changed_files_count': len(changed_files),
        'has_migrations': has_migrations,
        'has_requirements': has_requirements,
        'dirty': env['dirty'],
        'branch': branch,
        'repo_slug': env.get('repo_slug', ''),
        'current_commit': env['commit'],
        'remote_commit': remote_commit,
        'can_restart': env['can_restart'],
        'checked_at': _utc_iso(),
    }


def start_portal_update(
    project_root: str,
    instance_path: str,
    *,
    force_replace: bool = False,
    run_rspamd_migration: bool = False,
    optional_migrations: list[str] | tuple[str, ...] | None = None,
    migrations_only: bool = False,
    sudo_password: str | None = None,
    user_id: int | None = None,
) -> tuple[bool, str]:
    """Startet das Portal-Update asynchron und aktiviert den Wartungsmodus."""
    global _active_update_thread

    env = get_updater_environment(project_root)
    if not env['available']:
        return False, env['reason'] or 'unavailable'

    branch = env['branch']
    if not branch or branch == 'HEAD':
        return False, 'detached_head'

    selected_migrations = _normalize_optional_migrations(
        optional_migrations,
        run_rspamd_migration=run_rspamd_migration,
    )
    if migrations_only and not selected_migrations:
        return False, 'no_migrations_selected'

    with _update_thread_lock:
        if _active_update_thread is not None and _active_update_thread.is_alive():
            return False, 'already_running'
        if is_maintenance_mode_active(instance_path):
            return False, 'already_running'

        lock_path = _maintenance_lock_path(instance_path)
        status_path = _status_file_path(instance_path)

        try:
            _write_json_atomic(lock_path, {
                'started_at': _utc_iso(),
                'started_by': user_id,
                'pid': os.getpid(),
            })
            _write_json_atomic(status_path, {
                'state': 'running',
                'progress': 5,
                'step': 'prepare',
                'message': 'Wartungsmodus aktiviert, Update wird vorbereitet...',
                'error': None,
                'log': ['Wartungsmodus aktiviert.'],
                'started_at': _utc_iso(),
                'branch': branch,
                'old_commit': env['commit'],
                'can_restart': env['can_restart'],
            })
        except OSError as exc:
            _remove_file_quiet(lock_path)
            return False, str(exc)

        thread = threading.Thread(
            target=_run_update_worker,
            args=(
                project_root,
                instance_path,
                branch,
                sys.executable,
                force_replace,
                env['can_restart'],
                selected_migrations,
                migrations_only,
                sudo_password,
            ),
            daemon=True,
            name='portal-updater-worker',
        )
        _active_update_thread = thread
        thread.start()

    return True, 'started'


def _run_update_worker(
    project_root: str,
    instance_path: str,
    branch: str,
    python_exec: str,
    force_replace: bool,
    can_restart: bool,
    optional_migrations: list[str] | tuple[str, ...] | bool = False,
    migrations_only: bool = False,
    sudo_password: str | None = None,
) -> None:
    if isinstance(optional_migrations, bool):
        selected_migrations = ['rspamd'] if optional_migrations else []
    else:
        selected_migrations = _normalize_optional_migrations(optional_migrations)
    lock_path = _maintenance_lock_path(instance_path)
    status_path = _status_file_path(instance_path)
    log_lines: list[str] = ['Wartungsmodus aktiviert.']

    def _update_state(state: str, progress: int, step: str, message: str, *, error: str | None = None, extra: dict | None = None):
        if message:
            log_lines.append(message)
        payload = {
            'state': state,
            'progress': progress,
            'step': step,
            'message': message,
            'error': error,
            'log': log_lines[-80:],
            'updated_at': _utc_iso(),
            'branch': branch,
            'can_restart': can_restart,
        }
        if extra:
            payload.update(extra)
        _write_json_atomic(status_path, payload)

    try:
        new_short = ''
        if not migrations_only:
            # 1. Git Fetch
            _update_state('running', 15, 'fetch', f'Lade Änderungen von origin/{branch}...')
            fetch_res = _run_git(project_root, ['fetch', 'origin', branch], timeout=60)
            if fetch_res.returncode != 0:
                raise RuntimeError((fetch_res.stderr or fetch_res.stdout or 'git fetch fehlgeschlagen').strip())

            old_head_res = _run_git(project_root, ['rev-parse', 'HEAD'], timeout=10)
            old_head = old_head_res.stdout.strip() if old_head_res.returncode == 0 else ''

            # 2. Git Pull / Replace
            if force_replace:
                _update_state('running', 35, 'pull', f'Ersetze lokalen Stand mit origin/{branch} (git reset --hard)...')
                pull_res = _run_git(project_root, ['reset', '--hard', f'origin/{branch}'], timeout=60)
            else:
                _update_state('running', 35, 'pull', f'Aktualisiere Dateien (git pull --ff-only origin {branch})...')
                pull_res = _run_git(project_root, ['pull', '--ff-only', 'origin', branch], timeout=60)

            if pull_res.returncode != 0:
                raise RuntimeError((pull_res.stderr or pull_res.stdout or 'git pull fehlgeschlagen').strip())

            new_head_res = _run_git(project_root, ['rev-parse', 'HEAD'], timeout=10)
            new_head = new_head_res.stdout.strip() if new_head_res.returncode == 0 else ''
            new_short_res = _run_git(project_root, ['rev-parse', '--short', 'HEAD'], timeout=10)
            new_short = new_short_res.stdout.strip() if new_short_res.returncode == 0 else ''

            changed_files: list[str] = []
            if old_head and new_head and old_head != new_head:
                diff_res = _run_git(project_root, ['diff', '--name-only', f'{old_head}..{new_head}'], timeout=15)
                if diff_res.returncode == 0:
                    changed_files = [f.strip() for f in diff_res.stdout.splitlines() if f.strip()]

            # 3. Python-Abhängigkeiten bei Bedarf aktualisieren
            if 'requirements.txt' in changed_files:
                cleaned = _cleanup_pip_leftovers(python_exec)
                if cleaned:
                    log_lines.append(f'{cleaned} unvollständige Paket-Reste (~*) bereinigt.')
                _update_state('running', 55, 'dependencies', 'Aktualisiere Python-Pakete (requirements.txt)...')
                pip_res = subprocess.run(
                    [
                        python_exec,
                        '-m',
                        'pip',
                        'install',
                        '--no-input',
                        '--prefer-binary',
                        '--disable-pip-version-check',
                        '-r',
                        'requirements.txt',
                    ],
                    cwd=project_root,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=600,
                )
                _cleanup_pip_leftovers(python_exec)
                if pip_res.returncode != 0:
                    raw_lines = [
                        ln.strip()
                        for ln in ((pip_res.stderr or '') + '\n' + (pip_res.stdout or '')).splitlines()
                        if ln.strip()
                    ]
                    log_lines.extend(raw_lines[-25:])
                    raise RuntimeError(_summarize_pip_error(pip_res.stderr, pip_res.stdout))
            else:
                _update_state('running', 55, 'dependencies', 'Keine neuen Python-Abhängigkeiten.')

            # 4. DB-Migrationen über migrations/run_all.py ausführen
            _update_state('running', 75, 'migrations', 'Führe Datenbank-Migrationen aus...')
            mig_script = os.path.join(project_root, 'migrations', 'run_all.py')
            if os.path.isfile(mig_script):
                mig_env = os.environ.copy()
                mig_env['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
                mig_res = subprocess.run(
                    [python_exec, mig_script],
                    cwd=project_root,
                    env=mig_env,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=300,
                )
                if mig_res.returncode != 0:
                    err_out = (mig_res.stderr or mig_res.stdout or 'DB-Migration fehlgeschlagen').strip()
                    raise RuntimeError(err_out[-1500:])
            else:
                log_lines.append('migrations/run_all.py nicht gefunden – übersprungen.')

        # 4b. Optionale Shell-Migrationen (z. B. HyCanvas, Rspamd)
        if selected_migrations:
            mig_by_id = {item['id']: item for item in OPTIONAL_MIGRATIONS}
            bash_bin = _find_bash_binary()
            if not bash_bin:
                raise RuntimeError('Bash-Interpreter nicht gefunden (erforderlich für optionale Shell-Migrationen).')
            opt_env = _enriched_subprocess_env()
            sudo_bin = _find_sudo_binary()
            is_root = hasattr(os, 'geteuid') and os.geteuid() == 0
            can_nopass_sudo = False
            if sudo_bin and not is_root and not sudo_password:
                try:
                    nopass_res = subprocess.run(
                        [sudo_bin, '-n', 'true'],
                        env=opt_env,
                        capture_output=True,
                        timeout=5,
                    )
                    can_nopass_sudo = (nopass_res.returncode == 0)
                except Exception:
                    can_nopass_sudo = False

            total_opt = len(selected_migrations)
            for idx, mig_id in enumerate(selected_migrations, start=1):
                item = mig_by_id.get(mig_id)
                if not item:
                    continue
                rel_script = item['script']
                abs_script = os.path.join(project_root, rel_script)
                pct = 80 + int(10 * idx / max(total_opt, 1))
                _update_state('running', pct, 'migrations', f'Führe optionale Migration aus ({rel_script})...')
                if not os.path.isfile(abs_script):
                    log_lines.append(f'{rel_script} nicht gefunden – übersprungen.')
                    continue

                run_input = None
                if is_root:
                    cmd = [bash_bin, abs_script]
                elif sudo_password and sudo_bin:
                    cmd = [sudo_bin, '-S', '-p', '', bash_bin, abs_script]
                    run_input = f'{sudo_password}\n'
                elif can_nopass_sudo and sudo_bin:
                    cmd = [sudo_bin, '-n', bash_bin, abs_script]
                else:
                    cmd = [bash_bin, abs_script]

                opt_res = subprocess.run(
                    cmd,
                    cwd=project_root,
                    env=opt_env,
                    input=run_input,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=300,
                )
                raw_out = [
                    (ln.strip().replace(sudo_password, '***') if sudo_password else ln.strip())
                    for ln in ((opt_res.stdout or '') + '\n' + (opt_res.stderr or '')).splitlines()
                    if ln.strip()
                ]
                log_lines.extend(raw_out[-25:])
                if opt_res.returncode != 0:
                    err_out = (opt_res.stderr or opt_res.stdout or f'{rel_script} fehlgeschlagen').strip()
                    if sudo_password:
                        err_out = err_out.replace(sudo_password, '***')
                    raise RuntimeError(err_out[-1500:])
                _mark_optional_migration_done(instance_path, mig_id)

        # 5. Server-Neustart
        if can_restart:
            _update_state(
                'restarting',
                95,
                'restart',
                'Starte Portal-Server neu...',
                extra={'new_commit': new_short},
            )
            time.sleep(1.5)
            try:
                os.kill(os.getppid(), signal.SIGTERM)
            except OSError as kill_exc:
                logger.warning('Konnte Gunicorn-Master nicht signalisieren: %s', kill_exc)
                _remove_file_quiet(lock_path)
                _update_state(
                    'completed_restart_required',
                    100,
                    'done',
                    'Dateien & Migrationen abgeschlossen. Bitte Server manuell neu starten.',
                    extra={'new_commit': new_short, 'finished_at': _utc_iso()},
                )
        else:
            _remove_file_quiet(lock_path)
            _update_state(
                'completed_restart_required',
                100,
                'done',
                'Dateien & Migrationen abgeschlossen. Manueller Server-Neustart erforderlich (kein Gunicorn erkannt).',
                extra={'new_commit': new_short, 'finished_at': _utc_iso()},
            )
    except Exception as exc:
        logger.error('Portal-Update fehlgeschlagen: %s', exc)
        _remove_file_quiet(lock_path)
        try:
            _update_state(
                'error',
                0,
                'error',
                f'Update fehlgeschlagen: {exc}',
                error=str(exc),
                extra={'finished_at': _utc_iso()},
            )
        except OSError:
            pass
