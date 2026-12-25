import io

from app import db
from app.models.api_token import ApiToken
from app.models.kanban import KanbanBoard
from app.models.user import User


def _create_user():
    user = User(
        email='share_user@example.com',
        first_name='Share',
        last_name='User',
        is_admin=True,
        has_full_access=True,
        is_active=True,
        is_email_confirmed=True,
    )
    user.set_password('Secret123!@#')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client):
    return client.post(
        '/login',
        data={'email': 'share_user@example.com', 'password': 'Secret123!@#'},
        follow_redirects=False,
    )


def test_share_target_renders_styles_and_script(client, app):
    with app.app_context():
        _create_user()

    _login(client)
    res = client.get('/share-target?url=https://example.com&title=TestLink')
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    # base.html uses extra_css / extra_js; both must be rendered
    assert '.share-target-dest-btn' in html
    assert 'js/share-target.js' in html
    assert 'data-fallback-url="https://example.com"' in html
    assert 'data-fallback-title="TestLink"' in html


def test_share_target_kanban_boards_api(client, app):
    with app.app_context():
        user = _create_user()
        board = KanbanBoard(title='Share Board', created_by=user.id, visibility='private')
        db.session.add(board)
        db.session.commit()

    _login(client)
    res = client.get('/share-target/api/kanban-boards')
    assert res.status_code == 200
    data = res.get_json()
    assert data['success'] is True
    assert any(b['title'] == 'Share Board' for b in data['boards'])


def test_settings_about_renders_apple_shortcut_hint(client, app):
    with app.app_context():
        _create_user()

    _login(client)
    res = client.get('/settings/about')
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'about-apple-shortcut' in html
    assert 'appleShortcutShareUrl' in html
    assert '/api/share' in html
    assert 'createAppleShortcutTokenBtn' in html
    assert 'value="Bearer ' in html


def test_settings_about_renders_icloud_one_click_button_when_configured(client, app, monkeypatch):
    monkeypatch.setitem(app.config, 'APPLE_SHORTCUT_ICLOUD_URL', 'https://www.icloud.com/shortcuts/abc123')
    with app.app_context():
        _create_user()

    _login(client)
    res = client.get('/settings/about')
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'https://www.icloud.com/shortcuts/abc123' in html


def test_api_share_requires_auth(client):
    res = client.post('/api/share', data={'text': 'hi'})
    assert res.status_code == 401


def test_api_share_stages_files_text_file_and_url(client, app, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, 'SHARE_STAGING_FOLDER', str(tmp_path / 'staging'))
    with app.app_context():
        user = _create_user()
        _, raw_token = ApiToken.create_token(user_id=user.id, name='Apple Kurzbefehl')

    res = client.post(
        '/api/share',
        headers={'Authorization': f'Bearer {raw_token}'},
        data={
            'title': 'Besprechung',
            'url': 'https://example.org/meeting',
            'text': 'Wichtige Notiz zum Termin',
            'file': (io.BytesIO(b'%PDF-1.4 test'), 'protokoll.pdf'),
        },
        content_type='multipart/form-data',
    )
    assert res.status_code == 200
    payload = res.get_json()
    assert payload['success'] is True
    assert payload['file_count'] == 2
    assert payload['has_url'] is True
    share_id = payload['share_id']
    assert f'/share-target?staged={share_id}' in payload['share_url']

    _login(client)
    page_res = client.get(f'/share-target?staged={share_id}')
    assert page_res.status_code == 200, page_res.headers.get('Location')
    assert f'data-staged-id="{share_id}"' in page_res.get_data(as_text=True)

    meta_res = client.get(f'/share-target/api/staged/{share_id}')
    assert meta_res.status_code == 200
    meta = meta_res.get_json()
    assert meta['url'] == 'https://example.org/meeting'
    assert meta['text'] == ''
    assert [f['name'] for f in meta['files']] == ['protokoll.pdf', 'Besprechung.txt']

    file0_res = client.get(f'/share-target/api/staged/{share_id}/file/0')
    assert file0_res.status_code == 200
    assert file0_res.data == b'%PDF-1.4 test'

    file1_res = client.get(f'/share-target/api/staged/{share_id}/file/1')
    assert file1_res.status_code == 200
    assert file1_res.data.decode('utf-8') == 'Wichtige Notiz zum Termin'

    del_res = client.delete(f'/share-target/api/staged/{share_id}')
    assert del_res.status_code == 200
    assert client.get(f'/share-target/api/staged/{share_id}').status_code == 404


def test_api_share_text_only_url_vs_plain_text(client, app, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, 'SHARE_STAGING_FOLDER', str(tmp_path / 'staging'))
    with app.app_context():
        user = _create_user()
        _, raw_token = ApiToken.create_token(user_id=user.id, name='Apple Kurzbefehl')

    # Pure URL in text field -> stays URL, no file created
    res_url = client.post(
        '/api/share',
        headers={'Authorization': f'Bearer {raw_token}'},
        data={'text': 'https://prismateams.example/page'},
        content_type='multipart/form-data',
    )
    assert res_url.status_code == 200
    sid_url = res_url.get_json()['share_id']

    # Pure text without link -> becomes a .txt file
    res_txt = client.post(
        '/api/share',
        headers={'Authorization': f'Bearer {raw_token}'},
        data={'text': 'Einkaufsliste ohne Link'},
        content_type='multipart/form-data',
    )
    assert res_txt.status_code == 200, res_txt.get_data(as_text=True)
    sid_txt = res_txt.get_json()['share_id']

    _login(client)
    meta_url = client.get(f'/share-target/api/staged/{sid_url}').get_json()
    assert meta_url['url'] == 'https://prismateams.example/page'
    assert meta_url['files'] == []

    meta_txt = client.get(f'/share-target/api/staged/{sid_txt}').get_json()
    assert meta_txt['url'] == ''
    assert len(meta_txt['files']) == 1
    assert meta_txt['files'][0]['name'].endswith('.txt')


def test_about_shortcut_token_create_and_revoke(client, app):
    with app.app_context():
        _create_user()

    _login(client)
    create_res = client.post('/settings/about/apple-shortcut/tokens', json={})
    assert create_res.status_code == 200
    data = create_res.get_json()
    assert data['success'] is True
    assert data['token']
    token_id = data['item']['id']

    del_res = client.delete(f'/settings/about/apple-shortcut/tokens/{token_id}')
    assert del_res.status_code == 200
    assert del_res.get_json()['success'] is True
