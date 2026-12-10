from app import db
from app.models.contact import Contact, ContactFolder
from app.models.settings import SystemSettings
from app.models.user import User


def _make_admin_user(email='contacts-admin@example.com'):
    row = SystemSettings.query.filter_by(key='module_contacts').first()
    if not row:
        db.session.add(SystemSettings(key='module_contacts', value='true'))
    else:
        row.value = 'true'
    user = User(
        email=email,
        first_name='Admin',
        last_name='Tester',
        is_admin=True,
        is_active=True,
        is_email_confirmed=True,
        has_full_access=True,
    )
    user.set_password('Secret123!@#')
    db.session.add(user)
    db.session.commit()
    return user


def _login_client(client, user):
    res = client.post('/login', data={'email': user.email, 'password': 'Secret123!@#'}, follow_redirects=False)
    assert res.status_code in (200, 302)


def test_contacts_filter_funnel_and_sort(app, client):
    user = _make_admin_user('contacts-filter@example.com')
    c1 = Contact(name='Zara Alpha', sort_name='Zara Alpha', email='zara@example.com', visibility='public', created_by=user.id)
    c2 = Contact(name='Anna Beta', sort_name='Anna Beta', email='anna@example.com', visibility='public', created_by=user.id)
    db.session.add_all([c1, c2])
    db.session.commit()

    _login_client(client, user)

    resp = client.get('/contacts/')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="contactsFilterDropdownBtn"' in html
    assert 'id="contactsFilterDropdownBtnMobile"' in html
    assert 'mod-sidebar-tools' not in html

    # Combined sort option (name_desc)
    resp_desc = client.get('/contacts/?sort=name_desc')
    assert resp_desc.status_code == 200
    html_desc = resp_desc.get_data(as_text=True)
    assert html_desc.index('Zara Alpha') < html_desc.index('Anna Beta')

    # Legacy sort + dir backwards compatibility
    resp_legacy = client.get('/contacts/?sort=name&dir=asc')
    assert resp_legacy.status_code == 200
    html_legacy = resp_legacy.get_data(as_text=True)
    assert html_legacy.index('Anna Beta') < html_legacy.index('Zara Alpha')

    # Field filter
    resp_filtered = client.get('/contacts/?email=zara')
    assert resp_filtered.status_code == 200
    html_filtered = resp_filtered.get_data(as_text=True)
    assert 'Zara Alpha' in html_filtered
    assert 'Anna Beta' not in html_filtered


def test_contacts_folders_and_subfolders_lifecycle(app, client):
    user = _make_admin_user('contacts-folders@example.com')
    _login_client(client, user)

    # Create parent folder
    resp = client.post('/contacts/folders/create', data={
        'name': 'Kunden',
        'color': '#198754',
        'visibility': 'private',
    }, follow_redirects=False)
    assert resp.status_code == 302
    parent = ContactFolder.query.filter_by(name='Kunden').first()
    assert parent is not None
    assert parent.visibility == 'private'
    assert parent.parent_id is None

    # Create subfolder under Kunden (inherits visibility)
    resp_sub = client.post('/contacts/folders/create', data={
        'name': 'VIP',
        'color': '#dc3545',
        'parent_id': str(parent.id),
        'visibility': 'public',
    }, follow_redirects=False)
    assert resp_sub.status_code == 302
    sub = ContactFolder.query.filter_by(name='VIP').first()
    assert sub is not None
    assert sub.parent_id == parent.id
    assert sub.visibility == 'private'

    # Create contacts: one in parent, one in subfolder
    c_parent = Contact(name='Parent Contact', sort_name='Parent Contact', folder_id=parent.id, visibility='private', created_by=user.id)
    c_sub = Contact(name='Sub Contact', sort_name='Sub Contact', folder_id=sub.id, visibility='private', created_by=user.id)
    db.session.add_all([c_parent, c_sub])
    db.session.commit()

    # Viewing parent shows parent contact + subfolder chip, not sub contact
    resp_parent_view = client.get(f'/contacts/?folder_id={parent.id}')
    assert resp_parent_view.status_code == 200
    html_parent = resp_parent_view.get_data(as_text=True)
    assert 'Parent Contact' in html_parent
    assert 'Sub Contact' not in html_parent
    assert 'VIP' in html_parent

    # Viewing subfolder shows sub contact + breadcrumb
    resp_sub_view = client.get(f'/contacts/?folder_id={sub.id}')
    assert resp_sub_view.status_code == 200
    html_sub = resp_sub_view.get_data(as_text=True)
    assert 'Sub Contact' in html_sub
    assert 'Parent Contact' not in html_sub
    assert 'Kunden' in html_sub

    # Cycle prevention: cannot make parent a child of its own subfolder
    resp_cycle = client.post(f'/contacts/folders/{parent.id}/update', data={
        'name': 'Kunden',
        'color': '#198754',
        'parent_id': str(sub.id),
    }, follow_redirects=False)
    assert resp_cycle.status_code == 302
    db.session.refresh(parent)
    assert parent.parent_id is None

    # Move contact via JSON endpoint
    resp_move = client.post(f'/contacts/move/{c_parent.id}', json={'folder_id': sub.id})
    assert resp_move.status_code == 200
    assert resp_move.get_json()['success'] is True
    db.session.refresh(c_parent)
    assert c_parent.folder_id == sub.id

    # Bulk move back to parent
    resp_bulk = client.post('/contacts/api/bulk-move', json={
        'ids': [c_parent.id, c_sub.id],
        'folder_id': parent.id,
    })
    assert resp_bulk.status_code == 200
    assert resp_bulk.get_json()['moved'] == 2
    db.session.refresh(c_parent)
    db.session.refresh(c_sub)
    assert c_parent.folder_id == parent.id
    assert c_sub.folder_id == parent.id

    # Delete parent folder: subfolder and contacts move up to root (None)
    resp_del = client.post(f'/contacts/folders/{parent.id}/delete', follow_redirects=False)
    assert resp_del.status_code == 302
    db.session.refresh(sub)
    db.session.refresh(c_parent)
    assert sub.parent_id is None
    assert c_parent.folder_id is None
