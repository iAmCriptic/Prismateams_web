from __future__ import annotations

from app import db
from app.models.user import User
from app.utils import canvas as canvas_mod
from app.utils import env_file as env_file_mod
from app.utils import main_mail_config as mail_cfg_mod
from app.utils import system_settings_cache as cache_mod


def _create_admin() -> User:
    admin = User(
        email='admin_hycanvas@example.com',
        first_name='Admin',
        last_name='Canvas',
        is_active=True,
        is_email_confirmed=True,
        has_full_access=True,
        is_admin=True,
    )
    admin.set_password('SecretPass123!')
    db.session.add(admin)
    db.session.commit()
    return admin


def test_update_and_read_env_vars_preserves_comments(tmp_path, monkeypatch):
    env_path = tmp_path / '.env'
    env_path.write_text('# Portal config\nSECRET_KEY=abc\nHYCANVAS_SMTP_HOST=old.host\n', encoding='utf-8')
    monkeypatch.delenv('HYCANVAS_SMTP_HOST', raising=False)
    monkeypatch.delenv('HYCANVAS_SMTP_PASS', raising=False)

    ok = env_file_mod.update_env_vars(
        {'HYCANVAS_SMTP_HOST': 'smtp.example.org', 'HYCANVAS_SMTP_PASS': 'p@ss word#1'},
        env_path=env_path,
    )
    assert ok is True
    content = env_path.read_text(encoding='utf-8')
    assert '# Portal config' in content
    assert 'SECRET_KEY=abc' in content
    assert 'HYCANVAS_SMTP_HOST=smtp.example.org' in content
    assert env_file_mod.read_env_var('HYCANVAS_SMTP_PASS', env_path=env_path) == 'p@ss word#1'


def test_save_main_mail_config_syncs_hycanvas_smtp_to_env(app, tmp_path, monkeypatch):
    env_path = tmp_path / '.env'
    env_path.write_text('FLASK_ENV=production\n', encoding='utf-8')
    monkeypatch.setattr(env_file_mod, 'get_project_env_path', lambda: env_path)
    monkeypatch.delenv('HYCANVAS_SMTP_HOST', raising=False)
    monkeypatch.delenv('HYCANVAS_SMTP_PORT', raising=False)
    monkeypatch.delenv('HYCANVAS_SMTP_USER', raising=False)
    monkeypatch.delenv('HYCANVAS_SMTP_PASS', raising=False)
    monkeypatch.delenv('HYCANVAS_SMTP_FROM', raising=False)
    monkeypatch.delenv('HYCANVAS_SMTP_SECURE', raising=False)

    with app.app_context():
        mail_cfg_mod.save_main_mail_config({
            'smtp_server': 'mail.portal.test',
            'smtp_port': 465,
            'smtp_use_ssl': True,
            'smtp_use_tls': False,
            'smtp_username': 'noreply@portal.test',
            'smtp_password': 'MailSecret!123',
            'default_sender': 'noreply@portal.test',
        })

    assert env_file_mod.read_env_var('HYCANVAS_SMTP_HOST', env_path=env_path) == 'mail.portal.test'
    assert env_file_mod.read_env_var('HYCANVAS_SMTP_PORT', env_path=env_path) == '465'
    assert env_file_mod.read_env_var('HYCANVAS_SMTP_USER', env_path=env_path) == 'noreply@portal.test'
    assert env_file_mod.read_env_var('HYCANVAS_SMTP_PASS', env_path=env_path) == 'MailSecret!123'
    assert env_file_mod.read_env_var('HYCANVAS_SMTP_FROM', env_path=env_path) == 'noreply@portal.test'
    assert env_file_mod.read_env_var('HYCANVAS_SMTP_SECURE', env_path=env_path) == 'true'


def test_hycanvas_register_guard_reflects_setting(app, client):
    with app.app_context():
        cache_mod.invalidate_system_settings_cache(bump_remote=False)
        resp_blocked = client.get('/canvas/hycanvas-register-guard')
        assert resp_blocked.status_code == 403
        assert 'no-store' in (resp_blocked.headers.get('Cache-Control') or '')

        canvas_mod.set_hycanvas_registration_enabled(True)
        resp_open = client.get('/canvas/hycanvas-register-guard')
        assert resp_open.status_code == 200
        assert 'no-store' in (resp_open.headers.get('Cache-Control') or '')

        canvas_mod.set_hycanvas_registration_enabled(False)
        assert client.get('/canvas/hycanvas-register-guard').status_code == 403


def test_admin_hycanvas_settings_updates_registration_and_quota(app, client, tmp_path, monkeypatch):
    env_path = tmp_path / '.env'
    env_path.write_text('HYCANVAS_ASSET_QUOTA_BYTES=1024\n', encoding='utf-8')
    monkeypatch.setattr(env_file_mod, 'get_project_env_path', lambda: env_path)
    monkeypatch.delenv('HYCANVAS_ASSET_QUOTA_BYTES', raising=False)

    with app.app_context():
        admin = _create_admin()
        login_resp = client.post(
            '/login',
            data={'email': admin.email, 'password': 'SecretPass123!'},
            follow_redirects=True,
        )
        assert login_resp.status_code == 200

        resp = client.post(
            '/settings/admin/modules/hycanvas/settings',
            data={
                'hycanvas_registration_enabled': 'on',
                'hycanvas_asset_quota_value': '2',
                'hycanvas_asset_quota_unit': 'GB',
            },
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert canvas_mod.is_hycanvas_registration_enabled() is True
        assert canvas_mod.get_hycanvas_asset_quota_mb() == 2048
        assert canvas_mod.get_hycanvas_asset_quota_display() == (2, 'GB')
        assert env_file_mod.read_env_var('HYCANVAS_ASSET_QUOTA_BYTES', env_path=env_path) == str(2 * 1024 * 1024 * 1024)

        monkeypatch.setattr(canvas_mod, 'restart_hycanvas_container', lambda: (True, ''))
        restart_resp = client.post('/settings/admin/modules/hycanvas/restart', follow_redirects=False)
        assert restart_resp.status_code == 302


def test_settings_hub_and_canvas_page_visible_when_module_enabled(app, client):
    from app.models.settings import SystemSettings

    with app.app_context():
        admin = _create_admin()
        db.session.add(SystemSettings(key='module_canvas', value='True', description='test'))
        db.session.commit()
        cache_mod.invalidate_system_settings_cache(bump_remote=False)

        login_resp = client.post(
            '/login',
            data={'email': admin.email, 'password': 'SecretPass123!'},
            follow_redirects=True,
        )
        assert login_resp.status_code == 200

        hub_resp = client.get('/settings/')
        assert hub_resp.status_code == 200
        assert b'/settings/admin/canvas' in hub_resp.data

        canvas_page = client.get('/settings/admin/canvas')
        assert canvas_page.status_code == 200
        assert b'hycanvas_registration_enabled' in canvas_page.data
        assert b'hycanvas_asset_quota_value' in canvas_page.data
        assert b'hycanvas_asset_quota_unit' in canvas_page.data


def test_get_hycanvas_db_url_strips_schema_and_maps_docker_host(app, monkeypatch):
    monkeypatch.setenv('HYCANVAS_DATABASE_URL', 'postgresql://hycanvas:secret@hycanvas-db:5432/hycanvas?schema=public')
    with app.app_context():
        app.config['HYCANVAS_DATABASE_URL'] = ''
        url = canvas_mod.get_hycanvas_db_url()
        assert url == 'postgresql+pg8000://hycanvas:secret@127.0.0.1:5433/hycanvas'

    monkeypatch.delenv('HYCANVAS_DATABASE_URL', raising=False)
    with app.app_context():
        url = canvas_mod.get_hycanvas_db_url()
        assert url == 'postgresql+pg8000://hycanvas:changeme-hycanvas-db@127.0.0.1:5433/hycanvas'


def test_list_hycanvas_accounts_handles_portal_user_without_username_attr(app, monkeypatch):
    from datetime import datetime

    class _FakeRow:
        def __init__(self, data: dict):
            self._mapping = data
            for k, v in data.items():
                setattr(self, k, v)

    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params=None):
            sql = str(stmt)
            if 'FROM users ORDER BY' in sql:
                return _FakeResult([
                    _FakeRow({
                        'id': '11111111-1111-1111-1111-111111111111',
                        'email': 'admin_hycanvas@example.com',
                        'name': 'Admin Canvas',
                        'email_verified': True,
                        'created_at': datetime(2026, 4, 1, 12, 0),
                    }),
                    _FakeRow({
                        'id': '22222222-2222-2222-2222-222222222222',
                        'email': 'external@example.com',
                        'name': 'External User',
                        'email_verified': True,
                        'created_at': datetime(2026, 4, 2, 12, 0),
                    }),
                ])
            if 'FROM designs' in sql:
                return _FakeResult([
                    _FakeRow({'uid': '11111111-1111-1111-1111-111111111111', 'cnt': 3}),
                ])
            if 'FROM assets' in sql:
                return _FakeResult([
                    _FakeRow({'uid': '11111111-1111-1111-1111-111111111111', 'total': 2 * 1024 * 1024}),
                ])
            return _FakeResult([])

    class _FakeEngine:
        def connect(self):
            return _FakeConn()

    with app.app_context():
        _create_admin()
        monkeypatch.setattr(canvas_mod, '_get_hycanvas_db_engine', lambda: _FakeEngine())
        monkeypatch.setattr(canvas_mod, '_hycanvas_tables', lambda conn: {'users', 'designs', 'assets'})
        monkeypatch.setattr(
            canvas_mod,
            '_hycanvas_table_columns',
            lambda conn, table: {
                'users': {'id', 'email', 'name', 'email_verified', 'created_at'},
                'designs': {'user_id'},
                'assets': {'user_id', 'size_bytes'},
            }[table],
        )

        accounts, err = canvas_mod.list_hycanvas_accounts()
        assert err is None
        assert len(accounts) == 2

        portal_acc = accounts[0]
        assert portal_acc['email'] == 'admin_hycanvas@example.com'
        assert portal_acc['is_portal_user'] is True
        assert portal_acc['portal_username'] == 'Admin Canvas'
        assert portal_acc['portal_is_admin'] is True
        assert portal_acc['design_count'] == 3
        assert portal_acc['used_mb'] == 2.0

        ext_acc = accounts[1]
        assert ext_acc['email'] == 'external@example.com'
        assert ext_acc['is_portal_user'] is False
        assert ext_acc['portal_username'] == ''


def test_nginx_configs_guard_hycanvas_registration_without_hijacking_portal_register():
    import pathlib
    import re

    project_root = pathlib.Path(__file__).resolve().parent.parent
    docker_nginx = (project_root / 'docker' / 'nginx' / 'default.conf').read_text(encoding='utf-8')
    migrate_script = (project_root / 'migrations' / 'migrate_hycanvas.sh').read_text(encoding='utf-8')

    expected_pattern = r'^/(?:hycanvas/(?:register|signup|auth/register|auth/signup|api/(?:v1/)?auth/(?:register|signup))|signup|auth/register|auth/signup|api/(?:v1/)?auth/(?:register|signup))(/|$)'

    for content in (docker_nginx, migrate_script):
        assert 'location = /_hycanvas_register_guard' in content
        assert 'proxy_method GET;' in content
        assert 'auth_request /_hycanvas_register_guard;' in content
        assert expected_pattern in content
        assert 'location ~ ^/(verify-email|magic-link|invitations)(/|$)' in content

    assert 'location ~ ^/(signup|verify-email' not in docker_nginx
    assert 'location ~ ^/(verify-email|magic-link|forgot-password|invitations)(/|$)' not in docker_nginx

    hycanvas_aux_rx = re.compile(r'^/(verify-email|magic-link|invitations)(/|$)')
    for portal_auth_path in ('/forgot-password', '/forgot-password/', '/reset-password', '/reset-password/'):
        assert not hycanvas_aux_rx.search(portal_auth_path), (
            f'HyCanvas proxy regex must not hijack portal route {portal_auth_path}'
        )

    rx = re.compile(expected_pattern)
    for blocked_path in (
        '/hycanvas/register',
        '/hycanvas/register/',
        '/hycanvas/signup',
        '/signup',
        '/hycanvas/auth/register',
        '/hycanvas/auth/signup',
        '/auth/register',
        '/auth/signup',
        '/api/v1/auth/signup',
        '/api/v1/auth/register',
        '/api/auth/signup',
        '/api/auth/register',
        '/hycanvas/api/v1/auth/signup',
        '/hycanvas/api/v1/auth/register',
        '/hycanvas/api/auth/signup',
    ):
        assert rx.search(blocked_path), f'Expected guard regex to match {blocked_path}'

    for portal_path in ('/register', '/register/confirm', '/login', '/hycanvas/login', '/forgot-password', '/reset-password'):
        assert not rx.search(portal_path), f'Guard regex must not match {portal_path}'


def test_set_hycanvas_account_blocked_updates_portal_role_and_external_user(app, monkeypatch):
    from app.models.role import UserModuleRole

    executed_sql: list[str] = []

    class _FakeRow:
        def __init__(self, data: dict):
            for k, v in data.items():
                setattr(self, k, v)

    class _FakeResult:
        def __init__(self, row=None):
            self._row = row

        def fetchone(self):
            return self._row

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params=None):
            sql = str(stmt)
            executed_sql.append(sql)
            if 'SELECT id::text AS id, email FROM users' in sql:
                uid = (params or {}).get('uid')
                if uid == 'portal-uid':
                    return _FakeResult(_FakeRow({'id': uid, 'email': 'admin_hycanvas@example.com'}))
                return _FakeResult(_FakeRow({'id': uid, 'email': 'external@example.com'}))
            return _FakeResult()

    class _FakeEngine:
        def begin(self):
            return _FakeConn()

    with app.app_context():
        admin = _create_admin()
        monkeypatch.setattr(canvas_mod, '_get_hycanvas_db_engine', lambda: _FakeEngine())
        monkeypatch.setattr(canvas_mod, '_hycanvas_tables', lambda conn: {'users', 'sessions', 'refresh_tokens'})
        monkeypatch.setattr(
            canvas_mod,
            '_hycanvas_table_columns',
            lambda conn, table: {
                'users': {'id', 'email', 'email_verified', 'updated_at'},
                'sessions': {'user_id'},
                'refresh_tokens': {'user_id'},
            }[table],
        )

        # External user block & unblock must succeed
        ok, err = canvas_mod.set_hycanvas_account_blocked('ext-uid', True)
        assert (ok, err) == (True, 'ok')
        assert canvas_mod.is_email_hycanvas_blocked('external@example.com') is True

        ok, err = canvas_mod.set_hycanvas_account_blocked('ext-uid', False)
        assert (ok, err) == (True, 'ok')
        assert canvas_mod.is_email_hycanvas_blocked('external@example.com') is False

        # Portal user block & unblock must update UserModuleRole without ImportError
        ok, err = canvas_mod.set_hycanvas_account_blocked('portal-uid', True)
        assert (ok, err) == (True, 'ok')
        role = UserModuleRole.query.filter_by(user_id=admin.id, module_key='module_canvas').first()
        assert role is not None and role.has_access is False

        ok, err = canvas_mod.set_hycanvas_account_blocked('portal-uid', False)
        assert (ok, err) == (True, 'ok')
        role = UserModuleRole.query.filter_by(user_id=admin.id, module_key='module_canvas').first()
        assert role is not None and role.has_access is True


def test_delete_hycanvas_account_cleans_owned_workspaces_and_fk_refs(app, monkeypatch):
    executed_sql: list[str] = []

    class _FakeRow:
        def __init__(self, data: dict):
            for k, v in data.items():
                setattr(self, k, v)

    class _FakeResult:
        def __init__(self, rows=None):
            self._rows = rows or []

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return self._rows

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params=None):
            sql = str(stmt)
            executed_sql.append(sql)
            if 'SELECT id::text AS id, email FROM users' in sql:
                return _FakeResult([_FakeRow({'id': 'del-uid', 'email': 'delete-me@example.com'})])
            if 'FROM workspaces WHERE owner_id::text' in sql:
                return _FakeResult([
                    _FakeRow({'id': 'ws-personal', 'kind': 'PERSONAL'}),
                    _FakeRow({'id': 'ws-team', 'kind': 'TEAM'}),
                ])
            if 'FROM workspace_members WHERE workspace_id::text' in sql:
                return _FakeResult([_FakeRow({'uid': 'other-uid'})])
            return _FakeResult([])

    class _FakeEngine:
        def begin(self):
            return _FakeConn()

    with app.app_context():
        monkeypatch.setattr(canvas_mod, '_get_hycanvas_db_engine', lambda: _FakeEngine())
        monkeypatch.setattr(
            canvas_mod,
            '_hycanvas_tables',
            lambda conn: {'users', 'workspaces', 'workspace_members', 'designs', 'sessions'},
        )
        monkeypatch.setattr(
            canvas_mod,
            '_hycanvas_table_columns',
            lambda conn, table: {
                'workspaces': {'id', 'owner_id', 'kind'},
                'sessions': {'user_id'},
                'workspace_members': {'user_id', 'workspace_id'},
            }.get(table, set()),
        )
        monkeypatch.setattr(
            canvas_mod,
            '_hycanvas_fk_references',
            lambda conn, target: {
                'workspaces': [('designs', 'workspace_id', False), ('invitations', 'workspace_id', False)],
                'users': [('invitations', 'invited_by_id', True), ('designs', 'created_by_id', True)],
            }[target],
        )

        ok, err = canvas_mod.delete_hycanvas_account('del-uid')
        assert (ok, err) == (True, 'ok')
        assert any('UPDATE workspaces SET owner_id' in s for s in executed_sql)
        assert any('DELETE FROM "designs" WHERE "workspace_id"::text = :ws_id' in s for s in executed_sql)
        assert any('DELETE FROM workspaces WHERE id::text = :ws_id' in s for s in executed_sql)
        assert any('UPDATE "invitations" SET "invited_by_id" = NULL' in s for s in executed_sql)
        assert any('DELETE FROM users WHERE id::text = :uid' in s for s in executed_sql)


def test_set_hycanvas_account_blocked_locks_and_restores_password_hash(app, monkeypatch):
    executed: list[tuple[str, dict | None]] = []
    stored_pw = {'ext-pw-uid': '$2b$12$originalbcryptpasswordhash'}

    class _FakeRow:
        def __init__(self, data: dict):
            for k, v in data.items():
                setattr(self, k, v)

    class _FakeResult:
        def __init__(self, row=None):
            self._row = row

        def fetchone(self):
            return self._row

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params=None):
            sql = str(stmt)
            executed.append((sql, dict(params) if isinstance(params, dict) else None))
            if 'SELECT id::text AS id, email' in sql:
                uid = (params or {}).get('uid')
                return _FakeResult(_FakeRow({
                    'id': uid,
                    'email': 'locked@example.com',
                    'pw_hash': stored_pw[uid],
                }))
            if sql.startswith('UPDATE users SET') and params and 'pw_hash' in params:
                stored_pw[params['uid']] = params['pw_hash']
            return _FakeResult()

    class _FakeEngine:
        def begin(self):
            return _FakeConn()

    with app.app_context():
        monkeypatch.setattr(canvas_mod, '_get_hycanvas_db_engine', lambda: _FakeEngine())
        monkeypatch.setattr(canvas_mod, '_hycanvas_tables', lambda conn: {'users', 'sessions', 'refresh_tokens'})
        monkeypatch.setattr(
            canvas_mod,
            '_hycanvas_table_columns',
            lambda conn, table: {
                'users': {'id', 'email', 'password_hash', 'email_verified', 'updated_at'},
                'sessions': {'user_id'},
                'refresh_tokens': {'user_id'},
            }[table],
        )

        ok, err = canvas_mod.set_hycanvas_account_blocked('ext-pw-uid', True)
        assert (ok, err) == (True, 'ok')
        assert stored_pw['ext-pw-uid'] == canvas_mod._HYCANVAS_LOCKED_PW_SENTINEL
        assert any('INSERT INTO _prismateams_blocked_emails' in s for s, _ in executed)
        assert any('trg_prismateams_block_locked_user' in s for s, _ in executed)

        ok, err = canvas_mod.set_hycanvas_account_blocked('ext-pw-uid', False)
        assert (ok, err) == (True, 'ok')
        assert stored_pw['ext-pw-uid'] == '$2b$12$originalbcryptpasswordhash'
        assert any('DELETE FROM _prismateams_blocked_emails' in s for s, _ in executed)


def test_sync_hycanvas_registration_db_guard_creates_and_drops_trigger(app, monkeypatch):
    executed_sql: list[str] = []

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params=None):
            executed_sql.append(str(stmt))
            return None

    class _FakeEngine:
        def begin(self):
            return _FakeConn()

    with app.app_context():
        monkeypatch.setattr(canvas_mod, '_get_hycanvas_db_engine', lambda: _FakeEngine())
        monkeypatch.setattr(canvas_mod, '_hycanvas_tables', lambda conn: {'users'})

        assert canvas_mod.sync_hycanvas_registration_db_guard(False) is True
        assert any('CREATE TRIGGER trg_prismateams_block_public_signup' in s for s in executed_sql)

        executed_sql.clear()
        assert canvas_mod.sync_hycanvas_registration_db_guard(True) is True
        assert any('DROP TRIGGER IF EXISTS trg_prismateams_block_public_signup' in s for s in executed_sql)
        assert not any('CREATE TRIGGER trg_prismateams_block_public_signup' in s for s in executed_sql)


def test_blocked_portal_user_cannot_access_canvas_or_get_sso_cookie(app, client):
    with app.app_context():
        admin = _create_admin()
        canvas_mod._save_hycanvas_blocked_emails({admin.email})

        login_resp = client.post(
            '/login',
            data={'email': admin.email, 'password': 'SecretPass123!'},
            follow_redirects=True,
        )
        assert login_resp.status_code == 200

        resp = client.get('/canvas/', follow_redirects=False)
        assert resp.status_code == 302
        set_cookies = '\n'.join(resp.headers.getlist('Set-Cookie'))
        assert 'hycanvas_token=eyJ' not in set_cookies
