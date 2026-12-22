import io
from app import db
from app.models.file import File, Folder, UserFolderAccess
from app.models.role import UserModuleRole
from app.models.user import User
from app.utils.access_control import get_accessible_modules, has_module_access
from app.utils.private_files import (
    can_edit_file,
    can_edit_folder,
    can_manage_acl,
    can_view_file,
    can_view_folder,
)


def _create_user(email, *, is_admin=False, has_full_access=False, files_folder_restricted=False):
    user = User(
        email=email,
        first_name='Test',
        last_name='User',
        password_hash='hash',
        is_active=True,
        is_email_confirmed=True,
        is_admin=is_admin,
        has_full_access=has_full_access,
        files_folder_restricted=files_folder_restricted,
        can_access_public=False,
        can_access_team=False,
        can_access_private=False,
    )
    user.set_password('Secret123!')
    db.session.add(user)
    db.session.flush()
    return user


def _login(client, user):
    resp = client.post('/login', data={'email': user.email, 'password': 'Secret123!'}, follow_redirects=False)
    assert resp.status_code in (200, 302)


def test_restricted_portal_user_module_access_requires_assigned_folder(app):
    user = _create_user('restricted1@example.com', files_folder_restricted=True)
    owner = _create_user('owner1@example.com', is_admin=True, has_full_access=True)
    folder = Folder(name='AssignedRoot', created_by=owner.id, space='public')
    db.session.add(folder)
    db.session.commit()

    assert has_module_access(user, 'module_files') is False
    assert 'module_files' not in get_accessible_modules(user)

    db.session.add(UserFolderAccess(user_id=user.id, folder_id=folder.id, permission='view', created_by=owner.id))
    db.session.commit()

    assert has_module_access(user, 'module_files') is True
    assert 'module_files' in get_accessible_modules(user)


def test_restricted_portal_user_permissions_and_inheritance(app):
    owner = _create_user('owner2@example.com', is_admin=True, has_full_access=True)
    user = _create_user('restricted2@example.com', files_folder_restricted=True)
    user.can_access_public = True  # Even with public flag on, restriction must isolate folders

    unassigned_parent = Folder(name='UnassignedParent', created_by=owner.id, space='public')
    other_public = Folder(name='OtherPublic', created_by=owner.id, space='public')
    db.session.add_all([unassigned_parent, other_public])
    db.session.flush()

    view_folder = Folder(name='ReadOnlyFolder', parent_id=unassigned_parent.id, created_by=owner.id, space='public')
    edit_folder = Folder(name='EditableFolder', created_by=owner.id, space='public')
    db.session.add_all([view_folder, edit_folder])
    db.session.flush()

    view_sub = Folder(name='ReadSub', parent_id=view_folder.id, created_by=owner.id, space='public')
    edit_sub = Folder(name='EditSub', parent_id=edit_folder.id, created_by=owner.id, space='public')
    db.session.add_all([view_sub, edit_sub])
    db.session.flush()

    view_file = File(
        name='ro.txt', original_name='ro.txt', folder_id=view_sub.id,
        uploaded_by=owner.id, file_path='/tmp/ro.txt', file_size=10, space='public',
    )
    edit_file = File(
        name='rw.txt', original_name='rw.txt', folder_id=edit_sub.id,
        uploaded_by=owner.id, file_path='/tmp/rw.txt', file_size=10, space='public',
    )
    other_file = File(
        name='secret.txt', original_name='secret.txt', folder_id=other_public.id,
        uploaded_by=owner.id, file_path='/tmp/secret.txt', file_size=10, space='public',
    )
    root_file = File(
        name='root.txt', original_name='root.txt', folder_id=None,
        uploaded_by=owner.id, file_path='/tmp/root.txt', file_size=10, space='public',
    )
    db.session.add_all([view_file, edit_file, other_file, root_file])
    db.session.add(UserFolderAccess(user_id=user.id, folder_id=view_folder.id, permission='view', created_by=owner.id))
    db.session.add(UserFolderAccess(user_id=user.id, folder_id=edit_folder.id, permission='edit', created_by=owner.id))
    db.session.commit()

    assert can_view_folder(unassigned_parent, user) is False
    assert can_view_folder(other_public, user) is False
    assert can_view_folder(view_folder, user) is True
    assert can_view_folder(view_sub, user) is True
    assert can_edit_folder(view_folder, user) is False
    assert can_edit_folder(view_sub, user) is False

    assert can_view_folder(edit_folder, user) is True
    assert can_edit_folder(edit_folder, user) is True
    assert can_edit_folder(edit_sub, user) is True

    assert can_view_file(view_file, user) is True
    assert can_edit_file(view_file, user) is False
    assert can_view_file(edit_file, user) is True
    assert can_edit_file(edit_file, user) is True
    assert can_view_file(other_file, user) is False
    assert can_view_file(root_file, user) is False
    assert can_manage_acl(edit_folder, 'folder', user) is False


def test_restricted_portal_user_browse_and_mutations(app, client):
    owner = _create_user('owner3@example.com', is_admin=True, has_full_access=True)
    user = _create_user('restricted3@example.com', files_folder_restricted=True)

    hidden_parent = Folder(name='HiddenParent', created_by=owner.id, space='public')
    other_folder = Folder(name='OtherSecretFolder', created_by=owner.id, space='public')
    db.session.add_all([hidden_parent, other_folder])
    db.session.flush()

    ro_folder = Folder(name='VisibleReadOnly', parent_id=hidden_parent.id, created_by=owner.id, space='public')
    rw_folder = Folder(name='VisibleEditable', created_by=owner.id, space='public')
    db.session.add_all([ro_folder, rw_folder])
    db.session.flush()

    ro_child = Folder(name='InsideReadOnly', parent_id=ro_folder.id, created_by=owner.id, space='public')
    db.session.add(ro_child)
    db.session.add(UserFolderAccess(user_id=user.id, folder_id=ro_folder.id, permission='view', created_by=owner.id))
    db.session.add(UserFolderAccess(user_id=user.id, folder_id=rw_folder.id, permission='edit', created_by=owner.id))
    db.session.commit()

    _login(client, user)

    # Root shows only assigned folders, never unassigned folders
    resp = client.get('/files/')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'VisibleReadOnly' in body
    assert 'VisibleEditable' in body
    assert 'OtherSecretFolder' not in body
    assert 'HiddenParent' not in body

    # Browsing inside ro_child must not leak HiddenParent in breadcrumbs
    resp_sub = client.get(f'/files/folder/{ro_child.id}')
    assert resp_sub.status_code == 200
    sub_body = resp_sub.get_data(as_text=True)
    assert 'VisibleReadOnly' in sub_body
    assert 'InsideReadOnly' in sub_body
    assert 'HiddenParent' not in sub_body

    # Browsing unassigned folder is denied
    resp_denied = client.get(f'/files/folder/{other_folder.id}')
    assert resp_denied.status_code == 302

    # API /api/folders at root returns only assigned folders
    api_resp = client.get('/api/folders')
    assert api_resp.status_code == 200
    api_names = {item['name'] for item in api_resp.get_json()}
    assert api_names == {'VisibleReadOnly', 'VisibleEditable'}

    # Creating folder at root is blocked
    resp_root_create = client.post('/files/create-folder', data={'folder_name': 'RootHack'})
    assert resp_root_create.status_code == 302
    assert Folder.query.filter_by(name='RootHack').first() is None

    # Creating folder inside read-only folder is blocked
    resp_ro_create = client.post(
        '/files/create-folder',
        data={'folder_name': 'RoHack', 'parent_id': str(ro_folder.id)},
    )
    assert resp_ro_create.status_code == 302
    assert Folder.query.filter_by(name='RoHack').first() is None

    # Creating folder inside editable folder succeeds
    resp_rw_create = client.post(
        '/files/create-folder',
        data={'folder_name': 'AllowedSub', 'parent_id': str(rw_folder.id)},
    )
    assert resp_rw_create.status_code == 302
    created = Folder.query.filter_by(name='AllowedSub', parent_id=rw_folder.id).first()
    assert created is not None

    # Uploading at root is blocked
    resp_root_upload = client.post(
        '/files/upload',
        data={'file': (io.BytesIO(b'hello'), 'hack.txt')},
        content_type='multipart/form-data',
    )
    assert resp_root_upload.status_code == 302
    assert File.query.filter_by(name='hack.txt').first() is None


def test_admin_roles_api_saves_and_returns_folder_access(app, client):
    admin = _create_user('admin_roles@example.com', is_admin=True, has_full_access=True)
    target = _create_user('target_roles@example.com')
    folder_a = Folder(name='FolderA', created_by=admin.id, space='public')
    folder_b = Folder(name='FolderB', created_by=admin.id, space='public')
    db.session.add_all([folder_a, folder_b])
    db.session.add(UserModuleRole(user_id=target.id, module_key='module_files', has_access=True))
    db.session.commit()

    _login(client, admin)

    post_resp = client.post(
        f'/settings/admin/roles/user/{target.id}/update',
        data={
            'files_folder_restricted': 'on',
            'module_files': 'on',  # must be stripped when restricted
            'folder_access_id': [str(folder_a.id), str(folder_b.id)],
            f'folder_access_perm_{folder_a.id}': 'view',
            f'folder_access_perm_{folder_b.id}': 'edit',
        },
    )
    assert post_resp.status_code == 200
    assert post_resp.get_json()['success'] is True

    db.session.refresh(target)
    assert target.files_folder_restricted is True
    assert UserModuleRole.query.filter_by(user_id=target.id, module_key='module_files').first() is None

    get_resp = client.get(f'/settings/admin/roles/user/{target.id}?format=json')
    assert get_resp.status_code == 200
    payload = get_resp.get_json()
    assert payload['files_folder_restricted'] is True
    access_map = {e['folder_id']: e['permission'] for e in payload['folder_access']}
    assert access_map == {folder_a.id: 'view', folder_b.id: 'edit'}
    available_ids = {f['id'] for f in payload['available_folders']}
    assert folder_a.id in available_ids
    assert folder_b.id in available_ids
