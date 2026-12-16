import io
import json
import pytest

from app import db
from app.models.kanban import (
    KanbanAttachment,
    KanbanBoard,
    KanbanBoardMember,
    KanbanBoardTemplate,
    KanbanCard,
    KanbanList,
)
from app.models.public_share import PublicShare
from app.models.user import User


def _login(client, email, password='Password123!@#'):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


@pytest.fixture
def hardening_ctx(app):
    owner = User(
        email='hardening-owner@example.com',
        first_name='Hardening',
        last_name='Owner',
        is_active=True,
        is_admin=False,
        has_full_access=True,
        is_email_confirmed=True,
    )
    owner.set_password('Password123!@#')

    other = User(
        email='hardening-other@example.com',
        first_name='Other',
        last_name='User',
        is_active=True,
        is_admin=False,
        has_full_access=True,
        is_email_confirmed=True,
    )
    other.set_password('Password123!@#')

    db.session.add_all([owner, other])
    db.session.commit()

    board = KanbanBoard(
        title='Hardening Board',
        created_by=owner.id,
        visibility='private',
    )
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=owner.id, role='owner'))

    lst = KanbanList(board_id=board.id, title='To Do', position=0)
    db.session.add(lst)
    db.session.flush()

    card = KanbanCard(list_id=lst.id, title='Test Card', created_by=owner.id, position=0)
    db.session.add(card)
    db.session.commit()

    return {'owner': owner, 'other': other, 'board': board, 'list': lst, 'card': card}


def test_svg_attachment_never_served_inline(client, hardening_ctx):
    _login(client, hardening_ctx['owner'].email)
    card = hardening_ctx['card']

    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    res = client.post(
        f'/kanban/api/cards/{card.id}/attachments',
        data={'file': (io.BytesIO(svg_bytes), 'xss.svg', 'image/svg+xml')},
        content_type='multipart/form-data',
    )
    assert res.status_code == 201
    att_id = res.get_json()['attachment']['id']

    preview_res = client.get(f'/kanban/attachments/{att_id}/preview')
    assert preview_res.status_code == 200
    assert preview_res.headers.get('X-Content-Type-Options') == 'nosniff'
    assert 'attachment' in (preview_res.headers.get('Content-Disposition') or '').lower()


def test_png_attachment_served_inline_with_nosniff(client, hardening_ctx):
    _login(client, hardening_ctx['owner'].email)
    card = hardening_ctx['card']

    png_bytes = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4'
    res = client.post(
        f'/kanban/api/cards/{card.id}/attachments',
        data={'file': (io.BytesIO(png_bytes), 'pixel.png', 'image/png')},
        content_type='multipart/form-data',
    )
    assert res.status_code == 201
    att_id = res.get_json()['attachment']['id']

    preview_res = client.get(f'/kanban/attachments/{att_id}/preview')
    assert preview_res.status_code == 200
    assert preview_res.headers.get('X-Content-Type-Options') == 'nosniff'
    assert 'attachment' not in (preview_res.headers.get('Content-Disposition') or '').lower()


def test_fetch_url_title_rejects_fake_share_token(client, hardening_ctx):
    res = client.get('/kanban/api/fetch-url-title?url=https://example.com&share_token=forged-token')
    assert res.status_code == 401


def test_create_board_rejects_invalid_or_private_foreign_template(client, hardening_ctx):
    owner = hardening_ctx['owner']
    other = hardening_ctx['other']
    private_tmpl = KanbanBoardTemplate(
        name='Secret Template',
        payload_json=json.dumps({'lists': [{'title': 'Secret List'}]}),
        created_by=owner.id,
        is_global=False,
    )
    db.session.add(private_tmpl)
    db.session.commit()

    _login(client, other.email)

    bad_res = client.post('/kanban/api/boards', json={'title': 'Bad', 'template_id': 'not-an-int'})
    assert bad_res.status_code == 400

    idor_res = client.post('/kanban/api/boards', json={'title': 'Stolen', 'template_id': private_tmpl.id})
    assert idor_res.status_code == 403


def test_board_get_supports_etag_304(client, hardening_ctx):
    _login(client, hardening_ctx['owner'].email)
    board = hardening_ctx['board']

    res1 = client.get(f'/kanban/api/boards/{board.id}')
    assert res1.status_code == 200
    etag = res1.headers.get('ETag')
    assert etag

    res2 = client.get(f'/kanban/api/boards/{board.id}', headers={'If-None-Match': etag})
    assert res2.status_code == 304


def test_portal_file_attachment_redirect_and_share_block(client, hardening_ctx):
    owner = hardening_ctx['owner']
    board = hardening_ctx['board']
    card = hardening_ctx['card']

    att = KanbanAttachment(
        card_id=card.id,
        filename='portal-file',
        original_filename='doc.pdf',
        mime_type='text/uri-list',
        storage_path='',
        url='portal-file://42',
        uploaded_by=owner.id,
    )
    share = PublicShare(
        token='hardening-share-token-123',
        resource_type='kanban_board',
        resource_id=str(board.id),
        mode='view',
        created_by=owner.id,
    )
    db.session.add_all([att, share])
    db.session.commit()

    _login(client, owner.email)
    dl = client.get(f'/kanban/attachments/{att.id}/download')
    assert dl.status_code == 302
    assert '/files/download/42' in dl.headers['Location']

    share_dl = client.get(f'/kanban/share/{share.token}/attachments/{att.id}/download')
    assert share_dl.status_code == 403


def test_board_background_rejects_svg_and_sets_nosniff(client, hardening_ctx):
    _login(client, hardening_ctx['owner'].email)
    board = hardening_ctx['board']

    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    bad = client.post(
        f'/kanban/api/boards/{board.id}/background',
        data={'file': (io.BytesIO(svg_bytes), 'bg.svg', 'image/svg+xml')},
        content_type='multipart/form-data',
    )
    assert bad.status_code == 400

    png_bytes = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4'
    ok = client.post(
        f'/kanban/api/boards/{board.id}/background',
        data={'file': (io.BytesIO(png_bytes), 'bg.png', 'image/png')},
        content_type='multipart/form-data',
    )
    assert ok.status_code == 201
    bg_res = client.get(f'/kanban/boards/{board.id}/background')
    assert bg_res.status_code == 200
    assert bg_res.headers.get('X-Content-Type-Options') == 'nosniff'


def test_move_board_validates_team_membership(client, hardening_ctx):
    from app.models.team import Team
    owner = hardening_ctx['owner']
    other = hardening_ctx['other']
    board = hardening_ctx['board']

    foreign_team = Team(name='Foreign Team')
    db.session.add(foreign_team)
    db.session.commit()

    _login(client, owner.email)
    res_404 = client.post(
        f'/kanban/api/boards/{board.id}/move',
        json={'visibility': 'team', 'team_id': 999999},
    )
    assert res_404.status_code == 404

    res_403 = client.post(
        f'/kanban/api/boards/{board.id}/move',
        json={'visibility': 'team', 'team_id': foreign_team.id},
    )
    assert res_403.status_code == 403


def test_move_card_ignores_archived_cards_in_position(client, hardening_ctx):
    from datetime import datetime, timezone
    _login(client, hardening_ctx['owner'].email)
    owner = hardening_ctx['owner']
    board = hardening_ctx['board']
    lst = hardening_ctx['list']
    c1 = hardening_ctx['card']

    archived_card = KanbanCard(
        list_id=lst.id,
        title='Archived',
        created_by=owner.id,
        position=0,
        archived_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    c2 = KanbanCard(list_id=lst.id, title='Second Active', created_by=owner.id, position=2)
    c1.position = 1
    db.session.add_all([archived_card, c2])
    db.session.commit()

    res = client.post(
        f'/kanban/api/boards/{board.id}/cards/move',
        json={'card_id': c2.id, 'list_id': lst.id, 'position': 0},
    )
    assert res.status_code == 200
    db.session.refresh(c2)
    db.session.refresh(c1)
    assert c2.position == 0
    assert c1.position == 1


def test_reorder_lists_batch(client, hardening_ctx):
    _login(client, hardening_ctx['owner'].email)
    board = hardening_ctx['board']
    l1 = hardening_ctx['list']
    l2 = KanbanList(board_id=board.id, title='Doing', position=1)
    db.session.add(l2)
    db.session.commit()

    res = client.post(
        f'/kanban/api/boards/{board.id}/lists/reorder',
        json={'order': [l2.id, l1.id]},
    )
    assert res.status_code == 200
    db.session.refresh(l1)
    db.session.refresh(l2)
    assert l2.position == 0
    assert l1.position == 1


def test_member_cannot_escalate_to_owner_or_take_ownership(client, hardening_ctx):
    owner = hardening_ctx['owner']
    other = hardening_ctx['other']
    board = hardening_ctx['board']

    db.session.add(KanbanBoardMember(board_id=board.id, user_id=other.id, role='admin'))
    db.session.commit()

    _login(client, other.email)

    res_role = client.post(
        f'/kanban/api/boards/{board.id}/members',
        json={'user_id': other.id, 'role': 'owner'},
    )
    assert res_role.status_code == 403

    res_transfer = client.post(
        f'/kanban/api/boards/{board.id}/transfer-ownership',
        json={'user_id': other.id},
    )
    assert res_transfer.status_code == 403

    db.session.refresh(board)
    assert board.created_by == owner.id


def test_copy_board_rejects_foreign_team_idor(client, hardening_ctx):
    from app.models.team import Team

    owner = hardening_ctx['owner']
    other = hardening_ctx['other']
    board = hardening_ctx['board']

    foreign_team = Team(name='Foreign Team', leader_id=other.id)
    db.session.add(foreign_team)
    db.session.commit()

    _login(client, owner.email)
    res = client.post(
        f'/kanban/api/boards/{board.id}/copy',
        json={'title': 'Stolen Copy', 'visibility': 'team', 'team_id': foreign_team.id},
    )
    assert res.status_code == 403


def test_import_rejects_javascript_attachment_url_and_serializer_blocks_unsafe_scheme(client, hardening_ctx):
    from app.blueprints.kanban.helpers import _serialize_attachment

    _login(client, hardening_ctx['owner'].email)
    trello_payload = {
        'name': 'XSS Import Board',
        'lists': [{'id': 'l1', 'name': 'List 1', 'closed': False, 'pos': 1}],
        'cards': [
            {
                'id': 'c1',
                'idList': 'l1',
                'name': 'Card 1',
                'closed': False,
                'pos': 1,
                'attachments': [
                    {
                        'id': 'a1',
                        'name': 'Click me',
                        'url': 'javascript:alert(1)',
                        'isUpload': False,
                    },
                    {
                        'id': 'a2',
                        'name': 'Safe Link',
                        'url': 'https://example.com/doc',
                        'isUpload': False,
                    },
                ],
            }
        ],
    }

    res = client.post(
        '/kanban/api/boards/import',
        data={
            'visibility': 'private',
            'file': (io.BytesIO(json.dumps(trello_payload).encode('utf-8')), 'board.json'),
        },
        content_type='multipart/form-data',
    )
    assert res.status_code == 201
    new_board_id = res.get_json()['board']['id']

    imported_atts = (
        KanbanAttachment.query
        .join(KanbanCard, KanbanAttachment.card_id == KanbanCard.id)
        .join(KanbanList, KanbanCard.list_id == KanbanList.id)
        .filter(KanbanList.board_id == new_board_id)
        .all()
    )
    assert len(imported_atts) == 1
    assert imported_atts[0].url == 'https://example.com/doc'

    unsafe_att = KanbanAttachment(
        card_id=hardening_ctx['card'].id,
        filename='link',
        original_filename='Bad',
        mime_type='text/uri-list',
        storage_path='',
        url='javascript:alert(document.cookie)',
        uploaded_by=hardening_ctx['owner'].id,
    )
    serialized = _serialize_attachment(unsafe_att)
    assert serialized['url'] == '#'


def test_board_cover_path_traversal_and_open_redirect_blocked(client, hardening_ctx):
    import os

    _login(client, hardening_ctx['owner'].email)
    board = hardening_ctx['board']
    card = hardening_ctx['card']

    board.cover_path = os.path.abspath('app/__init__.py')
    db.session.commit()
    res_traversal = client.get(f'/kanban/boards/{board.id}/background')
    assert res_traversal.status_code == 404

    board.cover_path = 'https://evil.example/phish'
    db.session.commit()
    res_redirect = client.get(f'/kanban/boards/{board.id}/background')
    assert res_redirect.status_code == 404

    ext_att = KanbanAttachment(
        card_id=card.id,
        filename='link',
        original_filename='External',
        mime_type='text/uri-list',
        storage_path='',
        url='https://evil.example/phish',
        uploaded_by=hardening_ctx['owner'].id,
    )
    db.session.add(ext_att)
    db.session.commit()
    res_att_dl = client.get(f'/kanban/attachments/{ext_att.id}/download')
    assert res_att_dl.status_code == 404


def test_share_password_change_invalidates_guest_session_and_no_plaintext_in_session(app, client, hardening_ctx):
    _login(client, hardening_ctx['owner'].email)
    board = hardening_ctx['board']

    create_res = client.post(
        f'/kanban/api/boards/{board.id}/shares',
        json={'mode': 'view', 'scope': 'board', 'password': 'OldPassword123!'},
    )
    assert create_res.status_code == 201
    share_data = create_res.get_json()['share']
    share_id = share_data['id']
    token = db.session.get(PublicShare, share_id).token

    with client.session_transaction() as sess:
        assert 'kanban_share_passwords' not in sess

    list_res = client.get(f'/kanban/api/boards/{board.id}/shares')
    assert list_res.status_code == 200
    assert 'password' not in list_res.get_json()['shares'][0]

    client.post('/logout', follow_redirects=True)
    ok_res = client.post(
        f'/kanban/share/{token}',
        data={'password': 'OldPassword123!'},
        follow_redirects=True,
    )
    assert ok_res.status_code == 200
    assert b'kanban-share-auth' not in ok_res.data

    with client.session_transaction() as sess:
        old_auth_val = sess.get(f'share_auth_{token}')
    assert old_auth_val

    _login(client, hardening_ctx['owner'].email)
    patch_res = client.patch(
        f'/kanban/api/boards/{board.id}/shares/{share_id}',
        json={'password': 'NewPassword456!'},
    )
    assert patch_res.status_code == 200

    client.post('/logout', follow_redirects=True)
    with client.session_transaction() as sess:
        sess[f'share_auth_{token}'] = old_auth_val

    recheck_res = client.get(f'/kanban/share/{token}')
    assert recheck_res.status_code == 200
    assert b'kanban-share-auth' in recheck_res.data


def test_zip_import_rejects_excessive_entries(client, hardening_ctx):
    import zipfile

    _login(client, hardening_ctx['owner'].email)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for i in range(105):
            zf.writestr(f'board_{i}.json', '{}')
    buf.seek(0)

    res = client.post(
        '/kanban/api/boards/import',
        data={
            'visibility': 'private',
            'file': (buf, 'many.zip'),
        },
        content_type='multipart/form-data',
    )
    assert res.status_code == 400


def test_label_color_sanitized_and_cross_board_activity_read_rejected(client, hardening_ctx):
    from app.models.kanban import KanbanActivity

    owner = hardening_ctx['owner']
    other = hardening_ctx['other']
    board = hardening_ctx['board']

    _login(client, owner.email)
    lbl_res = client.post(
        f'/kanban/api/boards/{board.id}/labels',
        json={'name': 'EvilColor', 'color': 'red; background-image: url(https://evil.example)'},
    )
    assert lbl_res.status_code == 201
    assert lbl_res.get_json()['label']['color'] == '#0d6efd'

    other_board = KanbanBoard(title='Other Board', created_by=other.id, visibility='private')
    db.session.add(other_board)
    db.session.flush()
    other_act = KanbanActivity(board_id=other_board.id, user_id=other.id, action='board_created')
    db.session.add(other_act)
    db.session.commit()

    mark_res = client.post(
        f'/kanban/api/boards/{board.id}/notifications/mark_read',
        json={'activity_id': other_act.id},
    )
    assert mark_res.status_code == 404

    from app.models.settings import SystemSettings
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    db.session.add(SystemSettings(key='module_kanban', value='false'))
    db.session.commit()
    invalidate_system_settings_cache()

    pf_res = client.get('/kanban/api/portal-files')
    assert pf_res.status_code in (302, 403)
    if pf_res.status_code == 403:
        assert pf_res.get_json().get('code') == 'module_disabled'
