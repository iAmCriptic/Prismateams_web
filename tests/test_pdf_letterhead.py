from __future__ import annotations

import io
import os

from PIL import Image as PILImage
from pypdf import PdfReader
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph

from app import db
from app.models.settings import SystemSettings
from app.models.user import User
from app.utils.pdf_generator import build_standard_header, build_standard_pdf
from app.utils.pdf_letterhead import (
    get_letterhead_config,
    is_pdf_letterhead_enabled,
    letterhead_setting_key,
    should_render_pdf_letterhead,
)
from app.utils.system_settings_cache import invalidate_system_settings_cache


def _create_admin() -> User:
    admin = User(
        email='admin_letterhead@example.com',
        first_name='Admin',
        last_name='Letterhead',
        is_active=True,
        is_email_confirmed=True,
        is_admin=True,
        has_full_access=True,
    )
    admin.set_password('SecretPass123!')
    db.session.add(admin)
    db.session.commit()
    return admin


def _login_admin(client, admin: User) -> None:
    resp = client.post(
        '/login',
        data={'email': admin.email, 'password': 'SecretPass123!'},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)


def _make_png_bytes(width: int = 400, height: int = 120) -> bytes:
    img = PILImage.new('RGB', (width, height), color=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def test_letterhead_editor_upload_and_preview_pdf(app, client, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    admin = _create_admin()
    _login_admin(client, admin)

    page = client.get('/settings/admin/letterhead')
    assert page.status_code == 200
    assert 'DIN 5008' in page.get_data(as_text=True)

    png_bytes = _make_png_bytes()
    resp = client.post(
        '/settings/admin/letterhead',
        data={
            'letterhead_mode': 'editor',
            'logo_position': 'right',
            'logo_width_mm': '60',
            'text_align': 'right',
            'headline': 'Anerkannter Träger der freien Jugendhilfe',
            'body_text': 'An der Wuhlheide 256\n12555 Berlin\nwww.alleins.de',
            'sender_line': 'all eins e.V. · An der Wuhlheide 256 · 12555 Berlin',
            'letterhead_logo': (io.BytesIO(png_bytes), 'logo.png'),
        },
        content_type='multipart/form-data',
        headers={'Accept': 'application/json'},
    )
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload['ok'] is True
    assert payload['full_reload'] is True

    cfg = get_letterhead_config()
    assert cfg['mode'] == 'editor'
    assert cfg['logo_filename'].startswith('portal_letterhead_logo_')
    assert cfg['headline'] == 'Anerkannter Träger der freien Jugendhilfe'

    preview_pdf = client.get('/settings/admin/letterhead/preview-pdf')
    assert preview_pdf.status_code == 200
    assert preview_pdf.mimetype == 'application/pdf'
    reader = PdfReader(io.BytesIO(preview_pdf.data))
    assert len(reader.pages) == 2
    assert len(reader.pages[0].images) >= 1
    assert len(reader.pages[1].images) == 0


def test_letterhead_image_mode_and_module_toggle(app, client, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    admin = _create_admin()
    _login_admin(client, admin)

    png_bytes = _make_png_bytes()
    resp = client.post(
        '/settings/admin/letterhead',
        data={
            'letterhead_mode': 'image',
            'portal_letterhead': (io.BytesIO(png_bytes), 'briefkopf.png'),
        },
        content_type='multipart/form-data',
        headers={'Accept': 'application/json'},
    )
    assert resp.status_code == 200
    assert resp.get_json()['ok'] is True

    row = SystemSettings.query.filter_by(key='portal_letterhead').first()
    assert row is not None and row.value.startswith('portal_letterhead_')

    # Initially disabled for module_protocols
    assert is_pdf_letterhead_enabled('module_protocols') is False
    assert should_render_pdf_letterhead('module_protocols') is False

    # Enable in module settings
    mod_resp = client.post(
        '/settings/admin/modules',
        data={
            'module_protocols': 'on',
            letterhead_setting_key('module_protocols'): 'on',
        },
        headers={'Accept': 'application/json'},
    )
    assert mod_resp.status_code == 200
    assert mod_resp.get_json()['ok'] is True
    assert is_pdf_letterhead_enabled('module_protocols') is True
    assert should_render_pdf_letterhead('module_protocols') is True

    # 2-page PDF: page 1 has letterhead image, page 2 does not
    styles = getSampleStyleSheet()
    story = [
        build_standard_header('Test Protokoll', subtitle='Seite 1', module_key='module_protocols'),
        Paragraph('Inhalt Seite 1', styles['Normal']),
        PageBreak(),
        Paragraph('Inhalt Seite 2', styles['Normal']),
    ]
    pdf_buf = build_standard_pdf(story, module_key='module_protocols')
    reader = PdfReader(pdf_buf)
    assert len(reader.pages) == 2
    assert len(reader.pages[0].images) >= 1
    assert len(reader.pages[1].images) == 0


def test_per_module_settings_pages_and_toggle_endpoint(app, client):
    admin = _create_admin()
    _login_admin(client, admin)

    # Protocols module settings page exists and shows letterhead toggle
    proto_page = client.get('/settings/admin/module-pdf/module_protocols')
    assert proto_page.status_code == 200
    assert 'lh_toggle_module_protocols' in proto_page.get_data(as_text=True)

    # Toggle via universal per-module endpoint
    resp = client.post(
        '/settings/admin/pdf-letterhead-toggle/module_inventory',
        data={letterhead_setting_key('module_inventory'): 'on'},
        headers={'Accept': 'application/json'},
    )
    assert resp.status_code == 200
    assert resp.get_json()['ok'] is True
    assert is_pdf_letterhead_enabled('module_inventory') is True

    # Disable again
    resp_off = client.post(
        '/settings/admin/pdf-letterhead-toggle/module_inventory',
        data={},
        headers={'Accept': 'application/json'},
    )
    assert resp_off.status_code == 200
    assert is_pdf_letterhead_enabled('module_inventory') is False


def test_assessment_own_settings_controls_letterhead(app, client):
    admin = _create_admin()
    _login_admin(client, admin)

    # No extra settings page for assessment in /settings
    no_extra = client.get('/settings/admin/module-pdf/module_assessment')
    assert no_extra.status_code == 302

    # Assessment's own settings API returns and updates pdf_letterhead_enabled
    get_res = client.get('/assessment/api/admin_settings')
    assert get_res.status_code == 200
    assert get_res.get_json()['settings']['pdf_letterhead_enabled'] is False

    post_res = client.post(
        '/assessment/api/admin_settings',
        json={'pdf_letterhead_enabled': True},
    )
    assert post_res.status_code == 200
    assert post_res.get_json()['success'] is True
    assert is_pdf_letterhead_enabled('module_assessment') is True
