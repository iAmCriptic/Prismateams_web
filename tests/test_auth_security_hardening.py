"""Focused tests for auth/account security hardening."""

import os
os.environ['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
os.environ['PRISMATEAMS_SKIP_SCHEMA_INIT'] = '1'
os.environ['PRISMATEAMS_RUNNING_MIGRATIONS'] = '1'
os.environ['FLASK_ENV'] = 'testing'

import time
from datetime import datetime, timedelta

import pyotp

from app import db
from app.models.api_token import ApiToken
from app.models.user import User
from app.utils.password_policy import validate_password
from app.utils.totp import encrypt_secret, generate_totp_secret, verify_totp


def _make_user(email, *, confirmed=True, must_change=False, totp=False):
    user = User(
        email=email,
        first_name='Test',
        last_name='User',
        is_active=True,
        is_admin=False,
        is_email_confirmed=confirmed,
        must_change_password=must_change,
    )
    user.set_password('StrongPass#2026!')
    if totp:
        secret = generate_totp_secret()
        user.totp_secret = encrypt_secret(secret)
        user.totp_enabled = True
    else:
        secret = None
    db.session.add(user)
    db.session.commit()
    return user, secret


def test_confirm_email_burns_code_after_five_failures(client, app):
    user, _ = _make_user('burn@example.com', confirmed=False)
    user.confirmation_code = '654321'
    user.confirmation_code_expires = datetime.utcnow() + timedelta(hours=1)
    db.session.commit()

    client.post('/login', data={'email': 'burn@example.com', 'password': 'StrongPass#2026!'})

    for _ in range(5):
        resp = client.post('/confirm-email', data={'confirmation_code': '000000'})
        assert resp.status_code == 200

    db.session.refresh(user)
    assert user.confirmation_code is None
    assert user.confirmation_code_expires is None


def test_api_login_blocks_must_change_password(client, app):
    _make_user('mustchange@example.com', must_change=True)
    resp = client.post('/api/auth/login', json={
        'email': 'mustchange@example.com',
        'password': 'StrongPass#2026!',
        'return_token': True,
    })
    assert resp.status_code == 403
    data = resp.get_json()
    assert data['requires_password_change'] is True
    assert 'token' not in data


def test_totp_replay_blocked(app):
    user, secret = _make_user('totp@example.com', totp=True)
    code = pyotp.TOTP(secret).now()

    assert verify_totp(user.totp_secret, code, user=user) is True
    assert verify_totp(user.totp_secret, code, user=user) is False


def test_pending_2fa_expires_after_ttl(client, app):
    user, _ = _make_user('pending2fa@example.com', totp=True)
    with client.session_transaction() as sess:
        sess['pending_2fa_user_id'] = user.id
        sess['pending_2fa_created_at'] = time.time() - 601

    resp = client.get('/login/2fa', follow_redirects=False)
    assert resp.status_code == 302
    assert '/login' in resp.headers['Location']


def test_password_policy_rejects_common_weak_password():
    ok, _ = validate_password('Password123!')
    assert ok is False
    ok_user, _ = validate_password('MaxMustermann123!', user_inputs=['max.mustermann', 'Max', 'Mustermann'])
    assert ok_user is False


def test_desktop_login_uses_single_use_exchange_code(client, app):
    user, _ = _make_user('desktop@example.com')
    _, api_token = ApiToken.create_token(user_id=user.id, name='Desktop', expires_in_days=1)

    # Long-lived ApiToken must not work directly on /desktop-login
    rejected = client.get(f'/desktop-login?token={api_token}', follow_redirects=False)
    assert rejected.status_code == 302
    assert '/login' in rejected.headers['Location']

    # Exchange Bearer ApiToken for a 60s single-use code
    code_resp = client.post(
        '/api/auth/desktop-sso-code',
        headers={'Authorization': f'Bearer {api_token}'},
    )
    assert code_resp.status_code == 200
    sso_code = code_resp.get_json()['code']

    # SSO code must not be usable as a general API token
    verify_resp = client.post('/api/auth/verify-token', json={'token': sso_code})
    assert verify_resp.status_code == 401

    # First redemption succeeds with hardened headers
    resp = client.get(f'/desktop-login?code={sso_code}', follow_redirects=False)
    assert resp.status_code == 302
    assert '/dashboard' in resp.headers['Location']
    assert resp.headers.get('Referrer-Policy') == 'no-referrer'
    assert resp.headers.get('Cache-Control') == 'no-store'

    # Second redemption of the same code is rejected
    replay = client.get(f'/desktop-login?code={sso_code}', follow_redirects=False)
    assert replay.status_code == 302
    assert '/login' in replay.headers['Location']


def test_register_and_locked_login_do_not_enumerate_users(client, app):
    user, _ = _make_user('existing@example.com')
    user.failed_login_until = datetime.utcnow() + timedelta(minutes=10)
    db.session.commit()

    reg = client.post('/register', data={
        'email': 'existing@example.com',
        'password': 'StrongPass#2026!',
        'password_confirm': 'StrongPass#2026!',
        'first_name': 'Existing',
        'last_name': 'User',
        'privacy_accepted': 'on',
    }, follow_redirects=False)
    assert reg.status_code == 302
    assert '/login' in reg.headers['Location']
    # Consume the flash from /register redirect before comparing /login responses
    client.get('/login')

    locked = client.post('/login', data={
        'email': 'existing@example.com',
        'password': 'WrongPassword123!',
    })
    unknown = client.post('/login', data={
        'email': 'unknown@example.com',
        'password': 'WrongPassword123!',
    })
    assert locked.get_data(as_text=True) == unknown.get_data(as_text=True)

    api_locked = client.post('/api/auth/login', json={'email': 'existing@example.com', 'password': 'WrongPassword123!'})
    api_unknown = client.post('/api/auth/login', json={'email': 'unknown@example.com', 'password': 'WrongPassword123!'})
    assert api_locked.status_code == 401
    assert api_locked.get_json() == api_unknown.get_json()


def test_google_login_rejects_unverified_email(app, monkeypatch):
    from app.utils import google_login

    class _FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    def _fake_post(*args, **kwargs):
        return _FakeResp({'access_token': 'tok', 'expires_in': 3600})

    def _fake_get(*args, **kwargs):
        return _FakeResp({'id': 'sub-1', 'email': 'u@example.com', 'verified_email': False})

    monkeypatch.setattr(google_login, 'get_google_credentials', lambda: {'client_id': 'cid', 'client_secret': 'sec'})
    monkeypatch.setattr(google_login, 'google_oauth_redirect_uri', lambda: 'https://example.com/google/callback')
    monkeypatch.setattr(google_login.requests, 'post', _fake_post)
    monkeypatch.setattr(google_login.requests, 'get', _fake_get)

    with app.test_request_context('/google/callback'):
        from flask import session
        session['google_login_state'] = 'st1'
        session['google_login_purpose'] = 'login'
        try:
            google_login.exchange_google_login_code('code1', 'st1')
            assert False, 'Expected RuntimeError for unverified Google email'
        except RuntimeError as exc:
            assert 'verifiziert' in str(exc)


def test_webauthn_requires_rp_and_origin_in_production(app, monkeypatch):
    from app.utils.webauthn_helper import WebAuthnError, get_rp_config

    monkeypatch.setenv('FLASK_ENV', 'production')
    monkeypatch.delenv('WEBAUTHN_RP_ID', raising=False)
    monkeypatch.delenv('WEBAUTHN_ORIGIN', raising=False)
    monkeypatch.setitem(app.config, 'TESTING', False)
    monkeypatch.setattr(app, 'debug', False)

    with app.test_request_context('/passkey/login/options'):
        try:
            get_rp_config()
            assert False, 'Expected WebAuthnError in production without env vars'
        except WebAuthnError as exc:
            assert exc.status_code == 500
