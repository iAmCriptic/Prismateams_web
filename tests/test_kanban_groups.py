from app import db
from app.models.kanban import (
    KanbanBoard,
    KanbanBoardMember,
    KanbanCard,
    KanbanCardGroup,
    KanbanList,
)
from app.models.user import User


def _make_user(email: str, first: str, last: str) -> User:
    u = User(
        email=email,
        first_name=first,
        last_name=last,
        is_active=True,
        is_admin=False,
        has_full_access=True,
        can_access_public=True,
        can_access_team=True,
        can_access_private=True,
        is_email_confirmed=True,
        notifications_enabled=True,
    )
    u.set_password('Password123!@#')
    db.session.add(u)
    db.session.flush()
    return u


def _login(client, email: str):
    client.post('/logout', follow_redirects=True)
    resp = client.post(
        '/login',
        data={'email': email, 'password': 'Password123!@#'},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302)


def test_kanban_group_lifecycle_and_card_assignment(app, client):
    alice = _make_user('alice_grp@example.com', 'Alice', 'Owner')
    bob = _make_user('bob_grp@example.com', 'Bob', 'Outsider')

    board = KanbanBoard(title='Group Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))

    lst1 = KanbanList(board_id=board.id, title='To Do', position=0)
    lst2 = KanbanList(board_id=board.id, title='Done', position=1)
    db.session.add_all([lst1, lst2])
    db.session.flush()

    c1 = KanbanCard(list_id=lst1.id, title='Card 1', position=0, created_by=alice.id)
    c2 = KanbanCard(list_id=lst1.id, title='Card 2', position=1, created_by=alice.id)
    db.session.add_all([c1, c2])
    db.session.commit()

    # Outsider cannot create a group
    _login(client, 'bob_grp@example.com')
    r_forbidden = client.post(
        f'/kanban/api/lists/{lst1.id}/groups',
        json={'title': 'Blocked'},
    )
    assert r_forbidden.status_code in (403, 404)

    # Owner creates a group via list menu endpoint
    _login(client, 'alice_grp@example.com')
    r_create = client.post(
        f'/kanban/api/lists/{lst1.id}/groups',
        json={'title': 'Sprint 1'},
    )
    assert r_create.status_code == 201
    grp1 = r_create.get_json()['group']
    assert grp1['title'] == 'Sprint 1'
    assert grp1['list_id'] == lst1.id
    assert grp1['is_collapsed'] is False

    # Create a group directly from a card (assigns card to new group)
    r_create_from_card = client.post(
        f'/kanban/api/lists/{lst1.id}/groups',
        json={'title': 'Sprint 2', 'card_id': c1.id},
    )
    assert r_create_from_card.status_code == 201
    payload2 = r_create_from_card.get_json()
    grp2 = payload2['group']
    assert payload2['card']['group_id'] == grp2['id']

    # Rename and collapse group
    r_patch = client.patch(
        f'/kanban/api/groups/{grp2["id"]}',
        json={'title': 'Sprint 2 (Archiv)', 'is_collapsed': True},
    )
    assert r_patch.status_code == 200
    updated_grp2 = r_patch.get_json()['group']
    assert updated_grp2['title'] == 'Sprint 2 (Archiv)'
    assert updated_grp2['is_collapsed'] is True

    # Expand group again
    r_expand = client.patch(
        f'/kanban/api/groups/{grp2["id"]}',
        json={'is_collapsed': False},
    )
    assert r_expand.status_code == 200
    assert r_expand.get_json()['group']['is_collapsed'] is False

    # Assign c2 to grp1 via card PATCH
    r_assign = client.patch(
        f'/kanban/api/cards/{c2.id}',
        json={'group_id': grp1['id']},
    )
    assert r_assign.status_code == 200
    assert r_assign.get_json()['card']['group_id'] == grp1['id']

    # Move c2 to grp2 via cards/move
    r_move = client.post(
        f'/kanban/api/boards/{board.id}/cards/move',
        json={'card_id': c2.id, 'list_id': lst1.id, 'group_id': grp2['id'], 'position': 0},
    )
    assert r_move.status_code == 200
    assert r_move.get_json()['card']['group_id'] == grp2['id']

    # Moving card to another list clears group_id
    r_move_other = client.post(
        f'/kanban/api/boards/{board.id}/cards/move',
        json={'card_id': c2.id, 'list_id': lst2.id, 'position': 0},
    )
    assert r_move_other.status_code == 200
    assert r_move_other.get_json()['card']['group_id'] is None

    # Cannot assign a group from lst1 to a card in lst2
    r_wrong_list = client.patch(
        f'/kanban/api/cards/{c2.id}',
        json={'group_id': grp1['id']},
    )
    assert r_wrong_list.status_code == 400

    # Deleting grp2 ungroups c1 without deleting c1
    r_del = client.delete(f'/kanban/api/groups/{grp2["id"]}')
    assert r_del.status_code == 200
    db.session.expire_all()
    assert db.session.get(KanbanCardGroup, grp2['id']) is None
    c1_db = db.session.get(KanbanCard, c1.id)
    assert c1_db is not None
    assert c1_db.group_id is None
