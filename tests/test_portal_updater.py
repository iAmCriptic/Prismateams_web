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
    db.session.commit()

    _login(client, limited)

    # Darf System-Einstellungen sehen, aber ohne Updater-Karte
    resp = client.get('/settings/admin/system')
    assert resp.status_code == 200
    assert b'id="system-updater"' not in resp.data

    # Updater-Endpunkte sind strikt auf Voll-Admins beschränkt
    assert client.post('/settings/admin/system/update/check').status_code == 403
    assert client.post('/settings/admin/system/update/start').status_code == 403
    assert client.get('/settings/admin/system/update/status').status_code == 403


def test_admin_sees_updater_card_and_maintenance_screen_blocks_users(app, client):
    admin = _make_user('full_admin@example.com', is_admin=True)
    normal = _make_user('normal_user@example.com', is_admin=False)

    _login(client, admin)
    resp = client.get('/settings/admin/system')
    assert resp.status_code == 200
    assert b'id="system-updater"' in resp.data

    lock_path = os.path.join(app.instance_path, MAINTENANCE_LOCK_FILE)
    try:
        with open(lock_path, 'w', encoding='utf-8') as fh:
            fh.write('{}')

        # Voll-Admin kommt während Update noch auf System-Einstellungen & Status
        assert client.get('/settings/admin/system').status_code == 200
        status_resp = client.get('/settings/admin/system/update/status')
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
