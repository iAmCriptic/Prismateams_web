"""Tests für C1–C3: Upload-Virenscanner, Buchungs-Uploads, Kanban-Schutz & PDF-XML-Escaping."""
from __future__ import annotations

import io
import zipfile
from unittest.mock import patch

from PIL import Image
from werkzeug.datastructures import FileStorage

from app import db
from app.models.booking import BookingForm, BookingFormField, BookingRequest
from app.models.booking_personal import (
    BookingPersonalEntry,
    BookingPersonalEvent,
    BookingPersonalField,
)
from app.models.file import File, Folder
from app.models.kanban import KanbanAttachment, KanbanBoard, KanbanCard, KanbanList
from app.models.public_share import PublicShare
from app.models.user import User
from app.utils.booking_pdf_generator import generate_booking_request_pdf
from app.utils.pdf_generator import generate_booking_personal_pdf
from app.utils.upload_policy import is_allowed_booking_filename
from app.utils.upload_scanner import (
    EICAR_SIGNATURE,
    matches_safe_inline_magic,
    scan_uploaded_file,
)


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    img = Image.new('RGB', (16, 16), color=(10, 120, 200))
    img.save(buf, format='PNG')
    return buf.getvalue()


def _make_zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_user(email='admin@example.com', is_admin=True):
    user = User(
        email=email,
        first_name='Test',
        last_name='User',
        is_admin=is_admin,
        is_active=True,
        is_email_confirmed=True,
        has_full_access=True,
    )
    user.set_password('SecurePassword123!')
    db.session.add(user)
    db.session.flush()
    return user


def _login_client(client, email='admin@example.com'):
    resp = client.post(
        '/login',
        data={'email': email, 'password': 'SecurePassword123!'},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302)


# --- Upload-Scanner & Policy Unit-Tests ---


def test_booking_upload_policy_allows_office_pdf_image_audio_video():
    for ok_name in (
        'vertrag.pdf', 'liste.xlsx', 'info.docx', 'slides.pptx',
        'bild.png', 'foto.JPG', 'banner.webp',
        'song.mp3', 'sound.wav', 'clip.mp4', 'video.mov',
    ):
        assert is_allowed_booking_filename(ok_name), ok_name

    for bad_name in (
        'malware.exe', 'script.bat', 'run.ps1', 'page.html',
        'vector.svg', 'archive.zip', 'shell.sh', 'noext',
    ):
        assert not is_allowed_booking_filename(bad_name), bad_name

    assert is_allowed_booking_filename('foto.png', image_only=True)
    assert not is_allowed_booking_filename('dok.pdf', image_only=True)


def test_upload_scanner_detects_eicar_and_zip_slip(app):
    eicar_fs = FileStorage(stream=io.BytesIO(EICAR_SIGNATURE), filename='test.txt')
    res = scan_uploaded_file(eicar_fs, 'test.txt', strict_content_match=False)
    assert not res.clean
    assert res.threat == 'EICAR-Test-Signature'
    assert eicar_fs.stream.tell() == 0

    slip_zip = _make_zip_bytes({'../evil.txt': b'oops'})
    zip_fs = FileStorage(stream=io.BytesIO(slip_zip), filename='bundle.zip')
    res_zip = scan_uploaded_file(zip_fs, 'bundle.zip', strict_content_match=False)
    assert not res_zip.clean
    assert res_zip.threat == 'ZIP_SLIP'


def test_upload_scanner_strict_magic_checks(app):
    fake_pdf = FileStorage(stream=io.BytesIO(b'MZ\x90\x00fake-pe'), filename='invoice.pdf')
    res = scan_uploaded_file(fake_pdf, 'invoice.pdf', strict_content_match=True)
    assert not res.clean
    assert res.threat == 'DISGUISED_EXECUTABLE'

    html_as_pdf = FileStorage(stream=io.BytesIO(b'<html><script>alert(1)</script></html>'), filename='doc.pdf')
    res_html = scan_uploaded_file(html_as_pdf, 'doc.pdf', strict_content_match=True)
    assert not res_html.clean
    assert res_html.threat == 'DISGUISED_ACTIVE_CONTENT'

    real_pdf = FileStorage(stream=io.BytesIO(b'%PDF-1.7\n1 0 obj\n<<>>\nendobj\n'), filename='ok.pdf')
    assert scan_uploaded_file(real_pdf, 'ok.pdf', strict_content_match=True).clean

    real_png = FileStorage(stream=io.BytesIO(_make_png_bytes()), filename='pic.png')
    assert scan_uploaded_file(real_png, 'pic.png', strict_content_match=True, require_image=True).clean

    fake_png = FileStorage(stream=io.BytesIO(b'not a real png'), filename='pic.png')
    assert not scan_uploaded_file(fake_png, 'pic.png', strict_content_match=True, require_image=True).clean


def test_upload_scanner_clamav_integration(app):
    class _FakeSocket:
        def __init__(self, reply: bytes):
            self._reply = reply
            self._sent = False

        def settimeout(self, _t):
            pass

        def sendall(self, _data):
            pass

        def recv(self, _n):
            if self._sent:
                return b''
            self._sent = True
            return self._reply

        def close(self):
            pass

    app.config['CLAMAV_HOST'] = '127.0.0.1'
    app.config['CLAMAV_PORT'] = 3310
    try:
        fs = FileStorage(stream=io.BytesIO(b'hello world'), filename='note.txt')
        with patch('socket.create_connection', return_value=_FakeSocket(b'stream: Win.Test.Malware FOUND\0')):
            res = scan_uploaded_file(fs, 'note.txt')
            assert not res.clean
            assert res.engine == 'clamav'
            assert 'Win.Test.Malware' in (res.threat or '')

        with patch('socket.create_connection', return_value=_FakeSocket(b'stream: OK\0')):
            res_ok = scan_uploaded_file(fs, 'note.txt')
            assert res_ok.clean
            assert res_ok.engine == 'clamav'
    finally:
        app.config['CLAMAV_HOST'] = ''


# --- C1: Buchungsformular & Briefkasten ---


def test_booking_public_form_blocks_disallowed_and_eicar_and_allows_valid(app, client, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = _make_user()
    form = BookingForm(title='Raumanfrage', is_active=True, created_by=user.id)
    db.session.add(form)
    db.session.flush()
    f_doc = BookingFormField(
        form_id=form.id,
        field_name='dokument',
        field_label='Dokument',
        field_type='file',
        field_order=1,
    )
    f_img = BookingFormField(
        form_id=form.id,
        field_name='foto',
        field_label='Foto',
        field_type='image',
        field_order=2,
    )
    db.session.add_all([f_doc, f_img])
    db.session.commit()

    # 1. .exe wird abgelehnt und erzeugt keine Buchung
    resp = client.post(
        f'/booking/form/{form.id}',
        data={
            'applicant_name': 'Max Mustermann',
            'event_name': 'Testevent',
            'email': 'max@example.com',
            f'field_{f_doc.id}': (io.BytesIO(b'MZ\x90\x00evil'), 'evil.exe'),
        },
        content_type='multipart/form-data',
    )
    assert resp.status_code == 200
    assert BookingRequest.query.count() == 0

    # 2. EICAR in .pdf wird vom Virenscanner abgelehnt
    resp_eicar = client.post(
        f'/booking/form/{form.id}',
        data={
            'applicant_name': 'Max Mustermann',
            'event_name': 'Testevent',
            'email': 'max@example.com',
            f'field_{f_doc.id}': (io.BytesIO(b'%PDF-1.4\n' + EICAR_SIGNATURE), 'infected.pdf'),
        },
        content_type='multipart/form-data',
    )
    assert resp_eicar.status_code == 200
    assert BookingRequest.query.count() == 0

    # 3. Gültiges PDF + gültiges PNG werden akzeptiert
    resp_ok = client.post(
        f'/booking/form/{form.id}',
        data={
            'applicant_name': 'Max Mustermann',
            'event_name': 'Testevent',
            'email': 'max@example.com',
            f'field_{f_doc.id}': (io.BytesIO(b'%PDF-1.7\n%ok'), 'rider.pdf'),
            f'field_{f_img.id}': (io.BytesIO(_make_png_bytes()), 'logo.png'),
        },
        content_type='multipart/form-data',
    )
    assert resp_ok.status_code == 302
    assert BookingRequest.query.count() == 1


def test_booking_mailbox_upload_restricts_types_and_scans(app, client, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = _make_user()
    folder = Folder(name='Veranstaltung', created_by=user.id)
    db.session.add(folder)
    db.session.flush()
    form = BookingForm(title='Event', is_active=True, enable_mailbox=True, created_by=user.id)
    db.session.add(form)
    db.session.flush()
    req = BookingRequest(
        form_id=form.id,
        event_name='Konzert',
        applicant_name='Anna',
        email='anna@example.com',
        token='mailbox-test-token-123',
        folder_id=folder.id,
    )
    db.session.add(req)
    db.session.commit()

    # Unzulässige .exe + infizierte .pdf werden blockiert
    client.post(
        f'/booking/mailbox/{req.token}',
        data={'file': (io.BytesIO(b'MZ\x90\x00'), 'trojan.exe')},
        content_type='multipart/form-data',
    )
    client.post(
        f'/booking/mailbox/{req.token}',
        data={'file': (io.BytesIO(b'%PDF-1.4\n' + EICAR_SIGNATURE), 'virus.pdf')},
        content_type='multipart/form-data',
    )
    assert File.query.filter_by(folder_id=folder.id).count() == 0

    # Gültige PDF-Datei wird akzeptiert
    client.post(
        f'/booking/mailbox/{req.token}',
        data={'file': (io.BytesIO(b'%PDF-1.7\n%clean'), 'programm.pdf')},
        content_type='multipart/form-data',
    )
    assert File.query.filter_by(folder_id=folder.id).count() == 1


# --- C2: Kanban (jeder Dateityp erlaubt, aber gescannt & sicher ausgeliefert) ---


def test_kanban_share_upload_allows_arbitrary_clean_type_but_blocks_eicar_and_spoofed_preview(app, client, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = _make_user()
    board = KanbanBoard(title='Projekt', created_by=user.id)
    db.session.add(board)
    db.session.flush()
    klist = KanbanList(board_id=board.id, title='Todo', position=0)
    db.session.add(klist)
    db.session.flush()
    card = KanbanCard(list_id=klist.id, title='Aufgabe', position=0, created_by=user.id)
    db.session.add(card)
    db.session.flush()
    share = PublicShare(
        resource_type='kanban_board',
        resource_id=board.id,
        token='kanban-edit-token-xyz',
        mode='edit',
        enabled=True,
        created_by=user.id,
    )
    db.session.add(share)
    db.session.commit()

    # 1. Beliebige saubere Dateiendung (.custombin) bleibt in Kanban erlaubt
    resp_ok = client.post(
        f'/kanban/api/cards/{card.id}/attachments?share_token=kanban-edit-token-xyz',
        data={'file': (io.BytesIO(b'custom binary data 12345'), 'firmware.custombin')},
        content_type='multipart/form-data',
    )
    assert resp_ok.status_code == 201

    # 2. EICAR-infizierte Datei wird beim Upload abgelehnt
    resp_virus = client.post(
        f'/kanban/api/cards/{card.id}/attachments?share_token=kanban-edit-token-xyz',
        data={'file': (io.BytesIO(EICAR_SIGNATURE), 'bad.custombin')},
        content_type='multipart/form-data',
    )
    assert resp_virus.status_code == 400
    assert resp_virus.get_json().get('threat') == 'EICAR-Test-Signature'

    # 3. Getarntes HTML als .png: Upload möglich, aber Preview erzwingt Download (kein Inline-Render!)
    resp_spoof = client.post(
        f'/kanban/api/cards/{card.id}/attachments?share_token=kanban-edit-token-xyz',
        data={'file': (io.BytesIO(b'<html><script>alert(1)</script></html>'), 'spoof.png')},
        content_type='multipart/form-data',
    )
    assert resp_spoof.status_code == 201
    att_id = resp_spoof.get_json()['attachment']['id']
    att = db.session.get(KanbanAttachment, att_id)
    assert card.cover_attachment_id != att.id
    assert not matches_safe_inline_magic(att.storage_path, 'image/png')

    preview_resp = client.get(f'/kanban/share/kanban-edit-token-xyz/attachments/{att.id}/preview')
    assert preview_resp.status_code == 200
    assert 'attachment' in (preview_resp.headers.get('Content-Disposition') or '').lower()
    assert preview_resp.headers.get('X-Content-Type-Options') == 'nosniff'


# --- C3: ReportLab XML-Escaping in PDF-Generatoren ---


def test_booking_and_booking_personal_pdf_escape_xml_injection(app):
    user = _make_user()
    form = BookingForm(
        title='Formular <A & B>',
        pdf_application_text='Hallo {applicant_name}, Event: {event_name} <test> & Co.\nZeile 2',
        pdf_footer_text='Footer & {email}',
        is_active=True,
        created_by=user.id,
    )
    db.session.add(form)
    db.session.flush()
    req = BookingRequest(
        form_id=form.id,
        event_name='Rock & Roll <img src="/etc/passwd"/>',
        applicant_name='Max <script> & "Muster"',
        email='max+1&2@example.com',
        token='pdf-escape-token',
    )
    db.session.add(req)
    db.session.commit()

    pdf_buf = generate_booking_request_pdf(req)
    pdf_bytes = pdf_buf.getvalue()
    assert pdf_bytes.startswith(b'%PDF-')

    bp_event = BookingPersonalEvent(name='Festival <2026> & Friends', is_active=True)
    db.session.add(bp_event)
    db.session.flush()
    bp_field = BookingPersonalField(
        event_id=bp_event.id,
        field_key='project_name',
        label='Act & Name <1>',
        field_type='text',
        is_external=True,
    )
    db.session.add(bp_field)
    db.session.flush()
    bp_entry = BookingPersonalEntry(
        event_id=bp_event.id,
        name='DJ <a href="https://evil.example">Click</a> & Co',
    )
    bp_entry.set_custom_data({'project_name': 'DJ <img src="x"/> & <unclosed'})
    db.session.add(bp_entry)
    db.session.commit()

    bp_pdf = generate_booking_personal_pdf(bp_event, [bp_field], [bp_entry])
    assert bp_pdf.getvalue().startswith(b'%PDF-')


# --- H1: CSV- & Excel-Formel-Injektion (CWE-1236) ---


def test_h1_spreadsheet_formula_injection_sanitized_across_exports(app, client):
    from openpyxl import load_workbook
    from app.models.helpers import Helper, HelperArea, HelperAreaWish, HelperEvent
    from app.models.survey import Survey, SurveyAnswer, SurveyPage, SurveyQuestion, SurveyResponse
    from app.services.helpers_service import export_area_team_csv
    from app.utils.survey_analytics import export_responses_csv
    from app.utils.upload_policy import sanitize_spreadsheet_cell

    assert sanitize_spreadsheet_cell('=CMD()') == "'=CMD()"
    assert sanitize_spreadsheet_cell(' =SUM(A1)') == "' =SUM(A1)"
    assert sanitize_spreadsheet_cell('+1+1') == "'+1+1"
    assert sanitize_spreadsheet_cell('-1+1') == "'-1+1"
    assert sanitize_spreadsheet_cell('@SUM(1,1)') == "'@SUM(1,1)"
    assert sanitize_spreadsheet_cell('Normaler Text') == 'Normaler Text'

    user = _make_user()

    # 1. Surveys CSV
    survey = Survey(title='Umfrage', created_by=user.id)
    db.session.add(survey)
    db.session.flush()
    page = SurveyPage(survey_id=survey.id, title='Seite 1', page_order=0)
    db.session.add(page)
    db.session.flush()
    q = SurveyQuestion(page_id=page.id, label='=Label', question_type='text', question_order=0)
    db.session.add(q)
    db.session.flush()
    sresp = SurveyResponse(survey_id=survey.id, status='submitted', respondent_email='a@example.com')
    db.session.add(sresp)
    db.session.flush()
    db.session.add(SurveyAnswer(response_id=sresp.id, question_id=q.id, value_text='=HYPERLINK("http://evil")'))
    db.session.commit()

    csv_out = export_responses_csv(survey, [sresp])
    assert "'=Label" in csv_out
    assert "'=HYPERLINK" in csv_out

    # 2. Helpers CSV
    from app.models.helpers import HelperShift
    hevent = HelperEvent(name='Helferfest', is_active=True)
    db.session.add(hevent)
    db.session.flush()
    area = HelperArea(event_id=hevent.id, name='Bar', is_public_selectable=True)
    db.session.add(area)
    db.session.flush()
    helper = Helper(
        event_id=hevent.id,
        first_name='=EVIL()',
        last_name='Normal',
        email='h@example.com',
        allergies='+ALLERGY',
    )
    db.session.add(helper)
    db.session.flush()
    db.session.add(HelperShift(event_id=hevent.id, area_id=area.id, helper_id=helper.id, hours=4.0))
    db.session.commit()

    helper_csv = export_area_team_csv(hevent, area).decode('utf-8-sig')
    assert "'=EVIL()" in helper_csv
    assert "'+ALLERGY" in helper_csv

    # 3. Booking-Personal CSV & XLSX
    bp_event = BookingPersonalEvent(name='Export Event', is_active=True)
    db.session.add(bp_event)
    db.session.flush()
    bp_field = BookingPersonalField(
        event_id=bp_event.id,
        field_key='notes',
        label='Notiz',
        field_type='text',
        is_external=True,
    )
    db.session.add(bp_field)
    db.session.flush()
    bp_entry = BookingPersonalEntry(event_id=bp_event.id, name='Act')
    bp_entry.set_custom_data({'notes': '=1+1'})
    db.session.add(bp_entry)
    from app.models.settings import SystemSettings
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    db.session.add(SystemSettings(key='module_booking_personal_enabled', value='true'))
    db.session.commit()
    invalidate_system_settings_cache()
    _login_client(client, user.email)

    res_csv = client.get(f'/booking-personal/event/{bp_event.id}/export')
    assert res_csv.status_code == 200
    assert "'=1+1" in res_csv.data.decode('utf-8-sig')

    res_xlsx = client.get(f'/booking-personal/event/{bp_event.id}/export/xlsx')
    assert res_xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(res_xlsx.data))
    ws = wb.active
    assert ws.cell(row=2, column=1).value == "'=1+1"


# --- H2, H3, H4: Booking-Personal Mass-Assignment, Survey-Extensions & Inline-Auslieferung ---


def test_h2_h3_h4_booking_personal_apply_blocks_mass_assignment_and_unsafe_uploads(app, client, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = _make_user()
    event = BookingPersonalEvent(name='Festival 2026', is_active=True)
    db.session.add(event)
    db.session.flush()
    f_name = BookingPersonalField(
        event_id=event.id, field_key='project_name', label='Act', field_type='text', is_external=True,
    )
    f_img = BookingPersonalField(
        event_id=event.id, field_key='promo_pictures', label='Pressefoto', field_type='image_upload', is_external=True,
    )
    f_doc = BookingPersonalField(
        event_id=event.id, field_key='techrider', label='Rider', field_type='file_upload', is_external=True,
    )
    f_internal = BookingPersonalField(
        event_id=event.id, field_key='internal_gage', label='Interne Gage', field_type='currency', is_external=False,
    )
    db.session.add_all([f_name, f_img, f_doc, f_internal])
    token = event.get_apply_token()
    db.session.commit()

    # 1. image_upload lehnt PDF/ZIP ab (nur Bilder erlaubt)
    res_bad_img = client.post(
        f'/booking-personal/apply/{token}/submit',
        data={
            'project_name': 'Act 1',
            'promo_pictures': (io.BytesIO(b'%PDF-1.7\n%not-an-image'), 'doc.pdf'),
        },
        content_type='multipart/form-data',
    )
    assert res_bad_img.status_code == 302
    assert BookingPersonalEntry.query.filter_by(event_id=event.id).count() == 0

    # 2. EICAR in file_upload wird abgelehnt
    res_virus = client.post(
        f'/booking-personal/apply/{token}/submit',
        data={
            'project_name': 'Act 2',
            'techrider': (io.BytesIO(b'%PDF-1.4\n' + EICAR_SIGNATURE), 'rider.pdf'),
        },
        content_type='multipart/form-data',
    )
    assert res_virus.status_code == 302
    assert BookingPersonalEntry.query.filter_by(event_id=event.id).count() == 0

    # 3. Gültiger Submit: internes Feld 'internal_gage' und fremder Key 'secret_admin' dürfen nicht übernommen werden (H4)
    res_ok = client.post(
        f'/booking-personal/apply/{token}/submit',
        data={
            'project_name': 'Clean Act',
            'internal_gage': '99999',
            'secret_admin': 'injected',
            'promo_pictures': (io.BytesIO(_make_png_bytes()), 'band.png'),
            'techrider': (io.BytesIO(b'%PDF-1.7\n%ok'), 'rider.pdf'),
        },
        content_type='multipart/form-data',
    )
    assert res_ok.status_code == 302
    entry = BookingPersonalEntry.query.filter_by(event_id=event.id, name='Clean Act').first()
    assert entry is not None
    cdata = entry.get_custom_data()
    assert 'internal_gage' not in cdata
    assert 'secret_admin' not in cdata

    # 4. H3: /uploads/booking_personal/... liefert PDF als attachment mit nosniff aus
    from app.models.settings import SystemSettings
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    db.session.add(SystemSettings(key='module_booking_personal_enabled', value='true'))
    db.session.commit()
    invalidate_system_settings_cache()
    _login_client(client, user.email)
    pdf_url = cdata['techrider'][0]
    dl_resp = client.get(pdf_url)
    assert dl_resp.status_code == 200
    assert 'attachment' in (dl_resp.headers.get('Content-Disposition') or '').lower()
    assert dl_resp.headers.get('X-Content-Type-Options') == 'nosniff'


def test_h2_h3_survey_upload_sanitizes_extensions_scans_and_forces_attachment(app, client, tmp_path):
    from app.models.settings import SystemSettings
    from app.models.survey import Survey, SurveyAnswer, SurveyPage, SurveyQuestion
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = _make_user()
    db.session.add(SystemSettings(key='module_surveys_enabled', value='true'))
    survey = Survey(title='Upload-Umfrage', is_publicly_fillable=True, is_active=True, created_by=user.id)
    survey.ensure_public_token()
    db.session.add(survey)
    db.session.flush()
    page = SurveyPage(survey_id=survey.id, title='P1', page_order=0)
    db.session.add(page)
    db.session.flush()
    q = SurveyQuestion(page_id=page.id, label='Anhang', question_type='file_upload', question_order=0)
    q.set_config({'allowed_extensions': ['html', 'svg', 'pdf']})
    db.session.add(q)
    db.session.commit()
    invalidate_system_settings_cache()

    # 1. 'html' wird trotz Umfrage-Config blockiert (H3)
    res_html = client.post(
        f'/surveys/fill/{survey.public_token}/submit',
        data={f'q_{q.id}': (io.BytesIO(b'<script>alert(1)</script>'), 'xss.html')},
        content_type='multipart/form-data',
    )
    assert res_html.status_code == 302
    assert SurveyAnswer.query.count() == 0

    # 2. EICAR in .pdf wird abgelehnt (H2)
    res_virus = client.post(
        f'/surveys/fill/{survey.public_token}/submit',
        data={f'q_{q.id}': (io.BytesIO(b'%PDF-1.4\n' + EICAR_SIGNATURE), 'bad.pdf')},
        content_type='multipart/form-data',
    )
    assert res_virus.status_code == 302
    assert SurveyAnswer.query.count() == 0

    # 3. Gültiges PDF wird akzeptiert und als attachment ausgeliefert (H3)
    res_ok = client.post(
        f'/surveys/fill/{survey.public_token}/submit',
        data={f'q_{q.id}': (io.BytesIO(b'%PDF-1.7\n%clean'), 'beleg.pdf')},
        content_type='multipart/form-data',
    )
    assert res_ok.status_code == 302
    ans = SurveyAnswer.query.first()
    assert ans is not None and ans.file_path

    _login_client(client, user.email)
    fname = ans.file_path.split('/')[-1]
    dl = client.get(f'/surveys/{survey.id}/files/{ans.response_id}/{fname}')
    assert dl.status_code == 200
    assert 'attachment' in (dl.headers.get('Content-Disposition') or '').lower()
    assert dl.headers.get('X-Content-Type-Options') == 'nosniff'


def test_h2_profile_picture_and_files_share_scan_uploads(app):
    from app.utils.profile_pictures import validate_profile_picture_file

    bad_pic = FileStorage(stream=io.BytesIO(b'<svg onload="alert(1)"/>'), filename='avatar.png')
    assert validate_profile_picture_file(bad_pic) == 'type'

    ok_pic = FileStorage(stream=io.BytesIO(_make_png_bytes()), filename='avatar.png')
    assert validate_profile_picture_file(ok_pic) is None


# --- M1–M3: CSRF, Lockout, Room-Whitelist & Music-URL-Validierung ---


def test_m1_booking_personal_public_form_has_csrf_token_and_is_not_exempt(app, client):
    event = BookingPersonalEvent(name='CSRF Event', is_active=True)
    db.session.add(event)
    db.session.flush()
    entry = BookingPersonalEntry(event_id=event.id, name='Band')
    db.session.add(entry)
    db.session.commit()

    # In blueprint registration darf booking_personal.public_form_submit nicht mehr exempt sein
    from app import csrf
    assert 'booking_personal.public_form_submit' not in csrf._exempt_views

    res = client.get(f'/booking-personal/form/{entry.form_token}')
    assert res.status_code == 200
    assert b'name="csrf_token"' in res.data


def test_m2_shortlinks_and_excalidraw_lockout_after_failed_passwords(app, client):
    from werkzeug.security import generate_password_hash
    from app.models.excalidraw import ExcalidrawDrawing
    from app.models.shortlink import ShortLink
    from app.utils.share_auth_lockout import clear_share_auth_failures

    user = _make_user()
    link = ShortLink(
        slug='secret-m2',
        target_url='https://example.com',
        password_hash=generate_password_hash('TopSecret123!'),
        is_active=True,
        created_by=user.id,
    )
    drawing = ExcalidrawDrawing(
        name='Board',
        file_path='nonexistent.excalidraw',
        room_id='room-m2-1',
        room_key='key-m2-1',
        created_by=user.id,
    )
    db.session.add_all([link, drawing])
    db.session.flush()
    share = PublicShare(
        resource_type='excalidraw_drawing',
        resource_id=drawing.id,
        token='excali-m2-token',
        mode='view',
        password_hash=generate_password_hash('TopSecret123!'),
        enabled=True,
        created_by=user.id,
    )
    db.session.add(share)
    db.session.commit()

    try:
        for _ in range(6):
            r_sl = client.post('/fw-secret-m2', data={'password': 'wrong'})
            r_ex = client.post('/excalidraw/share/excali-m2-token', data={'password': 'wrong'})
        assert r_sl.status_code == 429
        assert r_ex.status_code == 429
    finally:
        clear_share_auth_failures('shortlink', 'secret-m2', ip='127.0.0.1')
        clear_share_auth_failures('excalidraw', 'excali-m2-token', ip='127.0.0.1')


def test_m3_booking_room_whitelist_and_music_url_sanitization(app, client):
    from app.models.booking import BookingRoom
    from app.models.music import MusicWish

    user = _make_user()
    room_ok = BookingRoom(name='Saal A', is_active=True)
    room_other = BookingRoom(name='Geheimraum', is_active=True)
    db.session.add_all([room_ok, room_other])
    db.session.flush()

    form = BookingForm(
        title='Raumanfrage',
        is_active=True,
        allow_room_selection=True,
        room_id=room_ok.id,
        created_by=user.id,
    )
    form.set_allowed_rooms([room_ok.id])
    db.session.add(form)
    db.session.commit()

    resp = client.post(
        f'/booking/form/{form.id}',
        data={
            'applicant_name': 'Tester',
            'event_name': 'Probe',
            'email': 't@example.com',
            'room_id': str(room_other.id),
        },
    )
    assert resp.status_code == 302
    req = BookingRequest.query.first()
    assert req is not None
    assert req.room_id == room_ok.id

    # Music wishlist: javascript:/private URLs werden verworfen
    mresp = client.post(
        '/music/wishlist',
        data={
            'provider': 'spotify',
            'track_id': 'trk-m3-1',
            'title': 'Song',
            'artist': 'Artist',
            'track_url': 'javascript:alert(1)',
            'image_url': 'http://127.0.0.1/evil.png',
        },
    )
    assert mresp.status_code == 200
    wish = MusicWish.query.filter_by(track_id='trk-m3-1').first()
    assert wish is not None
    assert wish.track_url == ''
    assert wish.image_url == ''


def test_booking_public_form_rejects_inactive_room_and_admin_rejects_svg_logo(app, client):
    import io
    from app.models.booking import BookingRoom

    admin = _make_user(email='svg_admin@example.com')
    admin.is_admin = True
    room_inactive = BookingRoom(name='Gesperrter Raum', is_active=False)
    db.session.add(room_inactive)
    db.session.flush()

    form = BookingForm(
        title='Offene Raumwahl',
        is_active=True,
        allow_room_selection=True,
        room_id=None,
        created_by=admin.id,
    )
    db.session.add(form)
    db.session.commit()

    # Inactive room_id must be ignored even when allowed_rooms is empty
    resp = client.post(
        f'/booking/form/{form.id}',
        data={
            'applicant_name': 'Tester',
            'event_name': 'Probe Inaktiv',
            'email': 't2@example.com',
            'room_id': str(room_inactive.id),
        },
    )
    assert resp.status_code == 302
    req = BookingRequest.query.filter_by(event_name='Probe Inaktiv').first()
    assert req is not None
    assert req.room_id is None

    # Admin secondary logo upload must reject SVG
    _login_client(client, email=admin.email)
    svg_resp = client.post(
        f'/settings/admin/booking-forms/{form.id}/secondary-logo/upload',
        data={'logo': (io.BytesIO(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'), 'xss.svg')},
        content_type='multipart/form-data',
        follow_redirects=False,
    )
    assert svg_resp.status_code == 302
    db.session.refresh(form)
    assert form.secondary_logo_path is None


def test_booking_download_file_enforces_token_or_module_access(app, client, tmp_path):
    import os
    from app.models.booking import BookingFormField, BookingRequestField

    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = _make_user(email='dl_user@example.com')
    form = BookingForm(title='Download Form', is_active=True, created_by=user.id)
    db.session.add(form)
    db.session.flush()

    field = BookingFormField(form_id=form.id, field_type='file', field_name='rider', field_label='Rider', field_order=1)
    db.session.add(field)
    db.session.flush()

    req = BookingRequest(
        form_id=form.id,
        event_name='Download Event',
        applicant_name='Alice',
        email='alice@example.com',
        token='valid-dl-token-123',
        status='pending',
    )
    db.session.add(req)
    db.session.flush()

    booking_dir = tmp_path / 'bookings' / str(req.id)
    booking_dir.mkdir(parents=True)
    file_path = booking_dir / 'rider.pdf'
    file_path.write_bytes(b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF')

    db.session.add(BookingRequestField(request_id=req.id, field_id=field.id, file_path=str(file_path)))
    db.session.commit()

    url = f'/booking/request/{req.id}/file/{field.id}'
    # Unauthenticated without token or with wrong token -> 403
    assert client.get(url).status_code == 403
    assert client.get(f'{url}?token=wrong-token').status_code == 403

    # Valid token -> 200 attachment with nosniff
    ok_token = client.get(f'{url}?token=valid-dl-token-123')
    assert ok_token.status_code == 200
    assert ok_token.headers.get('X-Content-Type-Options') == 'nosniff'
    assert 'attachment' in (ok_token.headers.get('Content-Disposition') or '')
    ok_token.close()

    # Authenticated module_booking user without token -> 200
    _login_client(client, email=user.email)
    ok_team = client.get(url)
    assert ok_team.status_code == 200
    ok_team.close()
