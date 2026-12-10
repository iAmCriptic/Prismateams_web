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
        assert client.get('/canvas/hycanvas-register-guard').status_code == 403

        canvas_mod.set_hycanvas_registration_enabled(True)
        assert client.get('/canvas/hycanvas-register-guard').status_code == 200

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
