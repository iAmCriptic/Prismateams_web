from app import db
from app.models.settings import SystemSettings
from app.models.user import User


def test_api_users_blocks_guest_enumeration(client, app):
    with app.app_context():
        regular = User(
            email='reg_api@example.com',
            first_name='Reg',
            last_name='User',
            is_active=True,
            is_email_confirmed=True,
        )
        regular.set_password('Password123!')
        guest = User(
            email='guest_api@example.com',
            first_name='Guest',
            last_name='User',
            is_active=True,
            is_guest=True,
            guest_username='guest_api_user',
            is_email_confirmed=True,
        )
        guest.set_password('Password123!')
        db.session.add_all([regular, guest])
        db.session.commit()
        regular_id = regular.id
        guest_id = guest.id

        from app.models.user_session import UserSession
        db.session.add(UserSession(user_id=guest_id, session_id='test-guest-sess-1', is_active=True))
        db.session.commit()

    with client.session_transaction() as sess:
        sess['_user_id'] = str(guest_id)
        sess['_fresh'] = True
        sess['session_id'] = 'test-guest-sess-1'

    r_list = client.get('/api/users')
    assert r_list.status_code == 403

    r_other = client.get(f'/api/users/{regular_id}')
    assert r_other.status_code == 403

    r_status = client.get(f'/api/users/{regular_id}/status')
    assert r_status.status_code == 403

    r_self = client.get(f'/api/users/{guest_id}')
    assert r_self.status_code == 200


def test_protocols_and_calendar_reject_external_referrer_redirect(client, app):
    with app.app_context():
        admin = User(
            email='ref_admin@example.com',
            first_name='Ref',
            last_name='Admin',
            is_active=True,
            is_admin=True,
            has_full_access=True,
            is_email_confirmed=True,
        )
        admin.set_password('Password123!')
        db.session.add(admin)
        for key in ('module_protocols', 'module_calendar'):
            s = SystemSettings.query.filter_by(key=key).first()
            if not s:
                db.session.add(SystemSettings(key=key, value='True'))
            else:
                s.value = 'True'
        db.session.commit()
        admin_id = admin.id

    with client.session_transaction() as sess:
        sess['_user_id'] = str(admin_id)
        sess['_fresh'] = True

    resp_cal = client.post(
        '/calendar/nextcloud/sync-now',
        headers={'Referer': 'https://evil.example.com/phish'},
        follow_redirects=False,
    )
    assert resp_cal.status_code == 302
    assert 'evil.example.com' not in (resp_cal.headers.get('Location') or '')

    resp_proto = client.post(
        '/protocols/folders/create',
        data={'name': ''},
        headers={'Referer': 'https://evil.example.com/phish'},
        follow_redirects=False,
    )
    assert resp_proto.status_code == 302
    assert 'evil.example.com' not in (resp_proto.headers.get('Location') or '')
