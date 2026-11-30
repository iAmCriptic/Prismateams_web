"""Tests for protocol progress rail, upcoming meeting status, and public agenda submissions."""

from datetime import date, time

from app import db
from app.models import (
    CalendarEvent,
    Protocol,
    ProtocolAgendaItem,
    ProtocolFolder,
    ProtocolTemplate,
    SystemSettings,
    Team,
    TeamMember,
    User,
)
from app.models.protocol import PROTOCOL_STATUS_DRAFT, PROTOCOL_STATUS_UPCOMING


def _create_user(email: str, label: str, is_admin: bool = False) -> User:
    u = User(
        email=email,
        first_name='Test',
        last_name=label,
        is_active=True,
        is_email_confirmed=True,
        is_admin=is_admin,
        has_full_access=True,
    )
    u.set_password('Secret123!@#')
    db.session.add(u)
    db.session.commit()
    return u


def _enable_protocols_module():
    row = SystemSettings.query.filter_by(key='module_protocols').first()
    if not row:
        row = SystemSettings(key='module_protocols', value='true')
        db.session.add(row)
    else:
        row.value = 'true'
    db.session.commit()


def _login(client, user: User):
    res = client.post('/login', data={'email': user.email, 'password': 'Secret123!@#'}, follow_redirects=False)
    assert res.status_code in (200, 302)


def test_upcoming_protocol_lifecycle_and_quick_add(app, client):
    _enable_protocols_module()
    creator = _create_user('up_creator@example.com', 'Creator', is_admin=False)
    viewer = _create_user('up_viewer@example.com', 'Viewer', is_admin=False)

    _login(client, creator)
    res = client.post(
        '/protocols/create',
        data={
            'title': 'Monatsmeeting',
            'meeting_date': '2026-12-15',
            'start_time': '18:00',
            'visibility': 'public',
            'submit_mode': 'upcoming',
        },
        follow_redirects=False,
    )
    assert res.status_code == 302
    proto = Protocol.query.filter_by(title='Monatsmeeting').first()
    assert proto is not None
    assert proto.is_upcoming

    # Status filter shows upcoming protocol
    res_idx = client.get('/protocols/?status=upcoming')
    assert res_idx.status_code == 200
    assert b'Monatsmeeting' in res_idx.data

    # Another logged-in user who can view the public protocol can quick-add a TOP
    client.post('/logout', follow_redirects=False)
    _login(client, viewer)
    res_add = client.post(
        f'/protocols/{proto.id}/agenda/quick-add',
        json={'title': 'Budget 2027'},
    )
    assert res_add.status_code == 200
    data = res_add.get_json()
    assert data['ok'] is True
    assert data['item']['title'] == 'Budget 2027'
    assert data['item']['added_by_name'] == 'Test Viewer'

    # Private upcoming protocol cannot be quick-added or started by another user
    private_proto = Protocol(
        title='Privates Meeting',
        meeting_date=date(2026, 12, 18),
        start_time=time(14, 0),
        status=PROTOCOL_STATUS_UPCOMING,
        visibility='private',
        created_by=creator.id,
    )
    db.session.add(private_proto)
    db.session.commit()

    res_priv_add = client.post(
        f'/protocols/{private_proto.id}/agenda/quick-add',
        json={'title': 'Verboten'},
    )
    assert res_priv_add.status_code == 403

    res_start_denied = client.post(f'/protocols/{private_proto.id}/start', follow_redirects=False)
    assert res_start_denied.status_code == 302
    db.session.refresh(private_proto)
    assert private_proto.status == PROTOCOL_STATUS_UPCOMING

    # Creator starts the meeting -> transitions to draft
    client.post('/logout', follow_redirects=False)
    _login(client, creator)
    res_start = client.post(f'/protocols/{proto.id}/start', follow_redirects=False)
    assert res_start.status_code == 302
    db.session.refresh(proto)
    assert proto.status == PROTOCOL_STATUS_DRAFT

    # Quick-add is now rejected because meeting already started
    res_add_after = client.post(
        f'/protocols/{proto.id}/agenda/quick-add',
        json={'title': 'Zu spaet'},
    )
    assert res_add_after.status_code == 400


def test_public_agenda_link_submission_and_closing(app, client):
    _enable_protocols_module()
    creator = _create_user('pub_creator@example.com', 'PubCreator', is_admin=True)
    _login(client, creator)

    proto = Protocol(
        title='Vereinsversammlung',
        meeting_date=date(2026, 12, 20),
        start_time=time(19, 0),
        participants_text='Geheimer Teilnehmer',
        status=PROTOCOL_STATUS_UPCOMING,
        visibility='public',
        created_by=creator.id,
    )
    db.session.add(proto)
    db.session.flush()
    db.session.add(
        ProtocolAgendaItem(
            protocol_id=proto.id,
            position=0,
            title='Eröffnung',
            content_html='<p>Interne Notiz</p>',
        )
    )
    db.session.commit()

    # Enable public link
    res_toggle = client.post(f'/protocols/{proto.id}/public-agenda', json={'enabled': True})
    assert res_toggle.status_code == 200
    payload = res_toggle.get_json()
    assert payload['ok'] is True
    assert payload['enabled'] is True
    db.session.refresh(proto)
    token = proto.public_agenda_token
    assert token

    # Anonymous guest opens public link
    client.post('/logout', follow_redirects=False)
    res_get = client.get(f'/protocols/public/{token}')
    assert res_get.status_code == 200
    assert b'Vereinsversammlung' in res_get.data
    assert 'Eröffnung'.encode('utf-8') in res_get.data
    # Internal notes and participants must NOT leak
    assert b'Interne Notiz' not in res_get.data
    assert b'Geheimer Teilnehmer' not in res_get.data

    # Anonymous guest submits a new TOP
    res_post = client.post(
        f'/protocols/public/{token}',
        data={'title': 'Sommerfest Planung', 'submitter_name': 'Gast Petra'},
        follow_redirects=True,
    )
    assert res_post.status_code == 200
    assert b'Sommerfest Planung' in res_post.data
    item = ProtocolAgendaItem.query.filter_by(protocol_id=proto.id, title='Sommerfest Planung').first()
    assert item is not None
    assert item.added_by_name == 'Gast Petra'

    # Creator disables public link -> submissions closed
    _login(client, creator)
    res_off = client.post(f'/protocols/{proto.id}/public-agenda', json={'enabled': False})
    assert res_off.status_code == 200
    client.post('/logout', follow_redirects=False)

    res_closed = client.post(
        f'/protocols/public/{token}',
        data={'title': 'Nachzügler'},
        follow_redirects=True,
    )
    assert res_closed.status_code == 200
    assert ProtocolAgendaItem.query.filter_by(protocol_id=proto.id, title='Nachzügler').first() is None


def test_progress_rail_renders_top_titles_in_editor(app, client):
    _enable_protocols_module()
    user = _create_user('rail@example.com', 'Rail', is_admin=True)
    _login(client, user)

    proto = Protocol(
        title='Quartalsmeeting',
        meeting_date=date(2026, 12, 1),
        start_time=time(10, 0),
        status=PROTOCOL_STATUS_DRAFT,
        visibility='public',
        created_by=user.id,
    )
    db.session.add(proto)
    db.session.flush()
    top1 = ProtocolAgendaItem(protocol_id=proto.id, position=0, title='Rückblick Q3')
    top2 = ProtocolAgendaItem(protocol_id=proto.id, position=1, title='Ausblick Q4')
    db.session.add_all([top1, top2])
    db.session.commit()

    res = client.get(f'/protocols/{proto.id}/item/{top1.id}')
    assert res.status_code == 200
    assert b'protocols-progress-rail' in res.data
    assert b'protocols-progress-mobile' in res.data
    assert b'data-rail-add-top' in res.data
    assert 'Rückblick Q3'.encode('utf-8') in res.data
    assert 'Ausblick Q4'.encode('utf-8') in res.data

    # Insert a TOP right after top1
    res_ins = client.post(
        f'/protocols/{proto.id}/item/insert',
        json={'title': 'Spontaner Punkt', 'after_item_id': top1.id},
    )
    assert res_ins.status_code == 200
    ins_data = res_ins.get_json()
    assert ins_data['ok'] is True
    assert [it['title'] for it in ins_data['items']] == ['Rückblick Q3', 'Spontaner Punkt', 'Ausblick Q4']

    # Insert a TOP at the end
    res_end = client.post(
        f'/protocols/{proto.id}/item/insert',
        json={'title': 'Abschluss'},
    )
    assert res_end.status_code == 200
    end_data = res_end.get_json()
    assert [it['title'] for it in end_data['items']] == ['Rückblick Q3', 'Spontaner Punkt', 'Ausblick Q4', 'Abschluss']


def test_upcoming_agenda_inline_and_start_sets_now(app, client):
    _enable_protocols_module()
    user = _create_user('plan@example.com', 'Plan', is_admin=True)
    _login(client, user)

    proto = Protocol(
        title='Planungsmeeting',
        meeting_date=date(2020, 1, 1),
        start_time=time(6, 0),
        participants_text='Anna',
        absent_text='Ben',
        status=PROTOCOL_STATUS_UPCOMING,
        visibility='public',
        created_by=user.id,
    )
    db.session.add(proto)
    db.session.commit()

    # Agenda page shows inline public link widget for upcoming meeting
    res_agenda = client.get(f'/protocols/{proto.id}/agenda')
    assert res_agenda.status_code == 200
    assert b'data-plan-public-card' in res_agenda.data

    # Clicking "Meeting starten" from agenda saves TOPs and goes to attendance confirmation (/start)
    res_to_start = client.post(
        f'/protocols/{proto.id}/agenda',
        data={'action': 'start_meeting', 'titles': ['TOP A', 'TOP B'], 'item_ids': ['', '']},
        follow_redirects=False,
    )
    assert res_to_start.status_code == 302
    assert f'/protocols/{proto.id}/start' in res_to_start.headers['Location']
    db.session.refresh(proto)
    assert proto.is_upcoming
    assert [it.title for it in proto.agenda_items] == ['TOP A', 'TOP B']

    # GET /start shows 3-button attendance rows (no "None" pill) and TOPs, without date/time inputs
    res_start_page = client.get(f'/protocols/{proto.id}/start')
    assert res_start_page.status_code == 200
    assert b'data-status-choice="present"' in res_start_page.data
    assert b'data-status-choice="excused"' in res_start_page.data
    assert b'data-status-choice="absent"' in res_start_page.data
    assert b'value="None"' not in res_start_page.data
    assert b'TOP A' in res_start_page.data
    assert b'name="meeting_date"' not in res_start_page.data

    # POST /start saves attendance from member list + extra, resets date & time to now, enters TOP 1
    res_start = client.post(
        f'/protocols/{proto.id}/start',
        data={
            'member_count': '2',
            'member_name_0': 'Anna',
            'member_status_0': 'present',
            'member_name_1': 'Ben',
            'member_status_1': 'excused',
            'extra_participants_text': 'Clara',
        },
        follow_redirects=False,
    )
    assert res_start.status_code == 302
    assert f'/protocols/{proto.id}/item/' in res_start.headers['Location']
    db.session.refresh(proto)
    assert proto.is_draft
    assert proto.meeting_date != date(2020, 1, 1)
    assert proto.participants_text == 'Anna, Clara'
    assert proto.excused_text == 'Ben'


def test_team_protocol_folders_and_dashboard_controls(app, client):
    _enable_protocols_module()
    user = _create_user('folder_u@example.com', 'FolderU', is_admin=True)
    team = Team(name='Vorstand', color='#198754')
    db.session.add(team)
    db.session.flush()
    db.session.add(TeamMember(team_id=team.id, user_id=user.id))
    db.session.commit()

    _login(client, user)

    # Create team folder
    res_f = client.post(
        '/protocols/folders/create',
        data={'name': 'Finanzen', 'team_id': str(team.id), 'color': '#198754'},
        follow_redirects=False,
    )
    assert res_f.status_code == 302
    folder = ProtocolFolder.query.filter_by(name='Finanzen', team_id=team.id).first()
    assert folder is not None

    # Create protocol in that team and move to folder
    proto = Protocol(
        title='Kassenbericht',
        meeting_date=date(2026, 12, 10),
        start_time=time(17, 0),
        status=PROTOCOL_STATUS_DRAFT,
        visibility='team',
        team_id=team.id,
        created_by=user.id,
    )
    db.session.add(proto)
    db.session.commit()

    res_move = client.post(
        f'/protocols/{proto.id}/move-folder',
        data={'folder_id': str(folder.id)},
        follow_redirects=False,
    )
    assert res_move.status_code == 302
    db.session.refresh(proto)
    assert proto.folder_id == folder.id

    # Dashboard renders folder, grid/list toggle, and top-right filter menu
    res_idx = client.get(f'/protocols/?view=team&team_id={team.id}&folder_id={folder.id}')
    assert res_idx.status_code == 200
    assert b'Kassenbericht' in res_idx.data
    assert b'data-protocols-view-toggle' in res_idx.data
    assert b'protocolsFilterBtn' in res_idx.data

    # Delete folder keeps protocol
    res_del = client.post(f'/protocols/folders/{folder.id}/delete', follow_redirects=False)
    assert res_del.status_code == 302
    db.session.refresh(proto)
    assert proto.folder_id is None


def test_start_from_template_as_upcoming(app, client):
    _enable_protocols_module()
    user = _create_user('tpl_up@example.com', 'TplUp', is_admin=True)
    _login(client, user)

    tpl = ProtocolTemplate(title='Wochenmeeting', visibility='public', created_by=user.id)
    db.session.add(tpl)
    db.session.commit()

    res = client.post(
        f'/protocols/templates/{tpl.id}/start',
        data={
            'title': 'Wochenmeeting KW49',
            'meeting_date': '2026-12-07',
            'start_time': '09:30',
            'visibility': 'public',
            'member_count': '0',
            'titles': ['TOP 1', 'TOP 2'],
            'action': 'upcoming',
        },
        follow_redirects=False,
    )
    assert res.status_code == 302
    proto = Protocol.query.filter_by(title='Wochenmeeting KW49').first()
    assert proto is not None
    assert proto.is_upcoming
    assert f'/protocols/{proto.id}/meta' in res.headers['Location']
    assert proto.calendar_event_id is not None
    cal_ev = db.session.get(CalendarEvent, proto.calendar_event_id)
    assert cal_ev is not None
    assert cal_ev.title == 'Meeting: Wochenmeeting KW49'

    # Saving planning from agenda closes back to protocols overview
    res_save_close = client.post(
        f'/protocols/{proto.id}/agenda',
        data={'action': 'save_close', 'titles': ['TOP 1', 'TOP 2'], 'item_ids': ['', '']},
        follow_redirects=False,
    )
    assert res_save_close.status_code == 302
    assert res_save_close.headers['Location'].endswith('/protocols/')


def test_protocol_editor_preserves_inline_images_and_width(app, client):
    _enable_protocols_module()
    user = _create_user('img_u@example.com', 'ImgU', is_admin=True)
    _login(client, user)

    proto = Protocol(
        title='Bilder-Meeting',
        meeting_date=date(2026, 12, 12),
        start_time=time(15, 0),
        status=PROTOCOL_STATUS_DRAFT,
        visibility='public',
        created_by=user.id,
    )
    db.session.add(proto)
    db.session.flush()
    item = ProtocolAgendaItem(protocol_id=proto.id, position=0, title='Skizze')
    db.session.add(item)
    db.session.commit()

    safe_img = '<p><img src="data:image/png;base64,iVBORw0KGgo=" width="320" onerror="alert(1)"></p>'
    unsafe_img = '<p><img src="data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg=="></p>'
    res = client.post(
        f'/protocols/{proto.id}/item/{item.id}/autosave',
        json={'title': 'Skizze', 'content_html': safe_img + unsafe_img},
    )
    assert res.status_code == 200
    db.session.refresh(item)
    assert 'data:image/png;base64,iVBORw0KGgo=' in item.content_html
    assert 'width="320"' in item.content_html
    assert 'onerror' not in item.content_html
    assert 'data:text/html' not in item.content_html
