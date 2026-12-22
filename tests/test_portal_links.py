import pytest

from app import db
from app.models.kanban import KanbanAttachment, KanbanBoard, KanbanCard, KanbanList
from app.models.public_share import PublicShare
from app.models.user import User


@pytest.fixture
def portal_link_ctx(app):
    with app.app_context():
        owner = User(
            email='pl_owner@example.com',
            first_name='Owner',
            last_name='User',
            is_admin=False,
            is_active=True,
            has_full_access=True,
            is_email_confirmed=True,
        )
        owner.set_password('Password123!@#')
        other = User(
            email='pl_other@example.com',
            first_name='Other',
            last_name='User',
            is_admin=False,
            is_active=True,
            has_full_access=False,
            is_email_confirmed=True,
        )
        other.set_password('Password123!@#')
        db.session.add_all([owner, other])
        db.session.flush()

        host_board = KanbanBoard(
            title='Host Board',
            visibility='private',
            created_by=owner.id,
        )
        target_board = KanbanBoard(
            title='Marketing Board',
            visibility='private',
            created_by=owner.id,
        )
        db.session.add_all([host_board, target_board])
        db.session.flush()

        host_list = KanbanList(board_id=host_board.id, title='Todo', position=0)
        target_list = KanbanList(board_id=target_board.id, title='Backlog', position=0)
        db.session.add_all([host_list, target_list])
        db.session.flush()

        host_card = KanbanCard(list_id=host_list.id, title='Host Card', position=0, created_by=owner.id)
        target_card = KanbanCard(list_id=target_list.id, title='Launch Campaign', position=0, created_by=owner.id)
        db.session.add_all([host_card, target_card])
        db.session.commit()

        return {
            'owner_id': owner.id,
            'owner_email': owner.email,
            'other_email': other.email,
            'host_board_id': host_board.id,
            'host_card_id': host_card.id,
            'target_board_public_id': target_board.public_id,
            'target_card_id': target_card.id,
        }


def _login(client, email):
    client.post('/logout', follow_redirects=False)
    return client.post('/login', data={'email': email, 'password': 'Password123!@#'}, follow_redirects=True)


def test_fetch_url_title_resolves_portal_kanban_board_and_respects_permissions(client, portal_link_ctx):
    target_url = f"http://localhost/kanban/board/{portal_link_ctx['target_board_public_id']}"

    _login(client, portal_link_ctx['owner_email'])
    res = client.get(f'/kanban/api/fetch-url-title?url={target_url}')
    assert res.status_code == 200
    assert res.get_json()['title'] == 'Marketing Board'

    _login(client, portal_link_ctx['other_email'])
    res_other = client.get(f'/kanban/api/fetch-url-title?url={target_url}')
    assert res_other.status_code == 200
    assert res_other.get_json()['title'] == ''


def test_kanban_attachment_serializes_portal_board_and_card_links(client, portal_link_ctx):
    _login(client, portal_link_ctx['owner_email'])
    host_card_id = portal_link_ctx['host_card_id']
    target_pub = portal_link_ctx['target_board_public_id']
    target_card_id = portal_link_ctx['target_card_id']

    board_url = f'http://localhost/kanban/board/{target_pub}'
    res_board = client.post(
        f'/kanban/api/cards/{host_card_id}/attachments',
        json={'url': board_url, 'title': ''},
    )
    assert res_board.status_code == 201
    att_board = res_board.get_json()['attachment']
    assert att_board['is_portal_link'] is True
    assert att_board['portal_link_access'] is True
    assert att_board['portal_icon'] == 'bi-kanban'
    assert att_board['portal_module'] == 'kanban'
    assert att_board['filename'] == 'Marketing Board'
    assert att_board['favicon_url'] is None
    assert att_board['portal_subtitle']

    card_url = f'http://localhost/kanban/board/{target_pub}?card={target_card_id}'
    res_card = client.post(
        f'/kanban/api/cards/{host_card_id}/attachments',
        json={'url': card_url, 'title': ''},
    )
    assert res_card.status_code == 201
    att_card = res_card.get_json()['attachment']
    assert att_card['is_portal_link'] is True
    assert att_card['portal_link_access'] is True
    assert att_card['filename'] == 'Launch Campaign'
    assert 'Marketing Board' in att_card['portal_subtitle']


def test_portal_link_attachment_hidden_on_public_share(client, portal_link_ctx, app):
    owner_id = portal_link_ctx['owner_id']
    host_board_id = portal_link_ctx['host_board_id']
    host_card_id = portal_link_ctx['host_card_id']
    target_pub = portal_link_ctx['target_board_public_id']

    with app.app_context():
        att = KanbanAttachment(
            card_id=host_card_id,
            filename='link',
            original_filename='Marketing Board',
            mime_type='text/uri-list',
            storage_path='',
            url=f'http://localhost/kanban/board/{target_pub}',
            uploaded_by=owner_id,
        )
        share = PublicShare(
            token='portal-link-share-token-1',
            resource_type='kanban_board',
            resource_id=str(host_board_id),
            mode='view',
            created_by=owner_id,
        )
        db.session.add_all([att, share])
        db.session.commit()

    card_res = client.get(f'/kanban/api/cards/{host_card_id}?share_token=portal-link-share-token-1')
    assert card_res.status_code == 200
    card_payload = card_res.get_json()
    atts = (card_payload.get('card') or card_payload)['attachments']
    assert len(atts) == 1
    assert atts[0]['is_portal_link'] is True
    assert atts[0]['portal_link_access'] is False
    assert atts[0]['url'] == '#'
    assert atts[0]['filename'] != 'Marketing Board'


def test_link_preview_resolves_portal_board(client, portal_link_ctx, app):
    target_url = f"http://localhost/kanban/board/{portal_link_ctx['target_board_public_id']}"

    _login(client, portal_link_ctx['owner_email'])
    res = client.post('/files/link-preview', json={'url': target_url})
    assert res.status_code == 200
    data = res.get_json()
    assert data['ok'] is True
    assert data['kind'] == 'internal'
    assert data['title'] == 'Marketing Board'
    assert data['icon'] == 'bi-kanban'

    from flask_login import login_user
    from app.utils.link_preview import build_link_preview

    with app.test_request_context('/files/link-preview', base_url='http://localhost'):
        other = User.query.filter_by(email=portal_link_ctx['other_email']).first()
        login_user(other)
        data_other = build_link_preview(target_url)
        assert data_other['ok'] is False
        assert data_other['error'] == 'forbidden'
