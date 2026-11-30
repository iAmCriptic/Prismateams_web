from app import db
from app.models.user import User


def _create_user(seen_version=None):
    user = User(
        email='whatsnew_user@example.com',
        first_name='Whats',
        last_name='New',
        is_admin=False,
        is_active=True,
        is_email_confirmed=True,
        portal_onboarding_completed=True,
        whats_new_seen_version=seen_version,
    )
    user.set_password('Secret123!@#')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client):
    resp = client.post(
        '/login',
        data={'email': 'whatsnew_user@example.com', 'password': 'Secret123!@#'},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 200)


def test_whats_new_suppressed_when_key_unchanged_and_shown_when_toggled(client, app):
    with app.app_context():
        _create_user(seen_version='+')
        app.config['WHATS_NEW_KEY'] = '+'

    _login(client)

    # Gleicher Key ('+') -> nicht erneut anzeigen
    resp1 = client.get('/dashboard')
    assert resp1.status_code == 200
    assert b'data-whats-new-auto="0"' in resp1.data

    # Symbol gewechselt ('+' -> '-') -> einmalig anzeigen und speichern
    app.config['WHATS_NEW_KEY'] = '-'
    resp2 = client.get('/dashboard')
    assert resp2.status_code == 200
    assert b'data-whats-new-auto="1"' in resp2.data

    with app.app_context():
        user = User.query.filter_by(email='whatsnew_user@example.com').first()
        assert user.whats_new_seen_version == '-'

    # Folgendes kleines Update (Key bleibt '-') -> nicht erneut anzeigen
    resp3 = client.get('/dashboard')
    assert resp3.status_code == 200
    assert b'data-whats-new-auto="0"' in resp3.data


def test_api_whats_new_seen_persists_active_key(client, app):
    with app.app_context():
        _create_user(seen_version=None)
        app.config['WHATS_NEW_KEY'] = '+'

    _login(client)

    resp = client.post('/api/dashboard/whats-new/seen')
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['success'] is True
    assert data['key'] == '+'

    with app.app_context():
        user = User.query.filter_by(email='whatsnew_user@example.com').first()
        assert user.whats_new_seen_version == '+'
