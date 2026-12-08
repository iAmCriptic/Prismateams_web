import pytest
from app import db
from app.models.kanban import KanbanBoard, KanbanBoardMember
from app.models.user import User
from app.models.team import Team, TeamMember


@pytest.fixture
def kanban_users_and_boards(app):
    user1 = User(
        email='owner@example.com',
        first_name='Owner',
        last_name='User',
        is_active=True,
        is_admin=False,
        has_full_access=True,
        is_email_confirmed=True,
    )
    user1.set_password('Password123!@#')

    user2 = User(
        email='collaborator@example.com',
        first_name='Collab',
        last_name='User',
        is_active=True,
        is_admin=False,
        has_full_access=True,
        is_email_confirmed=True,
    )
    user2.set_password('Password123!@#')

    db.session.add_all([user1, user2])
    db.session.commit()

    private_board = KanbanBoard(
        title='Private Project Board',
        created_by=user1.id,
        visibility='private',
    )
    db.session.add(private_board)
    db.session.flush()

    db.session.add(KanbanBoardMember(board_id=private_board.id, user_id=user1.id, role='owner'))

    team = Team(name='Test Team', leader_id=user1.id)
    db.session.add(team)
    db.session.flush()

    team_board = KanbanBoard(
        title='Team Project Board',
        created_by=user1.id,
        visibility='team',
        team_id=team.id,
    )
    db.session.add(team_board)
    db.session.flush()

    db.session.add(KanbanBoardMember(board_id=team_board.id, user_id=user1.id, role='owner'))
    db.session.commit()

    return user1, user2, private_board, team_board, team


def _login(client, email, password='Password123!@#'):
    return client.post('/login', data={
        'email': email,
        'password': password
    }, follow_redirects=True)


def test_candidate_users_and_sharing_private_board(client, kanban_users_and_boards):
    user1, user2, private_board, team_board, team = kanban_users_and_boards

    # Log in as board owner
    _login(client, user1.email)

    # 1. Fetch candidate users - previously crashed with AttributeError: 'User' object has no attribute 'username'
    resp = client.get(f'/kanban/api/boards/{private_board.id}/candidate_users')
    assert resp.status_code == 200
    data = resp.get_json()
    assert 'users' in data
    user_ids = [u['id'] for u in data['users']]
    assert user2.id in user_ids

    # 2. Share private board with user2
    share_resp = client.post(
        f'/kanban/api/boards/{private_board.id}/members',
        json={'user_id': user2.id, 'role': 'member'},
    )
    assert share_resp.status_code == 200
    share_data = share_resp.get_json()
    assert share_data.get('success') is True
    member_ids = [m['id'] for m in share_data.get('members', [])]
    assert user2.id in member_ids

    # 3. Log out and log in as user2
    client.post('/logout', follow_redirects=True)
    _login(client, user2.email)

    # User2 should now be able to view the private board
    view_resp = client.get(f'/kanban/board/{private_board.id}')
    assert view_resp.status_code == 200

    # User2 should see members
    members_resp = client.get(f'/kanban/api/boards/{private_board.id}/members')
    assert members_resp.status_code == 200


def test_sharing_team_board(client, kanban_users_and_boards):
    user1, user2, private_board, team_board, team = kanban_users_and_boards

    _login(client, user1.email)

    # Candidate users for team board
    resp = client.get(f'/kanban/api/boards/{team_board.id}/candidate_users')
    assert resp.status_code == 200
    data = resp.get_json()
    assert any(u['id'] == user2.id for u in data['users'])

    # Share team board with user2 (who is not in team)
    share_resp = client.post(
        f'/kanban/api/boards/{team_board.id}/members',
        json={'user_id': user2.id, 'role': 'member'},
    )
    assert share_resp.status_code == 200

    # Log out and log in as user2
    client.post('/logout', follow_redirects=True)
    _login(client, user2.email)

    # User2 should now be able to view the team board
    view_resp = client.get(f'/kanban/board/{team_board.id}')
    assert view_resp.status_code == 200

    # User2 is an invited member (not in team), so user2 CANNOT manage the board
    patch_resp = client.patch(
        f'/kanban/api/boards/{team_board.id}',
        json={'background': 'coral'},
    )
    assert patch_resp.status_code == 403


def test_team_member_can_manage_team_board(client, app, kanban_users_and_boards):
    user1, user2, private_board, team_board, team = kanban_users_and_boards

    # Add user3 to the team
    with app.app_context():
        user3 = User(
            email='team_member@example.com',
            first_name='Team',
            last_name='Member',
            is_active=True,
            is_admin=False,
            has_full_access=True,
            is_email_confirmed=True,
        )
        user3.set_password('Password123!@#')
        db.session.add(user3)
        db.session.flush()

        db.session.add(TeamMember(team_id=team.id, user_id=user3.id))
        db.session.commit()
        user3_id = user3.id
        user3_email = user3.email

    _login(client, user3_email)

    # Team member CAN view team board
    view_resp = client.get(f'/kanban/board/{team_board.id}')
    assert view_resp.status_code == 200

    # Team member CAN manage team board (e.g. change background)
    patch_resp = client.patch(
        f'/kanban/api/boards/{team_board.id}',
        json={'background': 'slate'},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.get_json().get('board', {}).get('background') == 'slate'


def test_public_board_permissions(client, app, kanban_users_and_boards):
    user1, user2, private_board, team_board, team = kanban_users_and_boards

    with app.app_context():
        public_board = KanbanBoard(
            title='Public Company Board',
            created_by=user1.id,
            visibility='public',
        )
        db.session.add(public_board)
        db.session.flush()

        user4 = User(
            email='random_user@example.com',
            first_name='Random',
            last_name='PortalUser',
            is_active=True,
            is_admin=False,
            has_full_access=True,
            is_email_confirmed=True,
        )
        user4.set_password('Password123!@#')
        db.session.add(user4)
        db.session.commit()
        pub_id = public_board.id
        u4_id = user4.id
        u4_email = user4.email

    # User2 is not invited to public board: as a portal user, user2 CAN manage (change color, invite)
    _login(client, user2.email)
    view_resp = client.get(f'/kanban/board/{pub_id}')
    assert view_resp.status_code == 200

    patch_resp = client.patch(
        f'/kanban/api/boards/{pub_id}',
        json={'background': 'emerald'},
    )
    assert patch_resp.status_code == 200

    # User2 invites user4 as a restricted 'member'
    share_resp = client.post(
        f'/kanban/api/boards/{pub_id}/members',
        json={'user_id': u4_id, 'role': 'member'},
    )
    assert share_resp.status_code == 200

    # Log in as user4 (who was explicitly invited with role 'member')
    client.post('/logout', follow_redirects=True)
    _login(client, u4_email)

    # user4 can view public board
    v4 = client.get(f'/kanban/board/{pub_id}')
    assert v4.status_code == 200

    # user4 is an invited member and CANNOT manage (cannot change background)
    p4 = client.patch(
        f'/kanban/api/boards/{pub_id}',
        json={'background': 'ocean'},
    )
    assert p4.status_code == 403


def test_board_security_enumeration_protection(client, app, kanban_users_and_boards):
    user1, user2, private_board, team, team_board = kanban_users_and_boards

    # Verify private_board has a non-sequential public_id
    assert private_board.public_id is not None
    assert len(private_board.public_id) >= 12

    # User2 logs in (has no access to private_board)
    _login(client, user2.email)

    # 1. Accessing private board by numeric id or public_id gives 404 (no existence disclosure, no 403, no 302)
    resp = client.get(f'/kanban/board/{private_board.id}')
    assert resp.status_code == 404

    resp_public = client.get(f'/kanban/board/{private_board.public_id}')
    assert resp_public.status_code == 404

    resp_api = client.get(f'/kanban/api/boards/{private_board.id}')
    assert resp_api.status_code == 404

    resp_api_pub = client.get(f'/kanban/api/boards/{private_board.public_id}')
    assert resp_api_pub.status_code == 404

    # 2. Non-existent board gives 404 (indistinguishable from unauthorized board)
    resp_fake = client.get('/kanban/board/nonexistent999999')
    assert resp_fake.status_code == 404

    # 3. User1 (authorized owner) logs in
    client.post('/logout', follow_redirects=True)
    _login(client, user1.email)

    # Authorized user can access by public_id
    resp_owner_pub = client.get(f'/kanban/board/{private_board.public_id}')
    assert resp_owner_pub.status_code == 200

    # Authorized user can also access by legacy numeric id
    resp_owner_num = client.get(f'/kanban/board/{private_board.id}')
    assert resp_owner_num.status_code == 200


def test_admin_board_access_restricted_to_own_teams(client, app, kanban_users_and_boards):
    """Admins must not automatically access other users' private boards or non-member team boards."""
    from app.utils.kanban_access import (
        accessible_boards_query,
        can_edit_board,
        can_manage_board,
        can_view_board,
    )

    user1, user2, private_board, team_board, other_team = kanban_users_and_boards

    with app.app_context():
        admin_user = User(
            email='admin_kanban@example.com',
            first_name='Admin',
            last_name='Kanban',
            is_active=True,
            is_admin=True,
            has_full_access=True,
            is_email_confirmed=True,
        )
        admin_user.set_password('Password123!@#')
        db.session.add(admin_user)
        db.session.flush()

        own_team = Team(name='Admin Own Team', leader_id=user2.id)
        db.session.add(own_team)
        db.session.flush()
        db.session.add(TeamMember(team_id=own_team.id, user_id=admin_user.id))

        own_team_board = KanbanBoard(
            title='Admin Team Board',
            created_by=user2.id,
            visibility='team',
            team_id=own_team.id,
        )
        public_board = KanbanBoard(
            title='Company Public Board',
            created_by=user1.id,
            visibility='public',
        )
        db.session.add_all([own_team_board, public_board])
        db.session.commit()

        admin_id = admin_user.id
        own_team_board_id = own_team_board.id
        public_board_id = public_board.id

        # Helper-level checks
        assert can_view_board(admin_user, private_board) is False
        assert can_edit_board(admin_user, private_board) is False
        assert can_manage_board(admin_user, private_board) is False

        assert can_view_board(admin_user, team_board) is False
        assert can_edit_board(admin_user, team_board) is False
        assert can_manage_board(admin_user, team_board) is False

        assert can_view_board(admin_user, own_team_board) is True
        assert can_edit_board(admin_user, own_team_board) is True
        assert can_manage_board(admin_user, own_team_board) is True

        assert can_view_board(admin_user, public_board) is True

        visible_ids = {b.id for b in accessible_boards_query(admin_user).all()}
        assert private_board.id not in visible_ids
        assert team_board.id not in visible_ids
        assert own_team_board_id in visible_ids
        assert public_board_id in visible_ids

    _login(client, 'admin_kanban@example.com')

    # Admin cannot view or modify other user's private board
    assert client.get(f'/kanban/board/{private_board.id}').status_code == 404
    assert client.get(f'/kanban/api/boards/{private_board.id}').status_code == 404
    assert client.patch(f'/kanban/api/boards/{private_board.id}', json={'background': 'coral'}).status_code == 404

    # Admin cannot view or modify non-member team board
    assert client.get(f'/kanban/board/{team_board.id}').status_code == 404
    assert client.get(f'/kanban/api/boards/{team_board.id}').status_code == 404
    assert client.patch(f'/kanban/api/boards/{team_board.id}', json={'background': 'coral'}).status_code == 404

    # Admin CAN view and manage board of their own team
    assert client.get(f'/kanban/board/{own_team_board_id}').status_code == 200
    patch_own = client.patch(f'/kanban/api/boards/{own_team_board_id}', json={'background': 'slate'})
    assert patch_own.status_code == 200
    assert patch_own.get_json().get('board', {}).get('background') == 'slate'

    # Closed non-member team board must also remain inaccessible (including SSE)
    with app.app_context():
        from datetime import datetime
        b = KanbanBoard.query.get(team_board.id)
        b.closed_at = datetime.utcnow()
        db.session.commit()

    assert client.get(f'/kanban/board/{team_board.id}').status_code == 404
    assert client.get(f'/sse/events/kanban/{team_board.id}').status_code == 403


def test_external_card_and_list_sharing_isolation(client, app, kanban_users_and_boards):
    from app.models.kanban import KanbanList, KanbanCard

    user1, _user2, private_board, _team_board, _team = kanban_users_and_boards
    with app.app_context():
        lst1 = KanbanList(board_id=private_board.id, title='Publicized List', position=0)
        lst2 = KanbanList(board_id=private_board.id, title='Secret List', position=1)
        db.session.add_all([lst1, lst2])
        db.session.flush()
        card1 = KanbanCard(list_id=lst1.id, title='Shared Card Alpha', position=0, created_by=user1.id)
        card2 = KanbanCard(list_id=lst1.id, title='Sibling Secret Card', position=1, created_by=user1.id)
        card3 = KanbanCard(list_id=lst2.id, title='Other List Secret Card', position=0, created_by=user1.id)
        db.session.add_all([card1, card2, card3])
        db.session.commit()
        lst1_id, lst2_id = lst1.id, lst2.id
        card1_id, card2_id, card3_id = card1.id, card2.id, card3.id

    _login(client, user1.email)

    # Create a card share (edit mode) and a list share (view mode)
    r_card = client.post(
        f'/kanban/api/boards/{private_board.id}/shares',
        json={'scope': f'card:{card1_id}', 'mode': 'edit'},
    )
    assert r_card.status_code == 201
    card_share = r_card.get_json()['share']
    assert card_share['scope'] == 'card'
    assert card_share['scope_id'] == card1_id
    assert card_share['scope_title'] == 'Shared Card Alpha'

    r_list = client.post(
        f'/kanban/api/boards/{private_board.id}/shares',
        json={'scope': 'list', 'scope_id': lst1_id, 'mode': 'view'},
    )
    assert r_list.status_code == 201
    list_share = r_list.get_json()['share']
    assert list_share['scope'] == 'list'
    assert list_share['scope_id'] == lst1_id
    assert list_share['scope_title'] == 'Publicized List'

    # Central overview lists both
    r_all = client.get(f'/kanban/api/boards/{private_board.id}/shares')
    assert r_all.status_code == 200
    scopes = {(s['scope'], s['scope_id']) for s in r_all.get_json()['shares']}
    assert ('card', card1_id) in scopes
    assert ('list', lst1_id) in scopes

    # Logout to act as anonymous guest
    client.post('/logout', follow_redirects=True)

    # 1. Guest opens Card Share
    resp = client.get(card_share['share_url'])
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Shared Card Alpha' in html
    assert 'Sibling Secret Card' not in html
    assert 'Secret List' not in html
    assert 'Private Project Board' not in html

    # Card guest CANNOT access board, other cards, or create cards in list
    assert client.get(f'/kanban/api/boards/{private_board.id}').status_code in (401, 403, 404)
    assert client.get(f'/kanban/api/cards/{card2_id}').status_code in (401, 403, 404)
    assert client.get(f'/kanban/api/cards/{card3_id}').status_code in (401, 403, 404)
    assert client.post(f'/kanban/api/lists/{lst1_id}/cards', json={'title': 'Intruder'}).status_code in (401, 403, 404)

    # Card guest CAN view & edit ONLY card1
    assert client.get(f'/kanban/api/cards/{card1_id}').status_code == 200
    patch_card = client.patch(f'/kanban/api/cards/{card1_id}', json={'title': 'Shared Card Updated'})
    assert patch_card.status_code == 200
    assert patch_card.get_json()['card']['title'] == 'Shared Card Updated'

    # 2. Guest opens List Share (view mode)
    resp_list = client.get(list_share['share_url'])
    assert resp_list.status_code == 200
    html_list = resp_list.get_data(as_text=True)
    assert 'Publicized List' in html_list
    assert 'Shared Card Updated' in html_list
    assert 'Sibling Secret Card' in html_list
    assert 'Secret List' not in html_list
    assert 'Other List Secret Card' not in html_list
    assert 'Private Project Board' not in html_list

    # List guest CANNOT access board or cards in other lists, and cannot edit in view mode
    assert client.get(f'/kanban/api/boards/{private_board.id}').status_code in (401, 403, 404)
    assert client.get(f'/kanban/api/cards/{card3_id}').status_code in (401, 403, 404)
    assert client.post(f'/kanban/api/lists/{lst1_id}/cards', json={'title': 'Blocked'}).status_code == 403
    assert client.get(f'/kanban/api/cards/{card2_id}').status_code == 200


def test_list_new_cards_position_top_and_bottom(client, app, kanban_users_and_boards):
    from app.models.kanban import KanbanList, KanbanCard

    user1, _user2, private_board, _team_board, _team = kanban_users_and_boards
    with app.app_context():
        lst = KanbanList(board_id=private_board.id, title='Ordered List', position=0)
        db.session.add(lst)
        db.session.commit()
        lst_id = lst.id

    _login(client, user1.email)

    # Default is bottom
    r1 = client.post(f'/kanban/api/lists/{lst_id}/cards', json={'title': 'First'})
    r2 = client.post(f'/kanban/api/lists/{lst_id}/cards', json={'title': 'Second'})
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.get_json()['card']['position'] < r2.get_json()['card']['position']

    # Switch list preference to 'top'
    r_pref = client.patch(f'/kanban/api/lists/{lst_id}', json={'new_cards_position': 'top'})
    assert r_pref.status_code == 200
    assert r_pref.get_json()['list']['new_cards_position'] == 'top'

    # New card goes to position 0 (top)
    r3 = client.post(f'/kanban/api/lists/{lst_id}/cards', json={'title': 'Newest Top'})
    assert r3.status_code == 201
    assert r3.get_json()['card']['position'] == 0

    with app.app_context():
        ordered_titles = [
            c.title for c in KanbanCard.query.filter_by(list_id=lst_id).order_by(KanbanCard.position.asc()).all()
        ]
        assert ordered_titles == ['Newest Top', 'First', 'Second']


def test_shared_board_avatar_urls_and_serving(client, app, kanban_users_and_boards, tmp_path):
    import os
    from app.models.kanban import KanbanList, KanbanCard, KanbanCardAssignee

    user1, user2, private_board, _team_board, _team = kanban_users_and_boards
    pic_dir = tmp_path / 'uploads' / 'profile_pics'
    pic_dir.mkdir(parents=True, exist_ok=True)
    pic_file = pic_dir / 'u1_avatar.png'
    pic_bytes = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
    pic_file.write_bytes(pic_bytes)

    with app.app_context():
        app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
        u1 = User.query.get(user1.id)
        u1.profile_picture = 'u1_avatar.png'
        lst = KanbanList(board_id=private_board.id, title='L1', position=0)
        db.session.add(lst)
        db.session.flush()
        card = KanbanCard(list_id=lst.id, title='C1', position=0, created_by=user1.id)
        db.session.add(card)
        db.session.flush()
        db.session.add(KanbanCardAssignee(card_id=card.id, user_id=user1.id))
        db.session.commit()

    _login(client, user1.email)
    res_share = client.post(f'/kanban/api/boards/{private_board.id}/shares', json={'scope': 'board', 'mode': 'view'})
    assert res_share.status_code == 201
    token = res_share.get_json()['share']['share_url'].rstrip('/').split('/')[-1]

    # Log out so we test as an unauthenticated external guest
    client.post('/logout', follow_redirects=True)

    page = client.get(f'/kanban/share/{token}')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert f'/kanban/share/{token}/avatar/{user1.id}' in html
    assert '/settings/profile-picture/u1_avatar.png' not in html

    av_resp = client.get(f'/kanban/share/{token}/avatar/{user1.id}')
    assert av_resp.status_code == 200
    assert av_resp.data == pic_bytes

    # Non-member user avatar must not be exposed via this share token
    av_other = client.get(f'/kanban/share/{token}/avatar/{user2.id}')
    assert av_other.status_code == 404


def test_board_public_share_globe_flag(client, app, kanban_users_and_boards):
    user1, _user2, private_board, _team_board, _team = kanban_users_and_boards
    _login(client, user1.email)

    b0 = client.get(f'/kanban/api/boards/{private_board.id}').get_json()
    assert b0['has_public_board_share'] is False

    s = client.post(f'/kanban/api/boards/{private_board.id}/shares', json={'scope': 'board', 'mode': 'view'})
    assert s.status_code == 201
    share_id = s.get_json()['share']['id']

    b1 = client.get(f'/kanban/api/boards/{private_board.id}').get_json()
    assert b1['has_public_board_share'] is True

    d = client.delete(f'/kanban/api/boards/{private_board.id}/shares/{share_id}')
    assert d.status_code == 200

    b2 = client.get(f'/kanban/api/boards/{private_board.id}').get_json()
    assert b2['has_public_board_share'] is False


def test_kanban_attachment_direct_sharing(client, app, kanban_users_and_boards, tmp_path):
    from app.models.kanban import KanbanList, KanbanCard, KanbanAttachment

    user1, _user2, private_board, _team_board, _team = kanban_users_and_boards
    att_file = tmp_path / 'sample.txt'
    att_file.write_bytes(b'hello kanban share')

    with app.app_context():
        lst = KanbanList(board_id=private_board.id, title='L1', position=0)
        db.session.add(lst)
        db.session.flush()
        card = KanbanCard(list_id=lst.id, title='C1', position=0, created_by=user1.id)
        db.session.add(card)
        db.session.flush()
        att = KanbanAttachment(
            card_id=card.id,
            filename='sample.txt',
            original_filename='sample.txt',
            mime_type='text/plain',
            file_size=18,
            storage_path=str(att_file),
            uploaded_by=user1.id,
        )
        db.session.add(att)
        db.session.commit()
        att_id = att.id

    _login(client, user1.email)
    create_resp = client.post(f'/kanban/api/attachments/{att_id}/shares', json={})
    assert create_resp.status_code == 201
    share_data = create_resp.get_json()['share']
    share_id = share_data['id']
    token = share_data['share_url'].rstrip('/').split('/')[-1]

    list_resp = client.get(f'/kanban/api/attachments/{att_id}/shares')
    assert list_resp.status_code == 200
    assert len(list_resp.get_json()['shares']) == 1

    # Unauthenticated guest can view and download the shared attachment
    client.post('/logout', follow_redirects=True)
    view_resp = client.get(f'/kanban/share/file/{token}')
    assert view_resp.status_code == 200
    assert 'sample.txt' in view_resp.get_data(as_text=True)

    dl_resp = client.get(f'/kanban/share/file/{token}?download=1')
    assert dl_resp.status_code == 200
    assert dl_resp.data == b'hello kanban share'

    raw_resp = client.get(f'/kanban/share/file/{token}?raw=1')
    assert raw_resp.status_code == 200
    assert raw_resp.data == b'hello kanban share'

    # Delete share as owner
    _login(client, user1.email)
    del_resp = client.delete(f'/kanban/api/attachments/{att_id}/shares/{share_id}')
    assert del_resp.status_code == 200

    client.post('/logout', follow_redirects=True)
    gone_resp = client.get(f'/kanban/share/file/{token}')
    assert gone_resp.status_code == 404




