"""Security regression tests for the calendar module."""

import io
import os

os.environ['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
os.environ['PRISMATEAMS_SKIP_SCHEMA_INIT'] = '1'
os.environ['PRISMATEAMS_RUNNING_MIGRATIONS'] = '1'
os.environ['FLASK_ENV'] = 'testing'

from datetime import datetime, timedelta
import pytest

from app import create_app, db
from app.blueprints.calendar.helpers import generate_recurring_instances
from app.models.calendar import Calendar, CalendarEvent, CalendarSyncSource, PublicCalendarFeed
from app.models.settings import SystemSettings
from app.models.user import User
from app.utils.multi_calendars import (
    can_create_in_calendar,
    can_manage_calendar,
    create_extra_calendar,
    list_sidebar_calendars,
)
from app.utils.nextcloud_caldav import _parse_xml_safely
from app.utils.system_settings_cache import invalidate_system_settings_cache


@pytest.fixture(scope='session')
def app_instance():
    app = create_app('testing')
    app.config.update({
        'TESTING': True,
        'WTF_CSRF_ENABLED': False,
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
        'RATELIMIT_ENABLED': False,
    })
    return app


@pytest.fixture
def app(app_instance):
    with app_instance.app_context():
        db.create_all()
        invalidate_system_settings_cache()
        yield app_instance
        db.session.remove()
        db.drop_all()
        invalidate_system_settings_cache()


def _make_user(email, *, is_admin=False, is_guest=False):
    u = User(
        email=email,
        first_name='Test',
        last_name='User',
        is_active=True,
        is_admin=is_admin,
        is_guest=is_guest,
        is_email_confirmed=True,
        has_full_access=True,
    )
    u.set_password('Password123!@#')
    db.session.add(u)
    db.session.flush()
    return u


def _login(client, user):
    client.post('/logout', follow_redirects=True)
    client.post('/login', data={'email': user.email, 'password': 'Password123!@#'}, follow_redirects=True)


def _set_setting(key, value):
    s = SystemSettings.query.filter_by(key=key).first()
    if s:
        s.value = str(value)
    else:
        db.session.add(SystemSettings(key=key, value=str(value)))
    db.session.commit()
    invalidate_system_settings_cache()


def test_import_page_does_not_leak_other_users_sync_urls(app):
    alice = _make_user('alice@example.com')
    bob = _make_user('bob@example.com')
    secret_url = 'https://example.com/private-ical?token=supersecret123'
    src = CalendarSyncSource(name='Alice Secret', url=secret_url, created_by=alice.id, is_active=True)
    db.session.add(src)
    db.session.commit()

    client = app.test_client()
    _login(client, bob)
    resp = client.get('/calendar/import')
    assert resp.status_code == 200
    assert b'supersecret123' not in resp.data
    assert b'Alice Secret' not in resp.data


def test_import_ics_rejects_oversized_file(app):
    alice = _make_user('alice@example.com')
    db.session.commit()

    client = app.test_client()
    _login(client, alice)
    oversized = io.BytesIO(b'A' * (5 * 1024 * 1024 + 100))
    resp = client.post(
        '/calendar/import',
        data={'action': 'import_file', 'ical_file': (oversized, 'big.ics')},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b'zu gro' in resp.data


def test_sync_rejects_non_https_urls(app):
    alice = _make_user('alice@example.com')
    src = CalendarSyncSource(
        name='Src',
        url='https://example.com/cal.ics',
        created_by=alice.id,
        is_active=True,
    )
    db.session.add(src)
    db.session.commit()

    client = app.test_client()
    _login(client, alice)

    resp_add = client.post('/calendar/import', data={
        'action': 'add_sync',
        'sync_name': 'Plain HTTP',
        'sync_url': 'http://example.com/cal.ics',
    })
    assert resp_add.status_code == 302
    assert CalendarSyncSource.query.filter_by(name='Plain HTTP').first() is None

    resp_edit = client.post('/calendar/import', data={
        'action': 'edit_sync',
        'source_id': str(src.id),
        'sync_name': 'Src',
        'sync_url': 'file:///etc/passwd',
    })
    assert resp_edit.status_code == 302
    db.session.refresh(src)
    assert src.url == 'https://example.com/cal.ics'


def test_recurrence_interval_and_range_dos_protection(app):
    alice = _make_user('alice@example.com')
    db.session.commit()

    client = app.test_client()
    _login(client, alice)

    # Create event with malicious recurrence_interval=0 and invalid recurrence_days
    resp = client.post('/calendar/create', data={
        'title': 'DoS Test',
        'start_date': '2026-01-01',
        'start_time': '10:00',
        'end_date': '2026-01-01',
        'end_time': '11:00',
        'is_recurring': 'on',
        'recurrence_type': 'monthly',
        'recurrence_interval': '0',
        'recurrence_days': 'abc,9,1',
    })
    assert resp.status_code == 302
    ev = CalendarEvent.query.filter_by(title='DoS Test').first()
    assert ev is not None
    assert ev.recurrence_interval == 1
    assert ev.recurrence_days == '1'

    # Even if a legacy row has interval=0 in DB, generate_recurring_instances must not loop or divide by zero
    ev.recurrence_interval = 0
    instances = generate_recurring_instances(ev, datetime(2026, 2, 1), datetime(2026, 4, 1), max_instances=10)
    assert len(instances) <= 10

    # Range endpoint rejects > 366 days
    resp_range = client.get('/calendar/api/events/range/2020-01-01/2030-01-01')
    assert resp_range.status_code == 400


def test_sidebar_hides_other_users_imported_calendars(app):
    alice = _make_user('alice@example.com')
    bob = _make_user('bob@example.com')
    cal = Calendar(name='Alice Imported', calendar_type='imported', owner_id=alice.id, color='#6c757d')
    db.session.add(cal)
    db.session.commit()

    sidebar = list_sidebar_calendars(bob)
    other_names = [c.name for c in sidebar['others']]
    assert 'Alice Imported' not in other_names


def test_guest_cannot_create_or_manage_nextcloud_calendar(app):
    _set_setting('calendar_nextcloud_enabled', 'true')
    _set_setting('calendar_storage_mode', 'hybrid')
    guest = _make_user('guest@example.com', is_guest=True)
    nc_cal = Calendar(
        name='NC Shared',
        calendar_type='nextcloud',
        storage_backend='nextcloud',
        remote_url='https://nc.example.com/cal',
        remote_read_only=False,
    )
    db.session.add(nc_cal)
    db.session.commit()

    assert can_create_in_calendar(guest, nc_cal) is False
    assert can_manage_calendar(guest, nc_cal) is False

    client = app.test_client()
    _login(client, guest)
    resp = client.post('/calendar/calendars/create', data={
        'name': 'Guest NC',
        'calendar_type': 'nextcloud',
        'color': '#0d6efd',
    })
    assert resp.status_code == 302
    assert Calendar.query.filter_by(name='Guest NC').first() is None


def test_create_extra_calendar_sanitizes_color(app):
    alice = _make_user('alice@example.com')
    db.session.commit()

    cal, err = create_extra_calendar(alice, 'My Cal', 'public', color='#0d6efd;background-image:url(x)')
    assert err is None
    assert cal.color == '#198754'

    from app.utils.multi_calendars import update_calendar_meta
    assert update_calendar_meta(alice, cal, color='#;a:b;') is True
    assert cal.color == '#198754'
    assert update_calendar_meta(alice, cal, color='#ABCDEF') is True
    assert cal.color == '#abcdef'


def test_feed_rotate_and_cache_headers(app):
    _set_setting('calendar_export_enabled', 'true')
    alice = _make_user('alice@example.com')
    feed = PublicCalendarFeed(token='initial-token-123', created_by=alice.id, name='Alice Feed')
    db.session.add(feed)
    db.session.commit()

    client = app.test_client()
    _login(client, alice)
    resp_rotate = client.post('/calendar/feed/rotate')
    assert resp_rotate.status_code == 302
    db.session.refresh(feed)
    assert feed.token != 'initial-token-123'

    resp_ics = client.get(f'/calendar/feed/public/{feed.token}.ics')
    assert resp_ics.status_code == 200
    assert 'no-store' in resp_ics.headers.get('Cache-Control', '')


def test_index_skips_list_preload_for_month_view(app):
    from app.utils.multi_calendars import get_public_calendar

    alice = _make_user('alice@example.com')
    pub = get_public_calendar()
    ev = CalendarEvent(
        title='MonthViewSkipTest',
        start_time=datetime.utcnow() + timedelta(days=1),
        end_time=datetime.utcnow() + timedelta(days=1, hours=1),
        created_by=alice.id,
        calendar_id=pub.id,
        is_recurring_instance=False,
    )
    db.session.add(ev)
    db.session.commit()

    client = app.test_client()
    _login(client, alice)
    resp_month = client.get('/calendar/?view=month')
    assert resp_month.status_code == 200
    assert b'data-list-loaded="0"' in resp_month.data
    assert b'MonthViewSkipTest' not in resp_month.data

    resp_list = client.get('/calendar/?view=list')
    assert resp_list.status_code == 200
    assert b'data-list-loaded="1"' in resp_list.data
    assert b'MonthViewSkipTest' in resp_list.data


def test_parse_xml_safely_rejects_entity_expansion():
    evil = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><root>&lol;</root>'
    with pytest.raises(ValueError):
        _parse_xml_safely(evil)
    padded_evil = b'<?xml version="1.0"?>' + (b' ' * 5000) + b'<!DOCTYPE lolz [<!ENTITY lol "lol">]><root>&lol;</root>'
    with pytest.raises(ValueError):
        _parse_xml_safely(padded_evil)


def test_fetch_ical_from_url_pins_resolved_ip_and_blocks_private(monkeypatch):
    import socket
    import requests
    from app.utils import ical as ical_mod

    # Private/loopback IPs must be blocked
    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))],
    )
    with pytest.raises(ValueError):
        ical_mod.fetch_ical_from_url('https://rebind.example.com/cal.ics')

    # Public IP must be pinned directly in the request URL (no second DNS lookup)
    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))],
    )
    captured = {}

    class _FakeResp:
        is_redirect = False
        status_code = 200
        headers = {}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=65536):
            yield b'BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n'

        def close(self):
            return None

    def _fake_get(self, url, **kwargs):
        captured['url'] = url
        captured['headers'] = kwargs.get('headers', {})
        return _FakeResp()

    monkeypatch.setattr(requests.Session, 'get', _fake_get)
    body = ical_mod.fetch_ical_from_url('https://calendar.example.com/feed.ics')
    assert 'BEGIN:VCALENDAR' in body
    assert captured['url'].startswith('https://93.184.216.34:443/feed.ics')
    assert captured['headers'].get('Host') == 'calendar.example.com'


def test_google_connect_and_list_errors_do_not_leak_exception_text(app, monkeypatch):
    alice = _make_user('alice@example.com')
    db.session.commit()

    from app.utils import integrations as int_mod
    from app.utils import google_calendar_sync as gsync_mod

    monkeypatch.setattr(int_mod, 'google_oauth_configured', lambda: True)
    monkeypatch.setattr(gsync_mod, 'get_google_calendar_oauth_url', lambda: (_ for _ in ()).throw(RuntimeError('SECRET_INTERNAL_STACK')))

    client = app.test_client()
    _login(client, alice)
    resp = client.get('/calendar/import/google-connect', follow_redirects=True)
    assert resp.status_code == 200
    assert b'SECRET_INTERNAL_STACK' not in resp.data
