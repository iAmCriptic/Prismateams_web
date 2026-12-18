from app import db
from app.models.inventory import Product, ProductSet
from app.models.user import User


def _create_user(email, *, is_guest=False, is_admin=False, has_full_access=True):
    user = User(
        email=email,
        first_name='Test',
        last_name='User',
        is_guest=is_guest,
        is_admin=is_admin,
        has_full_access=has_full_access,
        is_active=True,
        is_email_confirmed=True,
    )
    user.set_password('Secret123!@#')
    db.session.add(user)
    db.session.flush()
    return user


def _login(client, email):
    resp = client.post('/login', data={'email': email, 'password': 'Secret123!@#'}, follow_redirects=False)
    assert resp.status_code in (200, 302)


def test_guest_cannot_mutate_inventory_endpoints(client, app):
    with app.app_context():
        guest = _create_user('inv_guest@example.com', is_guest=True)
        owner = _create_user('inv_owner@example.com', is_admin=True)
        product = Product(name='Test Mic', status='available', created_by=owner.id)
        db.session.add(product)
        db.session.commit()
        product_id = product.id
        guest_email = guest.email

    _login(client, guest_email)

    # inventory_vnext_bp mutating endpoints must return 403 for guests
    assert client.post(
        f'/inventory/api/products/{product_id}/lifecycle',
        json={'status': 'defective'},
    ).status_code == 403
    assert client.post(
        f'/inventory/api/maintenance/{product_id}/defect',
        json={'note': 'broken'},
    ).status_code == 403
    assert client.post(
        '/inventory/api/stock/move',
        json={'product_id': product_id, 'movement_type': 'IN', 'quantity': 5},
    ).status_code == 403

    # inventory_bp mutating endpoints must block guests (redirect or 403 JSON)
    resp_folder = client.post('/inventory/folders', data={'name': 'GuestFolder'}, follow_redirects=False)
    assert resp_folder.status_code in (302, 403)
    resp_set = client.post('/inventory/sets/new', data={'name': 'GuestSet'}, follow_redirects=False)
    assert resp_set.status_code in (302, 403)
    resp_dguv = client.post('/inventory/api/dguv-exam/prepare', json={})
    assert resp_dguv.status_code == 403

    with app.app_context():
        assert Product.query.get(product_id).status == 'available'
        assert ProductSet.query.filter_by(name='GuestSet').first() is None


def test_non_owner_cannot_edit_foreign_set(client, app):
    with app.app_context():
        owner = _create_user('set_owner@example.com', is_admin=False)
        other = _create_user('set_other@example.com', is_admin=False)
        product = Product(name='Kabel XLR', status='available', created_by=owner.id)
        db.session.add(product)
        db.session.flush()
        pset = ProductSet(name='Owner Set', description='orig', created_by=owner.id)
        db.session.add(pset)
        db.session.commit()
        set_id = pset.id
        other_email = other.email

    _login(client, other_email)

    resp = client.post(
        f'/inventory/sets/{set_id}/edit',
        data={'name': 'Hijacked Set', 'description': 'pwned', 'product_ids': ['1'], 'quantities': ['1']},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 403)

    with app.app_context():
        reloaded = ProductSet.query.get(set_id)
        assert reloaded.name == 'Owner Set'


def test_set_form_uses_safe_dom_option_creation(client, app):
    with app.app_context():
        owner = _create_user('xss_owner@example.com', is_admin=True)
        product = Product(
            name='</option><img src=x onerror=alert(1)>',
            status='available',
            created_by=owner.id,
        )
        db.session.add(product)
        db.session.commit()
        owner_email = owner.email

    _login(client, owner_email)
    resp = client.get('/inventory/sets/new')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "document.createElement('option')" in html
    assert 'option.textContent' in html
    assert '${product.name}' not in html


def test_dguv_otp_lockout_after_max_attempts(client, app, monkeypatch):
    from datetime import timedelta
    from app.blueprints.inventory import dguv_exam
    from app.utils.common import portal_now_naive

    with app.app_context():
        user = _create_user('dguv_tester@example.com', is_admin=True)
        product = Product(name='DGUV Device', status='available', created_by=user.id)
        db.session.add(product)
        db.session.commit()
        user_id = user.id
        product_id = product.id
        user_email = user.email

    _login(client, user_email)
    monkeypatch.setattr(dguv_exam, 'has_signing_certificate', lambda: True)

    with client.session_transaction() as sess:
        sess[dguv_exam.SESSION_OTP_KEY] = {
            'code': '654321',
            'otp_required': True,
            'attempts': 0,
            'expires': (portal_now_naive() + timedelta(minutes=10)).isoformat(),
            'payload': {
                'product_id': product_id,
                'examiner_user_id': user_id,
            },
        }

    for i in range(dguv_exam.OTP_MAX_ATTEMPTS - 1):
        r = client.post('/inventory/api/dguv-exam/complete', json={'otp': '000000'})
        assert r.status_code == 400

    # 5th wrong attempt triggers lockout (429) and clears session OTP
    r_lock = client.post('/inventory/api/dguv-exam/complete', json={'otp': '000000'})
    assert r_lock.status_code == 429

    # Even the originally valid OTP is now rejected because session OTP was cleared
    r_after = client.post('/inventory/api/dguv-exam/complete', json={'otp': '654321'})
    assert r_after.status_code == 400


def test_mobile_create_token_and_validation(client, app):
    with app.app_context():
        user = _create_user('mobile_owner@example.com', is_admin=True)
        db.session.commit()
        user_email = user.email

    _login(client, user_email)

    r_ok = client.post('/inventory/api/mobile/token', json={'name': 'Phone', 'expires_in_days': 30})
    assert r_ok.status_code == 200
    assert r_ok.get_json()['token']

    r_bad = client.post('/inventory/api/mobile/token', json={'name': 'Phone', 'expires_in_days': 0})
    assert r_bad.status_code == 400


def test_input_validation_lock_ttl_folder_color_and_set_qty(client, app):
    from app.blueprints.inventory.helpers import _normalize_folder_color
    from app.models.inventory import ProductSetItem
    from app.services.inventory.inventory_lock_service import InventoryLockService

    assert InventoryLockService._clamp_ttl(999999999) == InventoryLockService.MAX_TTL_SECONDS
    assert InventoryLockService._clamp_ttl(1) == InventoryLockService.MIN_TTL_SECONDS
    assert InventoryLockService._clamp_ttl('invalid') == InventoryLockService.DEFAULT_TTL_SECONDS

    assert _normalize_folder_color('#0D6EFD') == '#0d6efd'
    assert _normalize_folder_color('red; background-image: url(x)') is None

    with app.app_context():
        owner = _create_user('qty_owner@example.com', is_admin=True)
        product = Product(name='Qty Item', status='available', created_by=owner.id)
        db.session.add(product)
        db.session.commit()
        pid = product.id
        owner_email = owner.email

    _login(client, owner_email)
    resp = client.post(
        '/inventory/sets/new',
        data={'name': 'Qty Test Set', 'product_ids': [str(pid)], 'quantities': ['-5']},
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        pset = ProductSet.query.filter_by(name='Qty Test Set').first()
        assert pset is not None
        item = ProductSetItem.query.filter_by(set_id=pset.id, product_id=pid).first()
        assert item is not None
        assert item.quantity == 1


def test_public_product_links_signature_hardening(client, app):
    from app.utils.qr_code import public_product_signature, verify_public_product_signature

    with app.app_context():
        owner = _create_user('pub_owner@example.com', is_admin=True)
        product = Product(
            name='Public Speaker',
            status='available',
            image_path='inventory/product_images/speaker.png',
            created_by=owner.id,
        )
        db.session.add(product)
        db.session.commit()
        pid = product.id
        sig32 = public_product_signature(pid, 32)
        sig20 = public_product_signature(pid, 20)

        assert verify_public_product_signature(pid, sig32) is True
        assert verify_public_product_signature(pid, sig20) is True
        # Padded / non-exact-length / non-hex signatures must be rejected
        assert verify_public_product_signature(pid, sig32 + 'a') is False
        assert verify_public_product_signature(pid, sig20 + 'deadbeef') is False
        assert verify_public_product_signature(pid, 'z' * 32) is False

    # Anonymous access without or with invalid/padded signature -> 404
    assert client.get(f'/inventory/public/product/{pid}').status_code == 404
    assert client.get(f'/inventory/public/product/{pid}?s={sig32}extra').status_code == 404
    assert client.get(f'/inventory/public/product/{pid}?s={sig20}abcd').status_code == 404

    # Valid 32-char and legacy 20-char signatures -> 200
    assert client.get(f'/inventory/public/product/{pid}?s={sig32}').status_code == 200
    assert client.get(f'/inventory/public/product/{pid}?s={sig20}').status_code == 200

    # Public image endpoint: missing/wrong pid or wrong filename or bad sig -> 404
    assert client.get(f'/inventory/public/product-images/speaker.png?s={sig32}').status_code == 404
    assert client.get(f'/inventory/public/product-images/other.png?pid={pid}&s={sig32}').status_code == 404
    assert client.get(f'/inventory/public/product-images/speaker.png?pid={pid}&s={sig32}x').status_code == 404



