"""Tests for Key Management (Schlüsselverwaltung / module_keys)."""

import base64
from io import BytesIO

from PIL import Image

from app import db
from app.models import (
    KeyFolder,
    KeyHandover,
    KeyItem,
    KeyPerson,
    SystemSettings,
    User,
)
from app.models.key_management import (
    HANDOVER_TYPE_ISSUE,
    HANDOVER_TYPE_RETURN,
    KEY_STATUS_IN_VAULT,
    KEY_STATUS_ISSUED,
)
from app.utils.system_settings_cache import invalidate_system_settings_cache


def _tiny_png_data_url() -> str:
    img = Image.new('RGBA', (20, 10), (0, 0, 0, 255))
    buf = BytesIO()
    img.save(buf, format='PNG')
    b64 = base64.b64encode(buf.getvalue()).decode('ascii')
    return f'data:image/png;base64,{b64}'


def _create_user(email: str, phone: str = '+49 170 123456') -> User:
    u = User(
        email=email,
        first_name='Max',
        last_name='Mustermann',
        phone=phone,
        is_active=True,
        is_email_confirmed=True,
        has_full_access=True,
    )
    u.set_password('Secret123!@#')
    db.session.add(u)
    db.session.commit()
    return u


def _enable_keys_module():
    row = SystemSettings.query.filter_by(key='module_keys').first()
    if not row:
        db.session.add(SystemSettings(key='module_keys', value='true'))
    else:
        row.value = 'true'
    db.session.commit()
    invalidate_system_settings_cache()


def _login(client, email: str):
    return client.post(
        '/login',
        data={'email': email, 'password': 'Secret123!@#'},
        follow_redirects=True,
    )


def test_keys_nested_folders_and_unique_serial(client, app):
    with app.app_context():
        _enable_keys_module()
        u = _create_user('keys1@example.com')
        u_id = u.id

    _login(client, 'keys1@example.com')

    # Create parent and child folder
    resp = client.post(
        '/keys/folder/save',
        data={'name': 'Hauptgebäude', 'color': '#198754'},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        parent = KeyFolder.query.filter_by(name='Hauptgebäude').first()
        assert parent is not None
        parent_id = parent.id

    client.post(
        '/keys/folder/save',
        data={'name': 'Erdgeschoss', 'color': '#0d6efd', 'parent_id': str(parent_id)},
        follow_redirects=True,
    )
    with app.app_context():
        child = KeyFolder.query.filter_by(name='Erdgeschoss').first()
        assert child is not None
        assert child.full_path == 'Hauptgebäude / Erdgeschoss'
        child_id = child.id

    # Create key and verify duplicate serial is rejected
    client.post(
        '/keys/item/save',
        data={
            'serial_number': 'A12-04',
            'tag_number': 'T-01',
            'locking_authority': 'Haupteingang + Büro 1',
            'folder_id': str(child_id),
            'vault_location': 'Tresor 1',
        },
        follow_redirects=True,
    )
    dup_resp = client.post(
        '/keys/item/save',
        data={
            'serial_number': 'a12-04',
            'locking_authority': 'Doppelt',
            'folder_id': str(child_id),
        },
        follow_redirects=True,
    )
    assert dup_resp.status_code == 200
    with app.app_context():
        assert KeyItem.query.count() == 1
        assert KeyItem.query.first().created_by == u_id


def test_keys_handover_fes_pdf_and_partial_return(client, app, tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'instance_path', str(tmp_path))
    with app.app_context():
        _enable_keys_module()
        u = _create_user('keys2@example.com')
        k1 = KeyItem(
            serial_number='B01-01',
            locking_authority='Tor Nord',
            status=KEY_STATUS_IN_VAULT,
            created_by=u.id,
        )
        k2 = KeyItem(
            serial_number='B01-02',
            locking_authority='Vereinsheim',
            status=KEY_STATUS_IN_VAULT,
            created_by=u.id,
        )
        db.session.add_all([k1, k2])
        db.session.commit()
        k1_id, k2_id = k1.id, k2.id

    _login(client, 'keys2@example.com')
    sig = _tiny_png_data_url()

    # Issue both keys to external person with required phone + dual signatures
    resp = client.post(
        '/keys/handover/new?type=issue',
        data={
            'type': HANDOVER_TYPE_ISSUE,
            'person_mode': 'external',
            'ext_name': 'Erika Extern',
            'ext_phone': '+49 151 9876543',
            'ext_role': 'Platzwartin',
            'key_ids': [str(k1_id), str(k2_id)],
            'liability_accepted': 'on',
            'issuer_signature': sig,
            'recipient_signature': sig,
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        person = KeyPerson.query.filter_by(full_name='Erika Extern').first()
        assert person is not None
        assert person.phone == '+49 151 9876543'
        handover = KeyHandover.query.filter_by(person_id=person.id).first()
        assert handover is not None
        assert handover.pdf_filename is not None
        assert handover.fes_cert_serial is not None
        assert KeyItem.query.get(k1_id).status == KEY_STATUS_ISSUED
        assert KeyItem.query.get(k2_id).status == KEY_STATUS_ISSUED
        person_id = person.id
        handover_id = handover.id

    # Verify FES-signed PDF is downloadable from person's handover and fits on 1 page
    pdf_resp = client.get(f'/keys/handovers/{handover_id}/pdf')
    assert pdf_resp.status_code == 200
    assert pdf_resp.data.startswith(b'%PDF-')
    assert b'Verified by' in pdf_resp.data

    from pypdf import PdfReader as PyPdfReader
    from pyhanko.pdf_utils.reader import PdfFileReader

    assert len(PyPdfReader(BytesIO(pdf_resp.data)).pages) == 1

    pdf_reader = PdfFileReader(BytesIO(pdf_resp.data))
    sig_fields = [
        f.get_object()
        for f in pdf_reader.root['/AcroForm']['/Fields']
        if f.get_object().get('/T') == 'Key_FES_Signature'
    ]
    assert len(sig_fields) == 1
    rect = [float(x) for x in sig_fields[0]['/Rect']]
    # Stamp must stay above the standard footer line (~44 pt)
    assert rect[1] >= 48

    # Simulate mismatched dguv_org.pfx on disk -> partial return still succeeds by regenerating cert
    import os
    from app.utils.dguv_signing import pfx_path
    with app.app_context():
        with open(pfx_path(), 'wb') as fh:
            fh.write(b'corrupted-or-mismatched-pfx')

    # Partial return: return only k1
    ret_resp = client.post(
        '/keys/handover/new?type=return',
        data={
            'type': HANDOVER_TYPE_RETURN,
            'person_mode': 'existing',
            'person_id': str(person_id),
            'key_ids': [str(k1_id)],
            'liability_accepted': 'on',
            'issuer_signature': sig,
            'recipient_signature': sig,
        },
        follow_redirects=True,
    )
    assert ret_resp.status_code == 200

    with app.app_context():
        assert KeyItem.query.get(k1_id).status == KEY_STATUS_IN_VAULT
        assert KeyItem.query.get(k1_id).current_holder_id is None
        assert KeyItem.query.get(k2_id).status == KEY_STATUS_ISSUED
        assert KeyItem.query.get(k2_id).current_holder_id == person_id
        assert KeyHandover.query.filter_by(person_id=person_id).count() == 2
        return_handover = KeyHandover.query.filter_by(
            person_id=person_id,
            handover_type=HANDOVER_TYPE_RETURN,
        ).first()
        assert return_handover is not None
        return_handover_id = return_handover.id

    ret_pdf_resp = client.get(f'/keys/handovers/{return_handover_id}/pdf')
    assert ret_pdf_resp.status_code == 200
    from pypdf import PdfReader as PyPdfReader
    ret_text = '\n'.join(p.extract_text() or '' for p in PyPdfReader(BytesIO(ret_pdf_resp.data)).pages)
    assert 'Rückgabebestätigung' in ret_text
    assert 'Zurückgegebene Schlüssel' in ret_text
    assert 'Weitergabe an Dritte untersagt' not in ret_text

    # Inventory check on remaining issued key
    inv_resp = client.post(
        f'/keys/item/{k2_id}/status',
        data={'action': 'mark_inventory'},
        follow_redirects=True,
    )
    assert inv_resp.status_code == 200
    with app.app_context():
        assert KeyItem.query.get(k2_id).last_inventory_at is not None


def test_keys_module_in_navbar_and_dashboard_with_distinct_icon(app, client):
    from app.utils.navigation import (
        MOBILE_NAV_SLOT_KEYS,
        NAV_LINK_REGISTRY,
        get_dashboard_modules,
        get_desktop_nav_modules,
    )

    assert 'keys' in MOBILE_NAV_SLOT_KEYS
    assert NAV_LINK_REGISTRY['keys']['icon'] == 'bi-building-lock'
    assert NAV_LINK_REGISTRY['keys']['icon'] != NAV_LINK_REGISTRY['credentials']['icon']

    with app.test_request_context():
        user = _create_user('keys_nav@example.com')
        db.session.commit()
        nav_modules = {m['key']: m for m in get_desktop_nav_modules(user)}
        dash_modules = {m['key']: m for m in get_dashboard_modules(user)}

        assert 'keys' in nav_modules
        assert nav_modules['keys']['icon'] == 'bi-building-lock'
        assert 'keys' in dash_modules
        assert dash_modules['keys']['icon'] == 'bi-building-lock'

    client.post('/login', data={'email': 'keys_nav@example.com', 'password': 'Secret123!@#'}, follow_redirects=True)
    resp = client.get('/', follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'href="/keys/"' in html
    assert 'bi-building-lock' in html


def test_keys_item_dedicated_page_new_fields_and_styleguide_directory(app, client):
    with app.app_context():
        _create_user('keys_form@example.com')
        db.session.commit()

    _login(client, 'keys_form@example.com')

    # Dedicated create page has locking_system_number, serial_number, type_number, new_folder_name, no status select
    new_resp = client.get('/keys/item/new')
    assert new_resp.status_code == 200
    new_html = new_resp.get_data(as_text=True)
    assert 'name="locking_system_number"' in new_html
    assert 'name="serial_number"' in new_html
    assert 'name="type_number"' in new_html
    assert 'name="new_folder_name"' in new_html
    assert 'name="status"' not in new_html

    # Save new key + inline folder creation -> defaults to in_vault
    save_resp = client.post(
        '/keys/item/save',
        data={
            'locking_system_number': 'KP200146',
            'serial_number': '38',
            'type_number': 'GHS',
            'locking_authority': 'General',
            'tag_number': 'T-038',
            'vault_location': 'Tresor Fach 1',
            'new_folder_name': 'Vereinsheim',
            'description': 'Hauptschlüssel',
        },
        follow_redirects=False,
    )
    assert save_resp.status_code == 302

    with app.app_context():
        item = KeyItem.query.filter_by(serial_number='38').first()
        assert item is not None
        assert item.locking_system_number == 'KP200146'
        assert item.type_number == 'GHS'
        assert item.status == KEY_STATUS_IN_VAULT
        assert item.folder is not None
        assert item.folder.name == 'Vereinsheim'
        item_id = item.id

    # Edit page shows status select and prefilled fields
    edit_resp = client.get(f'/keys/item/{item_id}/edit')
    assert edit_resp.status_code == 200
    edit_html = edit_resp.get_data(as_text=True)
    assert 'KP200146' in edit_html
    assert 'name="status"' in edit_html

    # Directory follows styleguide: list/grid toggle, hover actions, 3-dot menu, no modal
    dir_resp = client.get('/keys/directory')
    assert dir_resp.status_code == 200
    dir_html = dir_resp.get_data(as_text=True)
    assert 'mod-view-toggle' in dir_html
    assert 'mod-list-hover-actions' in dir_html
    assert 'mod-grid-hover-actions' in dir_html
    assert 'bi-three-dots-vertical' in dir_html
    assert 'keysDirectoryFilterBtn' in dir_html
    assert 'data-mod-pill-select' in dir_html
    assert 'inventory_pill_select.js' in dir_html
    assert 'dropdown-menu mod-dropdown-menu' in dir_html
    assert 'keysItemModal' not in dir_html

    # Persons overview (/keys/) also has filter menu, list/grid toggle, hover actions, 3-dot menu
    client.post(
        '/keys/person/save',
        data={'full_name': 'Lisa Muster', 'phone': '+49 170 111222'},
        follow_redirects=True,
    )
    persons_resp = client.get('/keys/')
    assert persons_resp.status_code == 200
    persons_html = persons_resp.get_data(as_text=True)
    assert 'keysPersonsFilterBtn' in persons_html
    assert 'mod-view-toggle' in persons_html
    assert 'mod-list-hover-actions' in persons_html
    assert 'mod-grid-hover-actions' in persons_html
    assert 'bi-three-dots-vertical' in persons_html

    # Delete unissued key works
    del_resp = client.post(f'/keys/item/{item_id}/delete', follow_redirects=False)
    assert del_resp.status_code == 302
    with app.app_context():
        assert db.session.get(KeyItem, item_id) is None


def test_keys_admin_configurable_liability_notices(app, client, tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(app, 'instance_path', str(tmp_path))
    with app.app_context():
        admin = _create_user('keys_admin@example.com')
        admin.is_admin = True
        db.session.add(SystemSettings(key='pdf_letterhead_module_keys', value='true'))
        db.session.add(
            SystemSettings(
                key='portal_letterhead_config',
                value=json.dumps({
                    'mode': 'editor',
                    'headline': 'all eins e.V.',
                    'body_text': 'An der Wuhlheide 256\n12555 Berlin\nTel: 030 / 61 79 52 70',
                }),
            )
        )
        invalidate_system_settings_cache()
        k = KeyItem(
            serial_number='C99-01',
            locking_system_number='KP200146',
            type_number='GHS',
            tag_number='T-99',
            vault_location='Fach 3',
            description='Hauptschluessel Technik',
            locking_authority='Technikraum',
            status=KEY_STATUS_IN_VAULT,
            created_by=admin.id,
        )
        db.session.add(k)
        db.session.commit()
        key_id = k.id

    _login(client, 'keys_admin@example.com')

    # Save custom liability and return notices in admin settings
    custom_notices = 'Eigene Regel: Schlüssel abends im Safe einschließen.\nKaution: 50 EUR bei Verlust.'
    custom_return_notices = 'Rückgabe-Check: Schlüssel unbeschädigt.\nTresor-Fach: Sofort eingelegt.'
    resp = client.post(
        '/settings/admin/keys-settings',
        data={
            'action': 'save',
            'liability_notices': custom_notices,
            'return_notices': custom_return_notices,
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert 'Eigene Regel' in resp.get_data(as_text=True)
    assert 'Rückgabe-Check' in resp.get_data(as_text=True)

    # Handover form displays the configured notices
    form_resp = client.get('/keys/handover/new?type=issue')
    assert form_resp.status_code == 200
    form_html = form_resp.get_data(as_text=True)
    assert 'Eigene Regel: Schlüssel abends im Safe einschließen.' in form_html
    assert 'Kaution: 50 EUR bei Verlust.' in form_html

    # Generated issue PDF contains the configured notices
    sig = _tiny_png_data_url()
    issue_resp = client.post(
        '/keys/handover/new?type=issue',
        data={
            'type': HANDOVER_TYPE_ISSUE,
            'person_mode': 'external',
            'ext_name': 'Max Tester',
            'ext_phone': '+49 170 555123',
            'key_ids': [str(key_id)],
            'liability_accepted': 'on',
            'issuer_signature': sig,
            'recipient_signature': sig,
        },
        follow_redirects=True,
    )
    assert issue_resp.status_code == 200

    with app.app_context():
        handover = KeyHandover.query.order_by(KeyHandover.id.desc()).first()
        hid = handover.id

    pdf_resp = client.get(f'/keys/handovers/{hid}/pdf')
    assert pdf_resp.status_code == 200
    from pypdf import PdfReader as PyPdfReader
    pdf_reader_check = PyPdfReader(BytesIO(pdf_resp.data))
    assert len(pdf_reader_check.pages) == 1
    pdf_text = '\n'.join(p.extract_text() or '' for p in pdf_reader_check.pages)
    assert 'Eigene Regel:' in pdf_text
    assert 'Kaution:' in pdf_text
    # All key creation fields appear in the protocol
    for expected in ('KP200146', 'C99-01', 'GHS', 'T-99', 'Technikraum', 'Fach 3', 'Hauptschluessel'):
        assert expected in pdf_text

    # Inventory page must render (MariaDB-compatible ordering)
    inv_resp = client.get('/keys/inventory')
    assert inv_resp.status_code == 200
    assert 'KP200146' in inv_resp.get_data(as_text=True)

    # Return form shows configurable return notices + required checkbox
    ret_form_resp = client.get('/keys/handover/new?type=return')
    assert ret_form_resp.status_code == 200
    ret_form_html = ret_form_resp.get_data(as_text=True)
    assert 'Rückgabe-Check: Schlüssel unbeschädigt.' in ret_form_html
    assert 'Tresor-Fach: Sofort eingelegt.' in ret_form_html
    assert 'name="liability_accepted"' in ret_form_html

    with app.app_context():
        p_id = KeyHandover.query.get(hid).person_id

    # Return without checkbox is rejected (key stays issued)
    client.post(
        '/keys/handover/new?type=return',
        data={
            'type': HANDOVER_TYPE_RETURN,
            'person_mode': 'existing',
            'person_id': str(p_id),
            'key_ids': [str(key_id)],
            'issuer_signature': sig,
            'recipient_signature': sig,
        },
        follow_redirects=True,
    )
    with app.app_context():
        assert KeyItem.query.get(key_id).status == KEY_STATUS_ISSUED

    # Return with checkbox succeeds and embeds custom return notices in PDF
    client.post(
        '/keys/handover/new?type=return',
        data={
            'type': HANDOVER_TYPE_RETURN,
            'person_mode': 'existing',
            'person_id': str(p_id),
            'key_ids': [str(key_id)],
            'liability_accepted': 'on',
            'issuer_signature': sig,
            'recipient_signature': sig,
        },
        follow_redirects=True,
    )
    with app.app_context():
        assert KeyItem.query.get(key_id).status == KEY_STATUS_IN_VAULT
        ret_h = KeyHandover.query.filter_by(handover_type=HANDOVER_TYPE_RETURN).order_by(KeyHandover.id.desc()).first()
        ret_hid = ret_h.id

    ret_pdf_resp = client.get(f'/keys/handovers/{ret_hid}/pdf')
    assert ret_pdf_resp.status_code == 200
    ret_pdf_text = '\n'.join(p.extract_text() or '' for p in PyPdfReader(BytesIO(ret_pdf_resp.data)).pages)
    assert 'Rückgabe-Check:' in ret_pdf_text
    assert 'Tresor-Fach:' in ret_pdf_text
