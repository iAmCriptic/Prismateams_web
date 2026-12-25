"""Tests für den In-App Portal-Updater und den Wartungsmodus."""

import json
import os
import time

from app import db
from app.models.role import UserAdminCardPermission
from app.models.user import User
from app.utils.portal_updater import (
    MAINTENANCE_LOCK_FILE,
    UPDATE_STATUS_FILE,
    _sanitize_remote_url,
    finalize_pending_update_on_boot,
    get_update_status,
    is_maintenance_mode_active,
)


def _make_user(email, is_admin=False):
    user = User(
        email=email,
        first_name='Updater',
        last_name='Tester',
        is_admin=is_admin,
        is_guest=False,
        is_email_confirmed=True,
        has_full_access=True,
        is_active=True,
    )
    user.set_password('secret123')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, user):
    client.post('/logout', follow_redirects=True)
    resp = client.post(
        '/login',
        data={'email': user.email, 'password': 'secret123'},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def test_sanitize_remote_url_masks_credentials():
    assert _sanitize_remote_url('https://user:ghp_secret@github.com/org/repo.git') == 'https://***@github.com/org/repo.git'
    assert _sanitize_remote_url('git@github.com:org/repo.git') == 'git@github.com:org/repo.git'


def test_finalize_pending_update_clears_lock_after_restarting(tmp_path):
    inst = str(tmp_path)
    lock_path = os.path.join(inst, MAINTENANCE_LOCK_FILE)
    status_path = os.path.join(inst, UPDATE_STATUS_FILE)

    with open(lock_path, 'w', encoding='utf-8') as fh:
        fh.write('{}')
    with open(status_path, 'w', encoding='utf-8') as fh:
        json.dump({'state': 'restarting', 'progress': 95, 'log': ['Restart...']}, fh)

    assert is_maintenance_mode_active(inst) is True

    finalize_pending_update_on_boot(inst)

    assert is_maintenance_mode_active(inst) is False
    assert not os.path.exists(lock_path)
    st = get_update_status(inst)
    assert st['state'] == 'completed'
    assert st['progress'] == 100


def test_stale_maintenance_lock_auto_clears(tmp_path):
    inst = str(tmp_path)
    lock_path = os.path.join(inst, MAINTENANCE_LOCK_FILE)
    with open(lock_path, 'w', encoding='utf-8') as fh:
        fh.write('{}')
    old_time = time.time() - 2000
    os.utime(lock_path, (old_time, old_time))

    assert is_maintenance_mode_active(inst) is False
    assert not os.path.exists(lock_path)


def test_updater_endpoints_require_full_admin(app, client):
    limited = _make_user('limited_sys@example.com', is_admin=False)
    db.session.add(UserAdminCardPermission(user_id=limited.id, card_key='admin_system'))
    db.session.add(UserAdminCardPermission(user_id=limited.id, card_key='admin_updates'))
    db.session.commit()

    _login(client, limited)

    # Darf Updates-Seite sehen, aber ohne Updater-/Docker-Aktionen
    resp = client.get('/settings/admin/updates')
    assert resp.status_code == 200
    assert b'id="system-updater"' not in resp.data
    assert b'id="docker-containers"' not in resp.data

    # Updater- und Docker-Endpunkte sind strikt auf Voll-Admins beschränkt
    assert client.post('/settings/admin/system/update/check').status_code == 403
    assert client.post('/settings/admin/system/update/start').status_code == 403
    assert client.get('/settings/admin/system/update/status').status_code == 403
    assert client.post('/settings/admin/updates/portal/check').status_code == 403
    assert client.post('/settings/admin/updates/portal/start').status_code == 403
    assert client.get('/settings/admin/updates/portal/status').status_code == 403
    assert client.get('/settings/admin/updates/docker/containers').status_code == 403
    assert client.post('/settings/admin/updates/docker/batch').status_code == 403
    assert client.get('/settings/admin/updates/docker/status').status_code == 403


def test_admin_sees_updater_card_and_maintenance_screen_blocks_users(app, client):
    admin = _make_user('full_admin@example.com', is_admin=True)
    normal = _make_user('normal_user@example.com', is_admin=False)

    _login(client, admin)
    hub_resp = client.get('/settings/')
    assert hub_resp.status_code == 200
    assert b'/settings/admin/updates' in hub_resp.data

    resp = client.get('/settings/admin/updates')
    assert resp.status_code == 200
    assert b'id="system-updater"' in resp.data
    assert b'id="docker-containers"' in resp.data
    assert b'id="portalUpdateOverlay"' in resp.data

    lock_path = os.path.join(app.instance_path, MAINTENANCE_LOCK_FILE)
    try:
        with open(lock_path, 'w', encoding='utf-8') as fh:
            fh.write('{}')

        # Voll-Admin kommt während Update noch auf Updates-Seite & Status
        assert client.get('/settings/admin/updates').status_code == 200
        status_resp = client.get('/settings/admin/updates/portal/status')
        assert status_resp.status_code == 200
        assert status_resp.get_json()['maintenance'] is True

        # Anonymer Besucher auf /login sieht Wartungsbildschirm (503)
        client.post('/logout', follow_redirects=False)
        anon_resp = client.get('/login')
        assert anon_resp.status_code == 503
        assert 'Wartungsarbeiten' in anon_resp.get_data(as_text=True)

        # JSON/AJAX-Anfragen erhalten 503 JSON
        api_resp = client.get('/api/notifications', headers={'X-Requested-With': 'XMLHttpRequest'})
        assert api_resp.status_code == 503
        assert api_resp.get_json()['error'] == 'maintenance'
    finally:
        if os.path.exists(lock_path):
            os.remove(lock_path)

    # Nach Aufheben des Locks funktioniert Login & Startseite für normale Nutzer wieder
    _login(client, normal)
    assert client.get('/', follow_redirects=True).status_code == 200


def test_docker_manager_list_restart_and_update(monkeypatch):
    from app.utils import docker_manager

    calls = []

    def fake_request(method, path, *, body=None, timeout=30, stream_json_lines=False):
        calls.append((method, path, body))
        if method == 'GET' and path == '/containers/json?all=1':
            return 200, [
                {
                    'Id': 'abcdef1234567890',
                    'Names': ['/prismateams-redis-1'],
                    'Image': 'redis:7-alpine',
                    'ImageID': 'sha256:old',
                    'State': 'running',
                    'Status': 'Up 2 hours (healthy)',
                    'Labels': {'com.docker.compose.project': 'prismateams', 'com.docker.compose.service': 'redis'},
                    'Created': 1700000000,
                }
            ]
        if method == 'GET' and path == '/containers/abcdef1234567890/json':
            return 200, {
                'Id': 'abcdef1234567890',
                'Name': '/prismateams-redis-1',
                'Image': 'sha256:old',
                'State': {'Running': True},
                'Config': {'Image': 'redis:7-alpine', 'Env': []},
                'HostConfig': {'RestartPolicy': {'Name': 'unless-stopped'}},
                'NetworkSettings': {'Networks': {'portal': {'Aliases': ['redis']}}},
            }
        if method == 'POST' and path.startswith('/containers/abcdef1234567890/restart'):
            return 204, None
        if method == 'POST' and path.startswith('/images/create'):
            return 200, [{'status': 'Downloaded newer image'}]
        if method == 'GET' and path.startswith('/images/') and path.endswith('/json'):
            return 200, {'Id': 'sha256:new'}
        if method == 'POST' and path.startswith('/containers/abcdef1234567890/stop'):
            return 204, None
        if method == 'DELETE' and path == '/containers/abcdef1234567890':
            return 204, None
        if method == 'POST' and path.startswith('/containers/create'):
            return 201, {'Id': 'newid1234567890'}
        if method == 'POST' and path == '/containers/newid1234567890/start':
            return 204, None
        return 404, {'message': 'not found'}

    monkeypatch.setattr(docker_manager, '_docker_request', fake_request)
    monkeypatch.setattr(docker_manager, '_detect_self_container_id', lambda: None)
    monkeypatch.setattr(docker_manager, 'is_in_docker', lambda: True)

    ok, containers, err = docker_manager.list_containers()
    assert ok is True
    assert err is None
    assert len(containers) == 1
    assert containers[0]['name'] == 'prismateams-redis-1'
    assert containers[0]['health'] == 'healthy'

    res_r = docker_manager.restart_container('abcdef1234567890')
    assert res_r['ok'] is True
    assert res_r['self_restarting'] is False

    res_u = docker_manager.update_container('abcdef1234567890')
    assert res_u['ok'] is True
    assert res_u['updated'] is True
    assert res_u['new_id'] == 'newid1234567'


def test_docker_manager_filters_sidecars_and_checks_updates(monkeypatch):
    from app.utils import docker_manager

    sample_containers = [
        {'Id': '1', 'Names': ['/eurooffice-documentserver'], 'Image': 'ghcr.io/euro-office/documentserver:latest', 'State': 'running', 'Status': 'Up 4m', 'Labels': {}},
        {'Id': '2', 'Names': ['/excalidraw-room'], 'Image': 'excalidraw/excalidraw-room:latest', 'State': 'running', 'Status': 'Up 4m', 'Labels': {}},
        {'Id': '3', 'Names': ['/prismateams-hycanvas-1'], 'Image': 'hycanvas/hycanvas:latest', 'State': 'running', 'Status': 'Up 4m', 'Labels': {'com.docker.compose.service': 'hycanvas'}},
        {'Id': '4', 'Names': ['/prismateams-mirotalk-1'], 'Image': 'mirotalk/sfu:latest', 'State': 'running', 'Status': 'Up 4m', 'Labels': {'com.docker.compose.service': 'mirotalk'}},
        {'Id': '5', 'Names': ['/prismateams-app-1'], 'Image': 'iamcriptic/prismateams:latest', 'State': 'created', 'Status': 'Created', 'Labels': {'com.docker.compose.service': 'app'}},
        {'Id': '6', 'Names': ['/prismateams-db-1'], 'Image': 'mysql:8.0', 'State': 'running', 'Status': 'Up 4m', 'Labels': {'com.docker.compose.service': 'db'}},
        {'Id': '7', 'Names': ['/prismateams-hycanvas-db-1'], 'Image': 'postgres:16-alpine', 'State': 'running', 'Status': 'Up 4m', 'Labels': {'com.docker.compose.service': 'hycanvas-db'}},
        {'Id': '8', 'Names': ['/prismateams-redis-1'], 'Image': 'redis:7-alpine', 'State': 'running', 'Status': 'Up 4m', 'Labels': {'com.docker.compose.service': 'redis'}},
        {'Id': '9', 'Names': ['/prismateams-eurooffice-1'], 'Image': 'ghcr.io/euro-office/documentserver:latest', 'State': 'created', 'Status': 'Created', 'Labels': {'com.docker.compose.service': 'eurooffice'}},
    ]

    def fake_request(method, path, *, body=None, timeout=30, stream_json_lines=False):
        if method == 'GET' and path == '/containers/json?all=1':
            return 200, sample_containers
        if method == 'GET' and 'euro-office' in path and path.startswith('/images/'):
            return 200, {'RepoDigests': ['ghcr.io/euro-office/documentserver@sha256:same']}
        if method == 'GET' and 'euro-office' in path and path.startswith('/distribution/'):
            return 200, {'Descriptor': {'digest': 'sha256:same'}}
        if method == 'GET' and 'excalidraw' in path and path.startswith('/images/'):
            return 200, {'RepoDigests': ['excalidraw/excalidraw-room@sha256:old']}
        if method == 'GET' and 'excalidraw' in path and path.startswith('/distribution/'):
            return 200, {'Descriptor': {'digest': 'sha256:new'}}
        return 404, {}

    monkeypatch.setattr(docker_manager, '_docker_request', fake_request)
    monkeypatch.setattr(docker_manager, 'is_in_docker', lambda: False)
    monkeypatch.setattr(docker_manager, '_detect_self_container_id', lambda: None)

    ok, containers, err = docker_manager.list_containers()
    assert ok is True
    assert err is None
    assert [c['name'] for c in containers] == [
        'eurooffice-documentserver',
        'excalidraw-room',
        'prismateams-hycanvas-1',
        'prismateams-mirotalk-1',
    ]

    upd = docker_manager.check_container_updates(containers)
    assert upd['ok'] is True
    assert upd['updates']['1']['update_available'] is False
    assert upd['updates']['2']['update_available'] is True
    assert upd['updates']['3']['update_available'] is None


def test_docker_manager_async_single_container_update_reports_steps(monkeypatch, tmp_path):
    from app.utils import docker_manager

    recorded_steps = []

    def fake_update(cid, *, force=False, on_step=None):
        if callable(on_step):
            on_step('prepare', 'Prüfe Container...')
            on_step('pull', 'Lade Image...')
            on_step('recreate', 'Erstelle neu...')
            on_step('start', 'Starte Container...')
        recorded_steps.append((cid, force))
        return {'ok': True, 'updated': True, 'self_restarting': False, 'name': 'excalidraw-room', 'message': 'excalidraw-room erfolgreich aktualisiert.'}

    monkeypatch.setattr(docker_manager, 'get_docker_environment', lambda: {'available': True})
    monkeypatch.setattr(
        docker_manager,
        'list_containers',
        lambda: (True, [{'id': 'abcdef1234567890', 'short_id': 'abcdef123456', 'name': 'excalidraw-room', 'is_self': False}], None),
    )
    monkeypatch.setattr(docker_manager, 'update_container', fake_update)

    ok, msg = docker_manager.start_docker_batch_job(
        str(tmp_path),
        action='update_one',
        force=True,
        container_id='abcdef1234567890',
    )
    assert ok is True
    assert msg == 'started'

    if docker_manager._active_docker_thread is not None:
        docker_manager._active_docker_thread.join(timeout=5)

    status = docker_manager.get_docker_job_status(str(tmp_path))
    assert status['state'] == 'completed'
    assert status['action'] == 'update_one'
    assert status['target_name'] == 'excalidraw-room'
    assert status['step'] == 'done'
    assert status['progress'] == 100
    assert recorded_steps == [('abcdef1234567890', True)]


def test_extract_repo_slug_formats():
    from app.utils.portal_updater import _extract_repo_slug

    assert _extract_repo_slug('https://github.com/octocat/Prismateams_web.git') == 'octocat/Prismateams_web'
    assert _extract_repo_slug('https://user:token@github.com/octocat/Prismateams_web') == 'octocat/Prismateams_web'
    assert _extract_repo_slug('git@github.com:octocat/Prismateams_web.git') == 'octocat/Prismateams_web'
    assert _extract_repo_slug('ssh://git@github.com/octocat/Prismateams_web.git/') == 'octocat/Prismateams_web'
    assert _extract_repo_slug('') == ''


def test_updates_page_shows_repo_slug_and_backup_download(app, client, monkeypatch):
    from app.utils import portal_updater

    admin = _make_user('repo_admin@example.com', is_admin=True)
    normal = _make_user('repo_user@example.com', is_admin=False)

    monkeypatch.setattr(
        portal_updater,
        'get_updater_environment',
        lambda _root: {
            'available': True,
            'reason': None,
            'in_docker': False,
            'has_git_dir': True,
            'has_git_binary': True,
            'can_restart': False,
            'branch': 'main',
            'commit': 'abc1234',
            'commit_date': '2026-12-17',
            'dirty': False,
            'remote_url': 'https://github.com/acme/prismateams.git',
            'repo_slug': 'acme/prismateams',
        },
    )

    _login(client, admin)
    resp = client.get('/settings/admin/updates')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'acme/prismateams' in html
    assert '/settings/admin/updates/backup/download' in html
    assert 'id="updateConfirmAuthModal"' in html
    assert 'id="updateAuthSkipBackupBtn"' in html

    dl_resp = client.get('/settings/admin/updates/backup/download')
    assert dl_resp.status_code == 200
    assert 'attachment' in (dl_resp.headers.get('Content-Disposition') or '').lower()
    payload = json.loads(dl_resp.data.decode('utf-8'))
    assert isinstance(payload, dict)

    _login(client, normal)
    assert client.get('/settings/admin/updates/backup/download').status_code == 403


def test_update_endpoints_require_2fa_or_passkey(app, client, monkeypatch):
    import pyotp
    from app.utils import docker_manager, portal_updater
    from app.utils.totp import encrypt_secret

    admin = _make_user('sec_admin@example.com', is_admin=True)
    _login(client, admin)

    # Without TOTP or Passkey configured -> password fallback is rendered and required
    page_resp = client.get('/settings/admin/updates')
    assert page_resp.status_code == 200
    page_html = page_resp.get_data(as_text=True)
    assert 'id="updateAuthPasswordInput"' in page_html
    assert 'id="updateAuthConfirmBtn"' in page_html

    r_no_pwd = client.post('/settings/admin/updates/portal/start', json={})
    assert r_no_pwd.status_code == 401
    assert r_no_pwd.get_json()['error'] == 'password_required'

    r_wrong_pwd = client.post('/settings/admin/updates/portal/start', json={'password': 'wrong'})
    assert r_wrong_pwd.status_code == 401
    assert r_wrong_pwd.get_json()['error'] == 'invalid_password'

    r_docker_no_sec = client.post('/settings/admin/updates/docker/container/abc123/update', json={})
    assert r_docker_no_sec.status_code == 401
    assert r_docker_no_sec.get_json()['error'] == 'password_required'

    r_batch_no_sec = client.post('/settings/admin/updates/docker/batch', json={'action': 'update_all'})
    assert r_batch_no_sec.status_code == 401
    assert r_batch_no_sec.get_json()['error'] == 'password_required'

    monkeypatch.setattr(portal_updater, 'start_portal_update', lambda *a, **kw: (True, 'started'))
    r_pwd_ok = client.post('/settings/admin/updates/portal/start', json={'password': 'secret123'})
    assert r_pwd_ok.status_code == 200
    assert r_pwd_ok.get_json()['ok'] is True

    # Enable TOTP for admin -> password alone is no longer accepted
    secret = pyotp.random_base32()
    admin.totp_secret = encrypt_secret(secret)
    admin.totp_enabled = True
    db.session.commit()

    r_pwd_blocked = client.post('/settings/admin/updates/portal/start', json={'password': 'secret123'})
    assert r_pwd_blocked.status_code == 401
    assert r_pwd_blocked.get_json()['error'] == 'auth_required'

    # Missing code -> 401
    r_missing = client.post('/settings/admin/updates/portal/start', json={})
    assert r_missing.status_code == 401
    assert r_missing.get_json()['error'] == 'auth_required'

    # Wrong code -> 401
    r_wrong = client.post('/settings/admin/updates/portal/start', json={'totp_code': '000000'})
    assert r_wrong.status_code == 401
    assert r_wrong.get_json()['error'] == 'invalid_totp'

    # Valid code passes auth and triggers portal update
    valid_code = pyotp.TOTP(secret).now()
    r_ok = client.post('/settings/admin/updates/portal/start', json={'totp_code': valid_code})
    assert r_ok.status_code == 200
    assert r_ok.get_json()['ok'] is True

    # Docker update also accepts valid Passkey verification
    from app.models.passkey import UserPasskey
    from app.utils import webauthn_helper

    db.create_all()
    pk = UserPasskey(
        user_id=admin.id,
        credential_id='cred-1',
        public_key='cHVibGlj',
        sign_count=0,
        device_label='Test Key',
    )
    db.session.add(pk)
    db.session.commit()

    class _FakeVerif:
        new_sign_count = 1

    monkeypatch.setattr(webauthn_helper, 'verify_2fa', lambda passkeys, cred: (passkeys[0], _FakeVerif()))
    monkeypatch.setattr(docker_manager, 'start_docker_batch_job', lambda *a, **kw: (True, 'started'))

    r_pk_opts = client.post('/settings/admin/updates/auth/passkey/options')
    assert r_pk_opts.status_code == 200
    assert r_pk_opts.get_json()['ok'] is True

    r_docker_pk = client.post(
        '/settings/admin/updates/docker/container/abc123/update',
        json={'passkey_credential': {'id': 'cred-1'}},
    )
    assert r_docker_pk.status_code == 200
    assert r_docker_pk.get_json()['ok'] is True

    # Docker restart_all does not require 2FA
    r_restart_all = client.post('/settings/admin/updates/docker/batch', json={'action': 'restart_all'})
    assert r_restart_all.status_code == 200
    assert r_restart_all.get_json()['ok'] is True


def test_cleanup_pip_leftovers_removes_tilde_entries(tmp_path):
    from app.utils.portal_updater import _cleanup_pip_leftovers

    venv_dir = tmp_path / 'venv'
    py_bin = venv_dir / 'bin' / 'python3'
    py_bin.parent.mkdir(parents=True)
    py_bin.write_text('', encoding='utf-8')

    sp = venv_dir / 'lib' / 'python3.12' / 'site-packages'
    sp.mkdir(parents=True)
    (sp / '~ngineio').mkdir()
    (sp / '~ngineio' / 'stale.py').write_text('x = 1', encoding='utf-8')
    (sp / '~g8000-1.31.2.dist-info').mkdir()
    (sp / '~leftover_file').write_text('tmp', encoding='utf-8')
    (sp / 'flask').mkdir()
    (sp / 'flask' / '__init__.py').write_text('', encoding='utf-8')

    removed = _cleanup_pip_leftovers(str(py_bin))
    assert removed == 3
    assert not (sp / '~ngineio').exists()
    assert not (sp / '~g8000-1.31.2.dist-info').exists()
    assert not (sp / '~leftover_file').exists()
    assert (sp / 'flask' / '__init__.py').exists()


def test_summarize_pip_error_prioritizes_error_lines_and_bounds_length():
    from app.utils.portal_updater import _summarize_pip_error

    warnings = '\n'.join(
        f'WARNING: Ignoring incompletely removed distribution ~pkg{i} (/venv/site-packages)'
        for i in range(50)
    )
    stderr = f'{warnings}\nERROR: Could not find a version that satisfies the requirement foo==9.9.9'
    summary = _summarize_pip_error(stderr, '')
    assert 'WARNING:' not in summary
    assert 'ERROR: Could not find a version that satisfies the requirement foo==9.9.9' in summary

    long_err = 'ERROR: ' + ('x' * 1500)
    bounded = _summarize_pip_error(long_err, '', max_len=200)
    assert len(bounded) <= 200
    assert bounded.startswith('…')


def test_admin_update_start_forwards_rspamd_migration_flag(app, client, monkeypatch):
    from app.utils import portal_updater

    admin = _make_user('rspamd_upd_admin@example.com', is_admin=True)
    _login(client, admin)

    monkeypatch.setattr(
        portal_updater,
        'get_updater_environment',
        lambda root: {
            'available': True,
            'reason': None,
            'in_docker': False,
            'has_git_dir': True,
            'has_git_binary': True,
            'can_restart': False,
            'branch': 'main',
            'commit': 'abc1234',
            'commit_date': '2026-01-01',
            'dirty': False,
            'remote_url': 'https://github.com/acme/prismateams.git',
            'repo_slug': 'acme/prismateams',
        },
    )
    page = client.get('/settings/admin/updates')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'id="optional-migrations"' in html
    assert 'id="optMig_hycanvas"' in html
    assert 'id="optMig_rspamd"' in html
    assert 'id="optionalMigrationsRunBtn"' in html

    captured = {}

    def _fake_start(project_root, instance_path, **kwargs):
        captured['kwargs'] = kwargs
        return True, 'started'

    monkeypatch.setattr(portal_updater, 'start_portal_update', _fake_start)

    res = client.post(
        '/settings/admin/updates/portal/start',
        json={
            'password': 'secret123',
            'optional_migrations': ['hycanvas', 'rspamd'],
            'migrations_only': True,
        },
    )
    assert res.status_code == 200
    assert res.get_json()['ok'] is True
    assert captured['kwargs']['optional_migrations'] == ['hycanvas', 'rspamd']
    assert captured['kwargs']['migrations_only'] is True


def test_update_worker_runs_rspamd_migration_script(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from app.utils import portal_updater

    project_root = tmp_path / 'repo'
    (project_root / 'migrations').mkdir(parents=True)
    (project_root / 'migrations' / 'migrate_rspamd.sh').write_text('#!/usr/bin/env bash\necho ok\n', encoding='utf-8')
    (project_root / 'migrations' / 'migrate_hycanvas.sh').write_text('#!/usr/bin/env bash\necho ok\n', encoding='utf-8')
    instance_path = tmp_path / 'instance'
    instance_path.mkdir()

    calls = []
    git_calls = []

    monkeypatch.setattr(
        portal_updater,
        '_run_git',
        lambda root, args, timeout=30: (git_calls.append(args) or SimpleNamespace(returncode=0, stdout='abc1234\n', stderr='')),
    )
    monkeypatch.setattr(portal_updater.shutil, 'which', lambda name: '/bin/bash' if name == 'bash' else None)

    def _fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout='Migration abgeschlossen.\n', stderr='')

    monkeypatch.setattr(subprocess, 'run', _fake_run)

    portal_updater._run_update_worker(
        str(project_root),
        str(instance_path),
        'main',
        '/usr/bin/python3',
        False,
        False,
        ['hycanvas', 'rspamd'],
        True,
    )

    assert git_calls == []
    assert any('migrate_hycanvas.sh' in str(part) for cmd in calls for part in cmd)
    assert any('migrate_rspamd.sh' in str(part) for cmd in calls for part in cmd)
    status = portal_updater.get_update_status(str(instance_path))
    assert status['state'] == 'completed_restart_required'
    assert any('Migration abgeschlossen.' in line for line in status.get('log', []))
    assert portal_updater.get_optional_migrations(str(project_root), str(instance_path)) == []


def test_get_optional_migrations_filters_already_executed(tmp_path):
    from app.utils import portal_updater

    project_root = tmp_path / 'repo'
    (project_root / 'migrations').mkdir(parents=True)
    (project_root / 'migrations' / 'migrate_hycanvas.sh').write_text('#!/usr/bin/env bash\n', encoding='utf-8')
    (project_root / 'migrations' / 'migrate_rspamd.sh').write_text('#!/usr/bin/env bash\n', encoding='utf-8')
    instance_path = tmp_path / 'instance'
    instance_path.mkdir()

    # Initially both are pending
    pending = portal_updater.get_optional_migrations(str(project_root), str(instance_path))
    assert [m['id'] for m in pending] == ['hycanvas', 'rspamd']

    # .env marks hycanvas as already migrated -> only rspamd remains
    (project_root / '.env').write_text(
        'COMPOSE_PROFILES=proxy,hycanvas,rspamd\nHYCANVAS_ENABLED=True\nRSPAMD_ENABLED=True\n',
        encoding='utf-8',
    )
    # If Docker containers are known and rspamd container is missing (e.g. aborted run),
    # rspamd must still be shown as pending while hycanvas (running) is hidden.
    pending_with_docker = portal_updater.get_optional_migrations(
        str(project_root),
        str(instance_path),
        docker_containers=[{'name': 'prismateams-hycanvas-1', 'compose_service': 'hycanvas'}],
    )
    assert [m['id'] for m in pending_with_docker] == ['rspamd']

    # Even if recorded in instance/, missing container in docker_containers keeps rspamd visible
    portal_updater._mark_optional_migration_done(str(instance_path), 'rspamd')
    pending_missing_container = portal_updater.get_optional_migrations(
        str(project_root),
        str(instance_path),
        docker_containers=[{'name': 'prismateams-hycanvas-1', 'compose_service': 'hycanvas'}],
    )
    assert [m['id'] for m in pending_missing_container] == ['rspamd']

    # When both containers exist (or without docker check when recorded), both are hidden
    assert portal_updater.get_optional_migrations(str(project_root), str(instance_path)) == []

    from app.utils.docker_manager import _is_relevant_sidecar_container
    assert _is_relevant_sidecar_container({
        'name': 'prismateams-rspamd-1',
        'compose_service': 'rspamd',
        'image': 'rspamd/rspamd:latest',
        'state': 'running',
    }) is True


def test_update_worker_runs_optional_migration_with_sudo_password(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from app.utils import portal_updater

    project_root = tmp_path / 'repo'
    (project_root / 'migrations').mkdir(parents=True)
    (project_root / 'migrations' / 'migrate_rspamd.sh').write_text('#!/usr/bin/env bash\necho ok\n', encoding='utf-8')
    instance_path = tmp_path / 'instance'
    instance_path.mkdir()

    monkeypatch.setattr(portal_updater, '_find_bash_binary', lambda: '/bin/bash')
    monkeypatch.setattr(portal_updater, '_find_sudo_binary', lambda: '/usr/bin/sudo')
    monkeypatch.setattr(portal_updater.os, 'geteuid', lambda: 1000, raising=False)

    recorded_calls = []

    def _fake_run(cmd, **kwargs):
        recorded_calls.append((cmd, kwargs.get('input')))
        return SimpleNamespace(returncode=0, stdout='ok super_sudo_secret done\n', stderr='')

    monkeypatch.setattr(subprocess, 'run', _fake_run)

    portal_updater._run_update_worker(
        str(project_root),
        str(instance_path),
        'main',
        '/usr/bin/python3',
        False,
        False,
        ['rspamd'],
        True,
        'super_sudo_secret',
    )

    assert len(recorded_calls) == 1
    cmd, stdin_val = recorded_calls[0]
    assert cmd[:4] == ['/usr/bin/sudo', '-S', '-p', '']
    assert stdin_val == 'super_sudo_secret\n'
    status = portal_updater.get_update_status(str(instance_path))
    assert status['state'] == 'completed_restart_required'
    assert all('super_sudo_secret' not in line for line in status.get('log', []))
