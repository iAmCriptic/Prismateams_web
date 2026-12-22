"""Tests ensuring disabled modules block all public, private, API, SSE, and upload routes."""

from __future__ import annotations

import io
import os
from datetime import datetime, timedelta

from app import db
from app.models.assessment import AssessmentRole, AssessmentUser
from app.models.booking import BookingForm, BookingFormField, BookingRequest
from app.models.booking_personal import BookingPersonalEntry, BookingPersonalEvent, BookingPersonalField
from app.models.calendar import Calendar, CalendarEvent, PublicCalendarFeed
from app.models.comment import Comment
from app.models.excalidraw import ExcalidrawDrawing
from app.models.file import File, Folder
from app.models.helpers import HelperEvent
from app.models.kanban import KanbanBoard, KanbanCard, KanbanList
from app.models.email import Mailbox
from app.models.protocol import Protocol
from app.models.public_share import PublicShare
from app.models.settings import SystemSettings
from app.models.shortlink import ShortLink
from app.models.survey import Survey, SurveyPage, SurveyQuestion
from app.models.user import User
from app.utils import canvas as canvas_mod
from app.utils import system_settings_cache as cache_mod
from app.utils.common import AVAILABLE_MODULES
from app.utils.module_guard import BLUEPRINT_MODULE_MAP


def _set_module(module_key: str, enabled: bool) -> None:
    val = 'true' if enabled else 'false'
    row = SystemSettings.query.filter_by(key=module_key).first()
    if row:
        row.value = val
    else:
        db.session.add(SystemSettings(key=module_key, value=val, description=f'Test {module_key}'))
    db.session.commit()
    cache_mod.invalidate_system_settings_cache(bump_remote=False)


def _create_admin(email: str = 'admin_lockdown@example.com') -> User:
    user = User(
        email=email,
        first_name='Admin',
        last_name='Lockdown',
        is_active=True,
        is_email_confirmed=True,
        has_full_access=True,
        is_admin=True,
    )
    user.set_password('SecretPass123!')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, email: str) -> None:
    resp = client.post(
        '/login',
        data={'email': email, 'password': 'SecretPass123!'},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def test_every_available_module_is_covered_by_blueprint_guard():
    mapped_modules = set(BLUEPRINT_MODULE_MAP.values())
    assert mapped_modules == set(AVAILABLE_MODULES)


def test_disabling_modules_via_settings_blocks_all_public_routes(app, client, tmp_path, monkeypatch):
    upload_dir = tmp_path / 'uploads'
    bp_dir = upload_dir / 'booking_personal' / '1'
    bp_dir.mkdir(parents=True)
    header_file = bp_dir / 'header.png'
    header_file.write_bytes(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR')
    monkeypatch.setitem(app.config, 'UPLOAD_FOLDER', str(upload_dir))

    with app.app_context():
        admin = _create_admin()

        # 1. Files share & dropbox
        folder = Folder(name='PubFolder', created_by=admin.id, space='public', is_dropbox=True, dropbox_token='dbx_tok_1')
        db.session.add(folder)
        db.session.flush()
        db.session.add(PublicShare(resource_type='folder', resource_id=folder.id, mode='edit', token='shr_tok_1', enabled=True, created_by=admin.id))
        db.session.add(PublicShare(resource_type='folder', resource_id=folder.id, mode='dropbox', token='dbx_tok_1', enabled=True, created_by=admin.id))

        # 2. Booking
        bform = BookingForm(title='Room Form', is_active=True, enable_mailbox=True, created_by=admin.id)
        db.session.add(bform)
        db.session.flush()
        breq = BookingRequest(
            form_id=bform.id,
            token='bk_tok_1',
            event_name='Party',
            applicant_name='Alice',
            email='alice@example.com',
            folder_id=folder.id,
        )
        db.session.add(breq)

        # 3. Booking Personal
        bp_event = BookingPersonalEvent(
            name='Festival',
            apply_token='bp_app_1',
            apply_enabled=True,
            header_image_path='/uploads/booking_personal/1/header.png',
            created_by=admin.id,
        )
        db.session.add(bp_event)
        db.session.flush()
        bp_entry = BookingPersonalEntry(event_id=bp_event.id, name='Band A', form_token='bp_frm_1', overview_token='bp_ov_1')
        db.session.add(bp_entry)

        # 4. Helpers
        hevent = HelperEvent(name='Helferfest', is_active=True, apply_token='hlp_tok_1', apply_enabled=True)
        db.session.add(hevent)

        # 5. Surveys
        survey = Survey(title='Public Survey', is_active=True, is_publicly_fillable=True, public_token='srv_tok_1', created_by=admin.id)
        db.session.add(survey)

        # 6. Excalidraw
        drawing = ExcalidrawDrawing(name='Draw1', file_path='draw1.excalidraw', room_id='room1', room_key='key1', created_by=admin.id)
        db.session.add(drawing)
        db.session.flush()
        db.session.add(PublicShare(resource_type='excalidraw', resource_id=drawing.id, mode='view', token='exc_tok_1', enabled=True, created_by=admin.id))

        # 7. Kanban
        kboard = KanbanBoard(title='Board1', created_by=admin.id, visibility='public')
        db.session.add(kboard)
        db.session.flush()
        db.session.add(PublicShare(resource_type='kanban_board', resource_id=kboard.id, mode='edit', token='kan_tok_1', enabled=True, created_by=admin.id))

        # 8. Protocols
        proto = Protocol(
            title='Upcoming Meeting',
            meeting_date=datetime.utcnow().date(),
            start_time=datetime.utcnow().time(),
            status='upcoming',
            public_agenda_enabled=True,
            public_agenda_token='prt_tok_1',
            created_by=admin.id,
        )
        db.session.add(proto)

        # 9. Shortlinks
        slink = ShortLink(slug='promo1', target_url='https://example.com', is_active=True, created_by=admin.id)
        db.session.add(slink)

        # 10. Calendar public iCal feed
        db.session.add(SystemSettings(key='calendar_export_enabled', value='true'))
        db.session.add(PublicCalendarFeed(name='Public ICS', token='ics_tok_1', created_by=admin.id))

        # 11. Canvas registration guard
        canvas_mod.set_hycanvas_registration_enabled(True)

        db.session.commit()
        bform_id = bform.id

        # Disable all tested modules
        for mod in (
            'module_files',
            'module_booking',
            'module_booking_personal',
            'module_helpers',
            'module_surveys',
            'module_excalidraw',
            'module_kanban',
            'module_protocols',
            'module_shortlinks',
            'module_music',
            'module_calendar',
            'module_inventory',
            'module_canvas',
            'module_assessment',
        ):
            _set_module(mod, False)

    public_404_urls = [
        '/files/share/shr_tok_1',
        '/files/share/shr_tok_1/download',
        '/files/dropbox/dbx_tok_1',
        '/booking/',
        f'/booking/form/{bform_id}',
        '/booking/view/bk_tok_1',
        '/booking/mailbox/bk_tok_1',
        '/booking-personal/form/bp_frm_1',
        '/booking-personal/overview/bp_ov_1',
        '/booking-personal/apply/bp_app_1',
        '/uploads/booking_personal/1/header.png',
        '/helfer/anmeldung',
        '/helfer/anmeldung/hlp_tok_1',
        '/surveys/fill/srv_tok_1',
        '/surveys/public/header/srv_tok_1',
        '/excalidraw/share/exc_tok_1',
        '/excalidraw/share/exc_tok_1/scene',
        '/excalidraw/share/exc_tok_1/download',
        '/kanban/share/kan_tok_1',
        '/protocols/public/prt_tok_1',
        '/fw-promo1',
        '/music/wishlist',
        '/calendar/feed/public/ics_tok_1.ics',
        '/inventory/public/product-images/any.png',
        '/canvas/avatar/invalid_tok',
        '/assessment/',
        '/assessment/home',
    ]

    # Verify as unauthenticated visitor
    for url in public_404_urls:
        resp = client.get(url, follow_redirects=False)
        assert resp.status_code == 404, f'Expected 404 for anonymous GET {url}, got {resp.status_code}'

    # Nginx auth_request guard must return 403 even if hycanvas_registration_enabled is True
    guard_resp = client.get('/canvas/hycanvas-register-guard')
    assert guard_resp.status_code == 403
    assert 'no-store' in (guard_resp.headers.get('Cache-Control') or '')

    # SSE & JSON endpoints return 403 JSON when module is disabled
    assert client.get('/sse/events/music').status_code == 403
    assert client.get('/assessment/api/session_data').status_code == 403
    assert client.get('/inventory/api/mobile/products').status_code == 403
    assert client.post('/files/onlyoffice-callback', json={}).status_code == 403

    # Even when logged in as full admin, public links stay 404 when the module is disabled
    _login(client, 'admin_lockdown@example.com')
    for url in [
        '/files/share/shr_tok_1',
        '/files/dropbox/dbx_tok_1',
        '/fw-promo1',
        '/surveys/fill/srv_tok_1',
        '/calendar/feed/public/ics_tok_1.ics',
    ]:
        resp = client.get(url, follow_redirects=False)
        assert resp.status_code == 404, f'Expected 404 for logged-in GET {url}, got {resp.status_code}'


def test_disabled_modules_block_all_file_uploads(app, client, tmp_path, monkeypatch):
    upload_root = tmp_path / 'uploads'
    upload_root.mkdir(parents=True)
    monkeypatch.setitem(app.config, 'UPLOAD_FOLDER', str(upload_root))

    with app.app_context():
        admin = _create_admin('upload_admin@example.com')

        folder = Folder(name='DropboxTarget', created_by=admin.id, space='public', is_dropbox=True, dropbox_token='up_dbx_1')
        db.session.add(folder)
        db.session.flush()
        file_item = File(
            name='doc.docx',
            original_name='doc.docx',
            file_path=str(upload_root / 'doc.docx'),
            file_size=4,
            mime_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            folder_id=folder.id,
            uploaded_by=admin.id,
        )
        db.session.add(file_item)
        db.session.add(PublicShare(resource_type='folder', resource_id=folder.id, mode='edit', token='up_shr_1', enabled=True, created_by=admin.id))
        db.session.add(PublicShare(resource_type='folder', resource_id=folder.id, mode='dropbox', token='up_dbx_1', enabled=True, created_by=admin.id))

        bform = BookingForm(title='Upload Form', is_active=True, enable_mailbox=True, created_by=admin.id)
        db.session.add(bform)
        db.session.flush()
        bfield = BookingFormField(form_id=bform.id, field_name='rider', field_label='rider', field_type='file', is_required=False, field_order=1)
        db.session.add(bfield)
        breq = BookingRequest(
            form_id=bform.id,
            token='up_bk_1',
            event_name='Concert',
            applicant_name='Bob',
            email='bob@example.com',
            folder_id=folder.id,
        )
        db.session.add(breq)

        bp_event = BookingPersonalEvent(
            name='UploadFest',
            apply_token='up_bp_app',
            apply_enabled=True,
            created_by=admin.id,
        )
        db.session.add(bp_event)
        db.session.flush()
        db.session.add(BookingPersonalField(
            event_id=bp_event.id,
            field_key='stageplan',
            label='Stageplan',
            field_type='file',
            is_external=True,
        ))
        bp_entry = BookingPersonalEntry(event_id=bp_event.id, name='DJ Test', form_token='up_bp_frm', overview_token='up_bp_ov')
        db.session.add(bp_entry)

        survey = Survey(title='Upload Survey', is_active=True, is_publicly_fillable=True, public_token='up_srv_1', created_by=admin.id)
        db.session.add(survey)
        db.session.flush()
        spage = SurveyPage(survey_id=survey.id, title='P1', page_order=0)
        db.session.add(spage)
        db.session.flush()
        sq = SurveyQuestion(page_id=spage.id, question_type='file', label='Upload CV', question_order=0)
        db.session.add(sq)

        kboard = KanbanBoard(title='UploadBoard', created_by=admin.id, visibility='public')
        db.session.add(kboard)
        db.session.flush()
        klist = KanbanList(board_id=kboard.id, title='Todo', position=0)
        db.session.add(klist)
        db.session.flush()
        kcard = KanbanCard(list_id=klist.id, title='Card 1', position=0, created_by=admin.id)
        db.session.add(kcard)
        db.session.add(PublicShare(resource_type='kanban_board', resource_id=kboard.id, mode='edit', token='up_kan_1', enabled=True, created_by=admin.id))

        mb = Mailbox(name='info', display_name='Info', mailbox_type='shared', is_active=True)
        db.session.add(mb)

        db.session.commit()
        file_id = file_item.id
        folder_id = folder.id
        bform_id = bform.id
        bfield_id = bfield.id
        sq_id = sq.id
        kcard_id = kcard.id
        mb_id = mb.id
        initial_file_count = File.query.count()

        for mod in (
            'module_files',
            'module_booking',
            'module_booking_personal',
            'module_surveys',
            'module_kanban',
            'module_assessment',
            'module_email',
        ):
            _set_module(mod, False)

    def _payload(field_name='file', filename='secret.txt', extra=None):
        data = dict(extra or {})
        data[field_name] = (io.BytesIO(b'evil upload content'), filename)
        return data

    # 1. Anonymous / token-based public uploads -> 404 or 403
    anon_uploads = [
        ('/files/dropbox/up_dbx_1/upload', _payload('file', 'drop.txt')),
        ('/files/share/up_shr_1/upload', _payload('file', 'share.txt')),
        (f'/files/share/up_shr_1/api/onlyoffice-save/{file_id}', _payload('file', 'doc.docx')),
        (f'/booking/form/{bform_id}', _payload(f'field_{bfield_id}', 'rider.pdf', {'customer_name': 'X', 'customer_email': 'x@y.de'})),
        ('/booking/mailbox/up_bk_1', _payload('file', 'mbx.pdf')),
        ('/booking-personal/form/up_bp_frm/submit', _payload('stageplan', 'plan.pdf')),
        ('/booking-personal/apply/up_bp_app/submit', _payload('stageplan', 'apply.pdf', {'act_name': 'NewAct'})),
        ('/surveys/fill/up_srv_1/submit', _payload(f'q_{sq_id}', 'cv.pdf')),
        (f'/kanban/api/cards/{kcard_id}/attachments?share=up_kan_1', _payload('file', 'att.txt')),
        ('/assessment/api/import/stands', _payload('file', 'stands.xlsx')),
    ]
    for url, form_data in anon_uploads:
        resp = client.post(url, data=form_data, content_type='multipart/form-data', follow_redirects=False)
        assert resp.status_code in (403, 404), f'Upload {url} was not blocked (got {resp.status_code})'

    # 2. Authenticated full-admin uploads on disabled modules -> 403
    _login(client, 'upload_admin@example.com')

    auth_uploads = [
        ('/files/upload', _payload('file', 'priv.txt', {'folder_id': str(folder_id)})),
        ('/files/dropbox/up_dbx_1/upload', _payload('file', 'drop2.txt')),
        ('/files/share/up_shr_1/upload', _payload('file', 'share2.txt')),
        (f'/kanban/api/cards/{kcard_id}/attachments', _payload('file', 'att2.txt')),
        ('/assessment/api/import/stands', _payload('file', 'stands2.xlsx')),
        (f'/settings/admin/mailboxes/{mb_id}/edit', _payload('logo', 'logo.png', {'display_name': 'Info'})),
    ]
    for url, form_data in auth_uploads:
        resp = client.post(url, data=form_data, content_type='multipart/form-data', follow_redirects=False)
        assert resp.status_code in (403, 404), f'Authenticated upload {url} was not blocked (got {resp.status_code})'

    # Verify zero files were added to DB or disk
    with app.app_context():
        assert File.query.count() == initial_file_count
    written_files = [
        os.path.join(root, f)
        for root, _dirs, files in os.walk(upload_root)
        for f in files
    ]
    assert written_files == [], f'Unexpected files written during disabled module uploads: {written_files}'

    # Meanwhile, system main-mailbox settings remain accessible even when module_email is disabled
    main_mb_resp = client.get('/settings/admin/main-mailbox', follow_redirects=False)
    assert main_mb_resp.status_code == 200


def test_assessment_login_and_existing_session_blocked_when_module_disabled(app, client):
    with app.app_context():
        _create_admin('setup_done_admin@example.com')
        db.session.add(SystemSettings(key='setup_completed', value='true'))
        role = AssessmentRole.query.filter_by(name='Bewerter').first()
        if not role:
            role = AssessmentRole(name='Bewerter')
            db.session.add(role)
            db.session.flush()
        ass_user = AssessmentUser(
            username='juror1',
            display_name='Juror One',
            is_active=True,
            must_change_password=False,
        )
        ass_user.set_password('JurorPass123!')
        ass_user.roles.append(role)
        db.session.add(ass_user)
        db.session.commit()
        _set_module('module_assessment', True)

    # Login works while module_assessment is enabled
    ok_login = client.post(
        '/login',
        data={'email': 'juror1', 'password': 'JurorPass123!'},
        follow_redirects=False,
    )
    assert ok_login.status_code == 302
    assert '/assessment/' in (ok_login.headers.get('Location') or '')
    assert client.get('/assessment/home').status_code == 200

    # Disable module_assessment: existing session is immediately invalidated & routes blocked
    with app.app_context():
        _set_module('module_assessment', False)

    assert client.get('/assessment/home', follow_redirects=False).status_code == 404
    assert client.get('/assessment/api/session_data', follow_redirects=False).status_code == 403

    # Re-login with AssessmentUser username is rejected when module_assessment is disabled
    bad_login = client.post(
        '/login',
        data={'email': 'juror1', 'password': 'JurorPass123!'},
        follow_redirects=False,
    )
    assert bad_login.status_code == 200
    assert '/assessment/' not in (bad_login.headers.get('Location') or '')


def test_cross_module_apis_comments_stats_and_ownership_respect_disabled_modules(app, client):
    with app.app_context():
        admin = _create_admin('cross_admin@example.com')

        folder = Folder(name='Shared', created_by=admin.id, space='public')
        db.session.add(folder)
        db.session.flush()
        f_obj = File(
            name='notes.txt',
            original_name='notes.txt',
            file_path='notes.txt',
            file_size=10,
            mime_type='text/plain',
            folder_id=folder.id,
            uploaded_by=admin.id,
            is_current=True,
        )
        db.session.add(f_obj)
        db.session.flush()

        comment = Comment(content_type='file', content_id=f_obj.id, author_id=admin.id, content='Hello')
        db.session.add(comment)

        cal = Calendar(name='Main', calendar_type='public', owner_id=admin.id)
        db.session.add(cal)
        db.session.flush()
        db.session.add(CalendarEvent(
            title='Future Event',
            start_time=datetime.utcnow() + timedelta(days=2),
            end_time=datetime.utcnow() + timedelta(days=2, hours=1),
            created_by=admin.id,
            calendar_id=cal.id,
        ))

        from app.utils.account_deletion import get_or_create_deleted_user
        sentinel = get_or_create_deleted_user()
        orphan_board = KanbanBoard(title='OrphanBoard', created_by=sentinel.id, visibility='public')
        db.session.add(orphan_board)

        db.session.commit()
        comment_id = comment.id
        f_id = f_obj.id
        orphan_board_id = orphan_board.id

    _login(client, 'cross_admin@example.com')

    with app.app_context():
        _set_module('module_files', False)
        _set_module('module_excalidraw', False)
        _set_module('module_email', False)
        _set_module('module_calendar', False)
        _set_module('module_kanban', False)

    # Comments GET, POST, PUT, DELETE on a file are all blocked when module_files is disabled
    assert client.get(f'/api/comments/file/{f_id}').status_code == 403
    assert client.post(f'/api/comments/file/{f_id}', json={'content': 'New'}).status_code == 403
    assert client.put(f'/api/comments/{comment_id}', json={'content': 'Edited'}).status_code == 403
    assert client.delete(f'/api/comments/{comment_id}').status_code == 403

    # Email unread-count & Calendar APIs are blocked; dashboard stats zero out disabled modules
    assert client.get('/api/email/unread-count').status_code == 403
    assert client.get('/api/events').status_code == 403
    assert client.get('/api/calendar/upcoming-count').status_code == 403
    assert client.get('/api/files').status_code == 403
    stats = client.get('/api/dashboard/stats').get_json()
    assert stats['upcoming_events'] == 0
    assert stats['total_files'] == 0
    assert stats['unread_emails'] == 0

    # Windows resolve-path is blocked when both files and excalidraw are disabled
    assert client.get('/api/windows/resolve-path?path=/Shared/notes.txt').status_code == 403

    # Ownership claiming blocks disabled module resources even for full admins
    from app.utils.ownership_claim import claim_resource_ownership, list_claimable_resources_for_user
    with app.app_context():
        adm = User.query.filter_by(email='cross_admin@example.com').first()
        claimable = list_claimable_resources_for_user(adm)
        assert not any(item['resource_type'] == 'kanban_board' for item in claimable)
        ok, code, _ = claim_resource_ownership(adm, 'kanban_board', orphan_board_id)
        assert ok is False
        assert code == 'forbidden'


def test_disabling_all_27_modules_via_settings_admin_ui_locks_every_module_and_webdav(app, client):
    with app.app_context():
        _create_admin('ui_toggle_admin@example.com')
        db.session.add(SystemSettings(key='files_webdav_enabled', value='true'))
        db.session.commit()

    _login(client, 'ui_toggle_admin@example.com')

    # Save /settings/admin/modules with ALL modules unchecked (disabled)
    save_resp = client.post(
        '/settings/admin/modules',
        data={
            'modules_allow_private': 'on',
            'modules_allow_team': 'on',
            'modules_allow_public': 'on',
        },
        headers={'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
    )
    assert save_resp.status_code == 200
    assert save_resp.get_json()['ok'] is True

    # WebDAV WSGI mount must return 404 when module_files is disabled
    dav_resp = client.open('/webdav/', method='OPTIONS')
    assert dav_resp.status_code == 404

    # Every single module's primary route must redirect to dashboard (302) or return 403/404, never 200
    module_entry_urls = [
        '/chat/',
        '/files/',
        '/calendar/',
        '/events/',
        '/email/',
        '/contacts/',
        '/credentials/',
        '/manuals/',
        '/inventory/',
        '/wiki/',
        '/booking/admin',
        '/music/',
        '/media-downloader/',
        '/file-converter/',
        '/assessment/home',
        '/shortlinks',
        '/kanban/',
        '/excalidraw/',
        '/canvas/',
        '/surveys/',
        '/protocols/',
        '/meetings/',
        '/duty-roster/',
        '/booking-personal/',
        '/helfer/',
        '/todos/',
        '/keys/',
        '/ai-assistant/status',
    ]
    assert len(module_entry_urls) == len(AVAILABLE_MODULES)
    for url in module_entry_urls:
        resp = client.get(url, follow_redirects=False)
        assert resp.status_code in (302, 403, 404), f'{url} stayed accessible ({resp.status_code}) after disabling all modules!'
        if resp.status_code == 302:
            loc = resp.headers.get('Location') or ''
            assert not loc.startswith(url.rstrip('/')), f'{url} redirected into itself ({loc})'

