"""Regression tests for critical/high access control fixes."""

import os
from datetime import datetime, timedelta

from app import db
from app.models.booking_personal import BookingPersonalEvent
from app.models.calendar import Calendar, CalendarEvent, CalendarSyncSource
from app.models.duty_roster import DutyTimeEntry
from app.models.email import EmailAttachment, EmailMessage, EmailPermission, Mailbox
from app.models.excalidraw import ExcalidrawDrawing
from app.models.file import File, Folder
from app.models.settings import SystemSettings
from app.models.todo import TodoItem
from app.models.user import User
from app.models.wiki import WikiPage
from app.utils.multi_calendars import can_delete_event, can_edit_event, can_view_calendar
from app.utils.multi_mailboxes import user_has_mailbox_access
from app.utils.private_files import can_edit_file, can_edit_folder, can_manage_acl, can_view_file
from app.utils.webdav import ops as webdav_ops


def _make_user(email, *, full_access=False, can_access_public=True):
    user = User(
        email=email,
        first_name='Sec',
        last_name='Tester',
        is_active=True,
        is_admin=False,
        is_email_confirmed=True,
        has_full_access=full_access,
        can_access_public=can_access_public,
    )
    user.set_password('StrongPass#2026!')
    db.session.add(user)
    db.session.commit()
    return user


def _login_session(client, user):
    client.post('/logout', follow_redirects=False)
    resp = client.post(
        '/login',
        data={'email': user.email, 'password': 'StrongPass#2026!'},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302)


def test_uploads_blocks_unauthenticated_and_non_booking_personal(client, app, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    (tmp_path / 'files').mkdir()
    (tmp_path / 'files' / 'secret.txt').write_text('top-secret', encoding='utf-8')
    (tmp_path / 'booking_personal' / '1').mkdir(parents=True)
    (tmp_path / 'booking_personal' / '1' / 'contract.pdf').write_text('pdf', encoding='utf-8')
    (tmp_path / 'booking_personal' / '1' / 'header_1_banner.png').write_bytes(b'png')

    ev = BookingPersonalEvent(
        name='Fest',
        header_image_path='/uploads/booking_personal/1/header_1_banner.png',
    )
    db.session.add(ev)
    db.session.commit()

    assert client.get('/uploads/files/secret.txt').status_code == 404
    assert client.get('/uploads/booking_personal/1/contract.pdf').status_code == 403
    assert client.get('/uploads/booking_personal/1/header_1_banner.png').status_code == 200

    no_access = _make_user('nobp@example.com', full_access=False)
    _login_session(client, no_access)
    assert client.get('/uploads/booking_personal/1/contract.pdf').status_code == 403


def test_booking_personal_and_helpers_enforce_module_access(client, app):
    no_access = _make_user('nomod@example.com', full_access=False)
    _login_session(client, no_access)
    assert client.get('/booking-personal/').status_code == 403
    assert client.get('/helfer/').status_code == 403


def test_email_idor_blocked_for_other_private_mailbox(client, app):
    owner = _make_user('mail_owner@example.com', full_access=True)
    attacker = _make_user('mail_attacker@example.com', full_access=True)
    db.session.add(EmailPermission(user_id=attacker.id, can_read=True, can_send=True))

    mb = Mailbox(
        name='owner-private',
        display_name='Owner Private',
        mailbox_type='private',
        owner_id=owner.id,
        is_active=True,
    )
    db.session.add(mb)
    db.session.flush()
    msg = EmailMessage(
        subject='Secret',
        sender='a@b.de',
        recipients='owner@example.com',
        folder='INBOX',
        mailbox_id=mb.id,
    )
    db.session.add(msg)
    db.session.flush()
    att = EmailAttachment(
        email_id=msg.id,
        filename='secret.txt',
        content_type='text/plain',
        size=3,
        content=b'abc',
    )
    db.session.add(att)
    db.session.commit()

    _login_session(client, attacker)
    assert client.post(f'/email/delete/{msg.id}').status_code == 403
    assert client.post(f'/email/move/{msg.id}', json={'folder': 'Trash'}).status_code == 403
    assert client.post(f'/email/messages/{msg.id}/read-state', json={'state': 'read'}).status_code == 403
    assert client.post(f'/email/messages/{msg.id}/color-dot', json={'color': 'red'}).status_code == 403
    assert client.get(f'/email/print/{msg.id}').status_code in (302, 403)
    assert client.get(f'/email/attachment/{att.id}').status_code in (302, 403)


def test_api_events_enforces_module_and_calendar_access(client, app):
    owner = _make_user('cal_owner@example.com', full_access=True)
    other = _make_user('cal_other@example.com', full_access=True)
    no_cal = _make_user('no_cal@example.com', full_access=False)

    cal = Calendar(name='Private Cal', calendar_type='personal', owner_id=owner.id)
    db.session.add(cal)
    db.session.flush()
    ev = CalendarEvent(
        title='Private Meeting',
        start_time=datetime.utcnow() + timedelta(hours=1),
        end_time=datetime.utcnow() + timedelta(hours=2),
        created_by=owner.id,
        calendar_id=cal.id,
    )
    db.session.add(ev)
    db.session.commit()

    _login_session(client, no_cal)
    assert client.get('/api/events').status_code == 403
    assert client.get(f'/api/events/{ev.id}').status_code == 403

    _login_session(client, other)
    assert client.get(f'/api/events/{ev.id}').status_code == 403


def test_comments_enforce_target_access_for_file_and_wiki(client, app):
    owner = _make_user('comm_owner@example.com', full_access=True)
    other = _make_user('comm_other@example.com', full_access=True)

    folder = Folder(name='Priv', created_by=owner.id, space='personal', is_personal_root=True)
    db.session.add(folder)
    db.session.flush()
    f = File(
        name='secret.txt',
        original_name='secret.txt',
        folder_id=folder.id,
        uploaded_by=owner.id,
        file_path='/tmp/secret.txt',
        file_size=1,
        space='personal',
        is_current=True,
    )
    page = WikiPage(
        title='Secret Wiki',
        slug='secret-wiki',
        content='hidden',
        file_path='secret.md',
        visibility='private',
        created_by=owner.id,
    )
    db.session.add_all([f, page])
    db.session.commit()

    _login_session(client, other)
    assert client.get(f'/api/comments/file/{f.id}').status_code == 403
    assert client.post(f'/api/comments/file/{f.id}', json={'content': 'hi'}).status_code == 403
    assert client.get(f'/api/comments/wiki/{page.id}').status_code == 403
    assert client.post(f'/api/comments/wiki/{page.id}', json={'content': 'hi'}).status_code == 403


def test_calendar_sync_now_requires_owner_or_admin(client, app):
    owner = _make_user('sync_owner@example.com', full_access=True)
    other = _make_user('sync_other@example.com', full_access=True)
    src = CalendarSyncSource(
        name='Owner Feed',
        url='https://example.com/feed.ics',
        created_by=owner.id,
    )
    db.session.add(src)
    db.session.commit()

    _login_session(client, other)
    resp = client.post('/calendar/import', data={'action': 'sync_now', 'source_id': src.id})
    assert resp.status_code in (302, 403)


def test_webdav_public_root_blocks_team_only_user(app):
    team_only = _make_user('team_only@example.com', full_access=True, can_access_public=False)
    try:
        webdav_ops.create_folder_record('Hack', None, team_only, 'public')
        assert False, 'Expected PermissionError for team-only user on public root'
    except PermissionError:
        pass


def test_admin_cannot_access_other_users_private_data(client, app):
    owner = _make_user('priv_owner@example.com', full_access=True)
    admin = User(
        email='priv_admin@example.com',
        first_name='Admin',
        last_name='User',
        is_active=True,
        is_admin=True,
        is_email_confirmed=True,
        has_full_access=True,
    )
    admin.set_password('StrongPass#2026!')
    db.session.add(admin)
    db.session.flush()

    priv_root = Folder(name='Eigene', created_by=owner.id, space='personal', is_personal_root=True)
    db.session.add(priv_root)
    db.session.flush()
    priv_sub = Folder(name='SecretSub', parent_id=priv_root.id, created_by=owner.id, space='personal')
    db.session.add(priv_sub)
    db.session.flush()
    priv_file = File(
        name='priv.txt',
        original_name='priv.txt',
        folder_id=priv_sub.id,
        uploaded_by=owner.id,
        file_path='/tmp/priv.txt',
        file_size=1,
        space='personal',
        is_current=True,
    )
    priv_mb = Mailbox(
        name='priv-mb',
        display_name='Priv MB',
        mailbox_type='private',
        owner_id=owner.id,
        is_active=True,
    )
    priv_cal = Calendar(name='Priv Cal', calendar_type='personal', owner_id=owner.id)
    db.session.add_all([priv_file, priv_mb, priv_cal])
    db.session.flush()
    priv_ev = CalendarEvent(
        title='Secret Event',
        start_time=datetime.utcnow() + timedelta(hours=1),
        end_time=datetime.utcnow() + timedelta(hours=2),
        created_by=owner.id,
        calendar_id=priv_cal.id,
    )
    priv_todo = TodoItem(
        title='Secret Todo',
        visibility='private',
        created_by_id=owner.id,
        assignee_id=owner.id,
    )
    priv_drawing = ExcalidrawDrawing(
        name='Secret Drawing',
        file_path='secret.excalidraw',
        visibility='private',
        created_by=owner.id,
        room_id='room1',
        room_key='key1',
    )
    priv_duty = DutyTimeEntry(
        user_id=owner.id,
        date=datetime.utcnow().date(),
        entry_type='work',
    )
    db.session.add_all([priv_ev, priv_todo, priv_drawing, priv_duty])
    db.session.commit()

    assert can_view_file(priv_file, admin) is False
    assert can_edit_file(priv_file, admin) is False
    assert can_edit_folder(priv_sub, admin) is False
    assert can_manage_acl(priv_file, 'file', admin) is False
    assert user_has_mailbox_access(admin, priv_mb, 'read') is False
    assert user_has_mailbox_access(admin, priv_mb, 'send') is False
    assert can_view_calendar(admin, priv_cal) is False
    assert can_edit_event(admin, priv_ev) is False
    assert can_delete_event(admin, priv_ev) is False

    _login_session(client, admin)
    assert client.delete(f'/todos/api/items/todo/{priv_todo.id}').status_code == 403
    assert client.post(f'/excalidraw/delete/{priv_drawing.id}').status_code in (302, 403)
    assert client.post(f'/duty-roster/private/entry/{priv_duty.id}/delete').status_code in (302, 403)


def test_admin_respects_module_roles_and_content_flags(app):
    from app.utils.access_control import has_module_access
    from app.utils.user_content_access import user_may_access_public

    limited_admin = User(
        email='limited_admin@example.com',
        first_name='Limited',
        last_name='Admin',
        is_active=True,
        is_admin=True,
        is_super_admin=True,
        has_full_access=False,
        can_access_public=False,
    )
    limited_admin.set_password('StrongPass#2026!')
    db.session.add(limited_admin)
    db.session.commit()

    assert has_module_access(limited_admin, 'module_files') is False
    assert user_may_access_public(limited_admin) is False


def test_webdav_move_file_record_no_nameerror_and_ip_ratelimit(app):
    from app.utils.webdav import auth as webdav_auth

    owner = _make_user('wd_owner@example.com', full_access=True)
    other = _make_user('wd_other@example.com', full_access=True)

    pub_file = File(
        name='pub.txt',
        original_name='pub.txt',
        folder_id=None,
        uploaded_by=owner.id,
        file_path='/tmp/pub.txt',
        file_size=1,
        space='public',
        is_current=True,
    )
    priv_root = Folder(name='PrivRoot', created_by=owner.id, space='personal', is_personal_root=True)
    db.session.add(priv_root)
    db.session.flush()
    priv_sub = Folder(name='PrivSub', parent_id=priv_root.id, created_by=owner.id, space='personal')
    db.session.add_all([pub_file, priv_sub])
    db.session.commit()

    try:
        webdav_ops.move_file_record(pub_file, priv_sub, other, 'personal')
        assert False, 'Expected PermissionError'
    except PermissionError:
        pass

    test_ip = '203.0.113.99'
    webdav_auth._ip_failures.pop(test_ip, None)
    for _ in range(webdav_auth._IP_FAIL_LIMIT):
        assert webdav_auth._is_ip_rate_limited(test_ip) is False
        webdav_auth._record_ip_failure(test_ip)
    assert webdav_auth._is_ip_rate_limited(test_ip) is True
    webdav_auth._ip_failures.pop(test_ip, None)

