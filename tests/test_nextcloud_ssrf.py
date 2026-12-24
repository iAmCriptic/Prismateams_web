from app.models.user import User
from app.models.settings import SystemSettings
from app import db


def _login_files_user(client):
    user = User.query.filter_by(email='ssrf_test@example.com').first()
    if not user:
        user = User(
            email='ssrf_test@example.com',
            first_name='SSRF',
            last_name='Tester',
            is_active=True,
            is_admin=True,
            has_full_access=True,
            is_email_confirmed=True,
        )
        user.set_password('SecurePassword123!')
        db.session.add(user)

    s = SystemSettings.query.filter_by(key='module_files').first()
    if not s:
        db.session.add(SystemSettings(key='module_files', value='True'))
    else:
        s.value = 'True'
    db.session.commit()

    resp = client.post(
        '/login',
        data={'email': 'ssrf_test@example.com', 'password': 'SecurePassword123!'},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    return user


def test_cloud_import_nextcloud_blocks_private_and_loopback_urls(client, app):
    with app.app_context():
        _login_files_user(client)

        for target_url in (
            'http://127.0.0.1:8080',
            'http://localhost:5000',
            'http://169.254.169.254',
            'http://10.0.0.5',
            'file:///etc/passwd',
        ):
            resp = client.post(
                '/settings/cloud-import/connect/nextcloud',
                json={
                    'server_url': target_url,
                    'username': 'admin',
                    'app_password': 'secret',
                },
            )
            assert resp.status_code == 400
            data = resp.get_json()
            assert data['ok'] is False
