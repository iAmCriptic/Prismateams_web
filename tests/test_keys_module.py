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
        assert KeyItem.query.first().created_by == u.id


def test_keys_handover_fes_pdf_and_partial_return(client, app):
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

    # Verify FES-signed PDF is downloadable from person's handover
    pdf_resp = client.get(f'/keys/handovers/{handover_id}/pdf')
    assert pdf_resp.status_code == 200
    assert pdf_resp.data.startswith(b'%PDF-')

    # Partial return: return only k1
    ret_resp = client.post(
        '/keys/handover/new?type=return',
        data={
            'type': HANDOVER_TYPE_RETURN,
            'person_mode': 'existing',
            'person_id': str(person_id),
            'key_ids': [str(k1_id)],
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

    # Inventory check on remaining issued key
    inv_resp = client.post(
        f'/keys/item/{k2_id}/status',
        data={'action': 'mark_inventory'},
        follow_redirects=True,
    )
    assert inv_resp.status_code == 200
    with app.app_context():
        assert KeyItem.query.get(k2_id).last_inventory_at is not None
