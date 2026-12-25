import os
import tempfile

from app import db
from app.models.comment import Comment
from app.models.kanban import (
    KanbanActivity,
    KanbanAttachment,
    KanbanBoard,
    KanbanBoardMember,
    KanbanBoardNotificationPreference,
    KanbanCard,
    KanbanCardAssignee,
    KanbanCardLabel,
    KanbanChecklist,
    KanbanChecklistItem,
    KanbanLabel,
    KanbanList,
)
from app.models.notification import NotificationLog
from app.models.user import User
from app.utils.notifications import send_comment_notification, send_kanban_notification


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
    resp = client.post(
        '/login',
        data={'email': email, 'password': 'Password123!@#'},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302)


def test_board_notification_filter_modes(app, client):
    alice = _make_user('alice_nf@example.com', 'Alice', 'Admin')
    bob = _make_user('bob_nf@example.com', 'Bob', 'Member')
    board = KanbanBoard(title='Filter Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=bob.id, role='member'))
    lst = KanbanList(board_id=board.id, title='To Do', position=0)
    db.session.add(lst)
    db.session.flush()

    card_unassigned = KanbanCard(list_id=lst.id, title='Other Card', position=0, created_by=alice.id)
    card_assigned = KanbanCard(list_id=lst.id, title='Bob Card', position=1, created_by=alice.id)
    db.session.add_all([card_unassigned, card_assigned])
    db.session.flush()
    db.session.add(KanbanCardAssignee(card_id=card_assigned.id, user_id=bob.id))
    cl = KanbanChecklist(card_id=card_unassigned.id, title='CL', position=0)
    db.session.add(cl)
    db.session.flush()
    cl_item = KanbanChecklistItem(checklist_id=cl.id, text='Check item', position=0)
    db.session.add(cl_item)
    db.session.commit()

    # Bob sets mode = 'mentions_checklist' via API
    _login(client, 'bob_nf@example.com')
    r = client.patch(
        f'/kanban/api/boards/{board.id}/notification-preference',
        json={'mode': 'mentions_checklist'},
    )
    assert r.status_code == 200
    assert r.get_json()['mode'] == 'mentions_checklist'

    # Unassigned card change -> suppressed for Bob
    sent = send_kanban_notification(board.id, alice.id, 'change', card_unassigned.id)
    assert sent == 0
    # Assigned card change -> also suppressed in mentions_checklist
    sent = send_kanban_notification(board.id, alice.id, 'change', card_assigned.id)
    assert sent == 0
    # Checklist assignment to Bob -> allowed!
    sent = send_kanban_notification(
        board.id,
        alice.id,
        'checklist',
        card_unassigned.id,
        detail=cl_item.text,
        target_user_ids={bob.id},
        is_checklist_assignment=True,
    )
    assert sent == 1

    # Comment mention on unassigned card -> allowed!
    c_mention = Comment(
        content_type='kanban_card',
        content_id=card_unassigned.id,
        author_id=alice.id,
        content='Hi @Bob Member',
    )
    db.session.add(c_mention)
    db.session.flush()
    assert send_comment_notification(c_mention, event_kind='mention', target_user_id=bob.id, actor=alice) is True

    # Switch Bob to 'assigned' mode
    r = client.patch(
        f'/kanban/api/boards/{board.id}/notification-preference',
        json={'mode': 'assigned'},
    )
    assert r.status_code == 200
    # Unassigned card change -> suppressed
    assert send_kanban_notification(board.id, alice.id, 'change', card_unassigned.id) == 0
    # Assigned card change -> allowed!
    assert send_kanban_notification(board.id, alice.id, 'change', card_assigned.id) == 1

    # Verify NotificationLog entries exist only for allowed notifications
    logs = NotificationLog.query.filter_by(user_id=bob.id).all()
    assert len(logs) == 3

    # Verify board-internal bell (KanbanActivity) still logs everything when Alice edits
    _login(client, 'alice_nf@example.com')
    r_upd = client.patch(
        f'/kanban/api/cards/{card_unassigned.id}',
        json={'title': 'Updated Other Card'},
    )
    assert r_upd.status_code == 200
    assert KanbanActivity.query.filter_by(board_id=board.id, card_id=card_unassigned.id).count() >= 1


def test_empty_checklist_title_defaults_to_checkliste(app, client):
    alice = _make_user('alice_cl@example.com', 'Alice', 'CL')
    board = KanbanBoard(title='CL Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    lst = KanbanList(board_id=board.id, title='L1', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='Card 1', position=0, created_by=alice.id)
    db.session.add(card)
    db.session.commit()

    _login(client, 'alice_cl@example.com')
    r1 = client.post(f'/kanban/api/cards/{card.id}/checklists', json={'title': ''})
    assert r1.status_code == 201
    assert r1.get_json()['card']['checklists'][0]['title'] == 'Checkliste'

    r2 = client.post(f'/kanban/api/cards/{card.id}/checklists', json={'title': '   '})
    assert r2.status_code == 201
    assert r2.get_json()['card']['checklists'][1]['title'] == 'Checkliste'


def test_copy_and_move_checklist_card_list_board(app, client, tmp_path):
    alice = _make_user('alice_tr@example.com', 'Alice', 'Transfer')
    board1 = KanbanBoard(title='Board 1', created_by=alice.id, visibility='private')
    board2 = KanbanBoard(title='Board 2', created_by=alice.id, visibility='private')
    db.session.add_all([board1, board2])
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board1.id, user_id=alice.id, role='owner'))
    db.session.add(KanbanBoardMember(board_id=board2.id, user_id=alice.id, role='owner'))

    l1 = KanbanList(board_id=board1.id, title='List A', position=0)
    l2 = KanbanList(board_id=board2.id, title='List B', position=0)
    db.session.add_all([l1, l2])
    db.session.flush()

    lbl = KanbanLabel(board_id=board1.id, name='Urgent', color='#dc3545', position=0)
    db.session.add(lbl)
    db.session.flush()

    card1 = KanbanCard(list_id=l1.id, title='Original Card', description='Desc', position=0, created_by=alice.id)
    card2 = KanbanCard(list_id=l2.id, title='Target Card', position=0, created_by=alice.id)
    db.session.add_all([card1, card2])
    db.session.flush()
    db.session.add(KanbanCardLabel(card_id=card1.id, label_id=lbl.id))
    db.session.add(KanbanCardAssignee(card_id=card1.id, user_id=alice.id))

    cl = KanbanChecklist(card_id=card1.id, title='Steps', position=0)
    db.session.add(cl)
    db.session.flush()
    db.session.add(KanbanChecklistItem(checklist_id=cl.id, text='Step 1', done=True, position=0))

    src_file = tmp_path / 'spec.docx'
    src_file.write_bytes(b'PK-dummy-docx')
    att = KanbanAttachment(
        card_id=card1.id,
        filename='spec.docx',
        original_filename='spec.docx',
        mime_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        file_size=13,
        storage_path=str(src_file),
        uploaded_by=alice.id,
    )
    db.session.add(att)
    db.session.add(Comment(content_type='kanban_card', content_id=card1.id, author_id=alice.id, content='Nice card'))
    db.session.commit()

    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    _login(client, 'alice_tr@example.com')

    # 1. Copy checklist to card2 on board2
    r_cl_copy = client.post(f'/kanban/api/checklists/{cl.id}/copy', json={'target_card_id': card2.id})
    assert r_cl_copy.status_code == 201
    assert len(r_cl_copy.get_json()['card']['checklists']) == 1

    # 2. Copy card1 to list l2 on board2
    r_card_copy = client.post(
        f'/kanban/api/cards/{card1.id}/copy',
        json={'target_list_id': l2.id, 'title': 'Copied Card'},
    )
    assert r_card_copy.status_code == 201
    copied_card_id = r_card_copy.get_json()['card']['id']
    copied_card = db.session.get(KanbanCard, copied_card_id)
    assert copied_card.title == 'Copied Card'
    assert copied_card.description == 'Desc'
    assert len(copied_card.checklists) == 1
    assert len(copied_card.attachments) == 1
    assert copied_card.attachments[0].storage_path != str(src_file)
    assert os.path.isfile(copied_card.attachments[0].storage_path)
    assert Comment.query.filter_by(content_type='kanban_card', content_id=copied_card.id).count() == 1

    # 3. Move checklist from card1 to card2
    r_cl_move = client.post(f'/kanban/api/checklists/{cl.id}/move', json={'target_card_id': card2.id})
    assert r_cl_move.status_code == 200
    assert len(r_cl_move.get_json()['card']['checklists']) == 2

    # 4. Copy list l1 to board2
    r_list_copy = client.post(
        f'/kanban/api/lists/{l1.id}/copy',
        json={'target_board_id': board2.id, 'title': 'List A Copy'},
    )
    assert r_list_copy.status_code == 201
    assert len(r_list_copy.get_json()['list']['cards']) == 1

    # 5. Move list l1 to board2
    r_list_move = client.post(f'/kanban/api/lists/{l1.id}/move', json={'target_board_id': board2.id})
    assert r_list_move.status_code == 200
    assert db.session.get(KanbanList, l1.id).board_id == board2.id

    # 6. Copy board2
    r_board_copy = client.post(f'/kanban/api/boards/{board2.id}/copy', json={'title': 'Board 2 Clone'})
    assert r_board_copy.status_code == 201
    cloned_board_id = r_board_copy.get_json()['board']['id']
    cloned_board = db.session.get(KanbanBoard, cloned_board_id)
    assert cloned_board.title == 'Board 2 Clone'
    assert len(cloned_board.lists) == 3

    # 7. Move board2 visibility
    r_board_move = client.post(f'/kanban/api/boards/{board2.id}/move', json={'visibility': 'public'})
    assert r_board_move.status_code == 200
    assert db.session.get(KanbanBoard, board2.id).visibility == 'public'


def test_eurooffice_kanban_attachments_docx_pptx_pdf(app, client, tmp_path):
    alice = _make_user('alice_oo@example.com', 'Alice', 'OO')
    board = KanbanBoard(title='OO Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    lst = KanbanList(board_id=board.id, title='Docs', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='Office Card', position=0, created_by=alice.id)
    db.session.add(card)
    db.session.flush()

    created_atts = []
    for fname, mime in [
        ('report.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
        ('deck.pptx', 'application/vnd.openxmlformats-officedocument.presentationml.presentation'),
        ('manual.pdf', 'application/pdf'),
    ]:
        p = tmp_path / fname
        p.write_bytes(b'dummy-content')
        att = KanbanAttachment(
            card_id=card.id,
            filename=fname,
            original_filename=fname,
            mime_type=mime,
            file_size=13,
            storage_path=str(p),
            uploaded_by=alice.id,
        )
        db.session.add(att)
        created_atts.append(att)
    db.session.commit()

    app.config['ONLYOFFICE_ENABLED'] = True
    _login(client, 'alice_oo@example.com')

    r_card = client.get(f'/kanban/api/cards/{card.id}')
    assert r_card.status_code == 200
    card_json = r_card.get_json()
    atts = card_json.get('attachments') if 'attachments' in card_json else card_json['card']['attachments']
    assert len(atts) == 3
    for a in atts:
        assert a['onlyoffice_enabled'] is True
        assert a['is_office'] is True
        assert a['onlyoffice_url'] and ('/edit-eurooffice' in a['onlyoffice_url'] or '/edit-onlyoffice' in a['onlyoffice_url'])

    for att in created_atts:
        r_oo = client.get(f'/kanban/attachments/{att.id}/edit-onlyoffice')
        assert r_oo.status_code == 200


def test_card_template_mark_and_copy_resets_template_flag(app, client):
    alice = _make_user('alice_tpl@example.com', 'Alice', 'Tpl')
    board = KanbanBoard(title='Tpl Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    lst = KanbanList(board_id=board.id, title='Vorlagen', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='MEETING', position=0, created_by=alice.id)
    db.session.add(card)
    db.session.commit()

    _login(client, 'alice_tpl@example.com')

    # Mark card as template
    r_patch = client.patch(f'/kanban/api/cards/{card.id}', json={'is_template': True})
    assert r_patch.status_code == 200
    assert r_patch.get_json()['card']['is_template'] is True

    # Create card from template -> copied card must NOT be a template
    r_copy = client.post(
        f'/kanban/api/cards/{card.id}/copy',
        json={'target_list_id': lst.id, 'title': 'MEETING'},
    )
    assert r_copy.status_code == 201
    new_card_data = r_copy.get_json()['card']
    assert new_card_data['is_template'] is False


def test_multi_file_attachment_upload_and_board_input(app, client):
    from io import BytesIO

    alice = _make_user('alice_multi@example.com', 'Alice', 'Multi')
    board = KanbanBoard(title='Multi Upload Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    lst = KanbanList(board_id=board.id, title='To Do', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='Multi Files', position=0, created_by=alice.id)
    db.session.add(card)
    db.session.commit()

    _login(client, 'alice_multi@example.com')

    # Board HTML exposes `multiple` on #cardAttachFile
    board_resp = client.get(f'/kanban/board/{board.id}')
    assert board_resp.status_code == 200
    html = board_resp.get_data(as_text=True)
    assert 'id="cardAttachFile"' in html
    assert 'id="cardAttachFile" hidden multiple' in html

    # Upload multiple files in one request via `files`
    resp = client.post(
        f'/kanban/api/cards/{card.id}/attachments',
        data={
            'files': [
                (BytesIO(b'first file content'), 'doc1.txt'),
                (BytesIO(b'second file content'), 'doc2.pdf'),
            ]
        },
        content_type='multipart/form-data',
    )
    assert resp.status_code == 201
    payload = resp.get_json()
    assert payload['success'] is True
    assert len(payload['attachments']) == 2
    assert {a['filename'] for a in payload['attachments']} == {'doc1.txt', 'doc2.pdf'}
    assert payload['attachment']['filename'] == 'doc1.txt'
    assert len(payload['card']['attachments']) == 2


def test_reorder_checklist_items_within_and_across_checklists(app, client):
    alice = _make_user('alice_cl_reorder@example.com', 'Alice', 'Reorder')
    board = KanbanBoard(title='Reorder Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    lst = KanbanList(board_id=board.id, title='Todo', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='Card 1', position=0, created_by=alice.id)
    other_card = KanbanCard(list_id=lst.id, title='Other Card', position=1, created_by=alice.id)
    db.session.add_all([card, other_card])
    db.session.flush()

    cl1 = KanbanChecklist(card_id=card.id, title='Phase 1', position=0)
    cl2 = KanbanChecklist(card_id=card.id, title='Phase 2', position=1)
    cl_other = KanbanChecklist(card_id=other_card.id, title='Other', position=0)
    db.session.add_all([cl1, cl2, cl_other])
    db.session.flush()

    it1 = KanbanChecklistItem(checklist_id=cl1.id, text='Item A', position=0)
    it2 = KanbanChecklistItem(checklist_id=cl1.id, text='Item B', position=1)
    it3 = KanbanChecklistItem(checklist_id=cl1.id, text='Item C', position=2)
    it_other = KanbanChecklistItem(checklist_id=cl_other.id, text='Foreign', position=0)
    db.session.add_all([it1, it2, it3, it_other])
    db.session.commit()

    _login(client, 'alice_cl_reorder@example.com')

    # 1. Invalid order type returns 400
    bad_resp = client.post(f'/kanban/api/checklists/{cl1.id}/items/reorder', json={'order': 'invalid'})
    assert bad_resp.status_code == 400

    # 2. Reorder within cl1 (and verify foreign item_id from another card is ignored)
    resp = client.post(
        f'/kanban/api/checklists/{cl1.id}/items/reorder',
        json={'order': [it3.id, it_other.id, it1.id, it2.id]},
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['success'] is True
    cl1_items = next(c['items'] for c in data['card']['checklists'] if c['id'] == cl1.id)
    assert [i['id'] for i in cl1_items] == [it3.id, it1.id, it2.id]
    assert [i['position'] for i in cl1_items] == [0, 1, 2]
    assert db.session.get(KanbanChecklistItem, it_other.id).checklist_id == cl_other.id

    # 3. Move it1 from cl1 to cl2 via reorder on cl2
    resp2 = client.post(
        f'/kanban/api/checklists/{cl2.id}/items/reorder',
        json={'order': [it1.id]},
    )
    assert resp2.status_code == 200
    data2 = resp2.get_json()
    cl1_items_after = next(c['items'] for c in data2['card']['checklists'] if c['id'] == cl1.id)
    cl2_items_after = next(c['items'] for c in data2['card']['checklists'] if c['id'] == cl2.id)
    assert [i['id'] for i in cl1_items_after] == [it3.id, it2.id]
    assert [i['position'] for i in cl1_items_after] == [0, 1]
    assert [i['id'] for i in cl2_items_after] == [it1.id]
    assert [i['position'] for i in cl2_items_after] == [0]


def test_checklist_item_assignee_adds_card_member(app, client):
    alice = _make_user('alice_cla@example.com', 'Alice', 'Owner')
    bob = _make_user('bob_cla@example.com', 'Bob', 'Member')
    board = KanbanBoard(title='Checklist Member Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=bob.id, role='member'))
    lst = KanbanList(board_id=board.id, title='To Do', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='Task Card', position=0, created_by=alice.id)
    db.session.add(card)
    db.session.flush()
    cl = KanbanChecklist(card_id=card.id, title='Checkliste', position=0)
    db.session.add(cl)
    db.session.flush()
    it1 = KanbanChecklistItem(checklist_id=cl.id, text='Step 1', position=0)
    it2 = KanbanChecklistItem(checklist_id=cl.id, text='Step 2', position=1)
    db.session.add_all([it1, it2])
    db.session.commit()

    assert KanbanCardAssignee.query.filter_by(card_id=card.id, user_id=bob.id).count() == 0

    _login(client, 'alice_cla@example.com')
    resp = client.patch(
        f'/kanban/api/checklist-items/{it1.id}',
        json={'assignee_id': bob.id},
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['success'] is True
    assert any(a['id'] == bob.id for a in data['card']['assignees'])
    assert KanbanCardAssignee.query.filter_by(card_id=card.id, user_id=bob.id).count() == 1
    assert (
        KanbanActivity.query.filter_by(
            board_id=board.id,
            card_id=card.id,
            action='assignee_added',
        ).count()
        == 1
    )

    # Assigning a second checklist item to Bob does not duplicate card membership
    resp2 = client.patch(
        f'/kanban/api/checklist-items/{it2.id}',
        json={'assignee_id': bob.id},
    )
    assert resp2.status_code == 200
    assert KanbanCardAssignee.query.filter_by(card_id=card.id, user_id=bob.id).count() == 1

    # Unassigning checklist item leaves card membership intact
    resp3 = client.patch(
        f'/kanban/api/checklist-items/{it1.id}',
        json={'assignee_id': None},
    )
    assert resp3.status_code == 200
    assert KanbanCardAssignee.query.filter_by(card_id=card.id, user_id=bob.id).count() == 1


def test_checklist_item_multiple_assignees_and_todos(app, client):
    alice = _make_user('alice_multi@example.com', 'Alice', 'Owner')
    bob = _make_user('bob_multi@example.com', 'Bob', 'Member')
    carol = _make_user('carol_multi@example.com', 'Carol', 'Member')
    board = KanbanBoard(title='Multi Checklist Assignee Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add_all([
        KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'),
        KanbanBoardMember(board_id=board.id, user_id=bob.id, role='member'),
        KanbanBoardMember(board_id=board.id, user_id=carol.id, role='member'),
    ])
    lst = KanbanList(board_id=board.id, title='To Do', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='Multi Card', position=0, created_by=alice.id)
    db.session.add(card)
    db.session.flush()
    cl = KanbanChecklist(card_id=card.id, title='Checkliste', position=0)
    db.session.add(cl)
    db.session.flush()
    it1 = KanbanChecklistItem(checklist_id=cl.id, text='Gemeinsame Aufgabe', position=0)
    db.session.add(it1)
    db.session.commit()

    _login(client, 'alice_multi@example.com')

    # Assign Bob via toggle_assignee_id
    r1 = client.patch(f'/kanban/api/checklist-items/{it1.id}', json={'toggle_assignee_id': bob.id})
    assert r1.status_code == 200
    item_data = r1.get_json()['card']['checklists'][0]['items'][0]
    assert item_data['assignee_ids'] == [bob.id]

    # Assign Carol via toggle_assignee_id -> both Bob and Carol are assigned
    r2 = client.patch(f'/kanban/api/checklist-items/{it1.id}', json={'toggle_assignee_id': carol.id})
    assert r2.status_code == 200
    item_data2 = r2.get_json()['card']['checklists'][0]['items'][0]
    assert item_data2['assignee_ids'] == [bob.id, carol.id]
    assert [a['id'] for a in item_data2['assignees']] == [bob.id, carol.id]
    assert KanbanCardAssignee.query.filter_by(card_id=card.id, user_id=bob.id).count() == 1
    assert KanbanCardAssignee.query.filter_by(card_id=card.id, user_id=carol.id).count() == 1

    # Both Bob and Carol see the checklist item in /todos/api/items?section=private&view=all
    client.post('/logout', follow_redirects=True)
    _login(client, 'carol_multi@example.com')
    todos_resp = client.get('/todos/api/items?section=private&view=all')
    assert todos_resp.status_code == 200
    todos_items = todos_resp.get_json()['open_items']
    assert any(t.get('title') == 'Gemeinsame Aufgabe' for t in todos_items)

    # Toggle Bob off via toggle_assignee_id -> Carol remains
    client.post('/logout', follow_redirects=True)
    _login(client, 'alice_multi@example.com')
    r3 = client.patch(f'/kanban/api/checklist-items/{it1.id}', json={'toggle_assignee_id': bob.id})
    assert r3.status_code == 200
    item_data3 = r3.get_json()['card']['checklists'][0]['items'][0]
    assert item_data3['assignee_ids'] == [carol.id]
    assert item_data3['assignee_id'] == carol.id

    # Clear all via assignee_ids: []
    r4 = client.patch(f'/kanban/api/checklist-items/{it1.id}', json={'assignee_ids': []})
    assert r4.status_code == 200
    item_data4 = r4.get_json()['card']['checklists'][0]['items'][0]
    assert item_data4['assignee_ids'] == []
    assert item_data4['assignee_id'] is None


def test_kanban_portal_folder_search_and_attachment(client, app):
    from app.models.file import Folder

    alice = _make_user('alice_folder@example.com', 'Alice', 'Admin')
    board = KanbanBoard(title='Folder Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))
    lst = KanbanList(board_id=board.id, title='To Do', position=0)
    db.session.add(lst)
    db.session.flush()
    card = KanbanCard(list_id=lst.id, title='Ordner verknüpfen', position=0, created_by=alice.id)
    db.session.add(card)
    folder = Folder(name='Kinderschutzkonzept_JuKu', created_by=alice.id, space='public')
    db.session.add(folder)
    db.session.commit()

    _login(client, 'alice_folder@example.com')

    search_resp = client.get('/kanban/api/portal-files?q=Kinderschutz')
    assert search_resp.status_code == 200
    payload = search_resp.get_json()
    assert payload['success'] is True
    assert any(f['id'] == folder.id and f['name'] == 'Kinderschutzkonzept_JuKu' for f in payload['folders'])

    attach_resp = client.post(
        f'/kanban/api/cards/{card.id}/attachments',
        json={'portal_folder_id': folder.id},
    )
    assert attach_resp.status_code == 201
    att = attach_resp.get_json()['attachment']
    assert att['is_portal_file'] is True
    assert att['is_portal_folder'] is True
    assert att['portal_folder_id'] == folder.id
    assert att['portal_file_access'] is True
    assert att['filename'] == 'Kinderschutzkonzept_JuKu'
    assert f'/files/folder/{folder.id}' in att['url']


def test_kanban_portal_files_folder_navigation(app, client):
    from app.models.file import File, Folder
    from app.models.kanban import KanbanBoard, KanbanBoardMember

    alice = _make_user('alice_nav@example.com', 'Alice', 'Nav')
    board = KanbanBoard(title='Nav Board', created_by=alice.id, visibility='private')
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role='owner'))

    root_folder = Folder(name='Projekte', created_by=alice.id, space='public')
    db.session.add(root_folder)
    db.session.flush()
    sub_folder = Folder(name='Mellowjam 2027', parent_id=root_folder.id, created_by=alice.id, space='public')
    db.session.add(sub_folder)
    db.session.flush()

    root_file = File(
        name='RootPlan.pdf',
        original_name='RootPlan.pdf',
        file_path='/tmp/rootplan.pdf',
        file_size=128,
        mime_type='application/pdf',
        uploaded_by=alice.id,
        space='public',
    )
    nested_file = File(
        name='Lineup.pdf',
        original_name='Lineup.pdf',
        file_path='/tmp/lineup.pdf',
        file_size=256,
        mime_type='application/pdf',
        folder_id=sub_folder.id,
        uploaded_by=alice.id,
        space='public',
    )
    db.session.add_all([root_file, nested_file])
    db.session.commit()

    _login(client, 'alice_nav@example.com')

    # Root level: shows root_folder and root_file, not nested sub_folder or nested_file
    root_resp = client.get('/kanban/api/portal-files')
    assert root_resp.status_code == 200
    root_data = root_resp.get_json()
    assert root_data['success'] is True
    assert root_data['current_folder'] is None
    assert root_data['breadcrumbs'] == []
    assert root_data['is_search'] is False
    assert any(f['id'] == root_folder.id for f in root_data['folders'])
    assert all(f['id'] != sub_folder.id for f in root_data['folders'])
    assert any(f['id'] == root_file.id for f in root_data['files'])
    assert all(f['id'] != nested_file.id for f in root_data['files'])

    # Navigate into root_folder: shows sub_folder and breadcrumb
    lvl1_resp = client.get(f'/kanban/api/portal-files?folder_id={root_folder.id}')
    assert lvl1_resp.status_code == 200
    lvl1_data = lvl1_resp.get_json()
    assert lvl1_data['current_folder']['id'] == root_folder.id
    assert lvl1_data['parent_folder_id'] is None
    assert lvl1_data['breadcrumbs'] == [{'id': root_folder.id, 'name': 'Projekte'}]
    assert [f['id'] for f in lvl1_data['folders']] == [sub_folder.id]
    assert lvl1_data['files'] == []

    # Navigate into sub_folder: shows nested_file, parent_folder_id == root_folder.id, full breadcrumbs
    lvl2_resp = client.get(f'/kanban/api/portal-files?folder_id={sub_folder.id}')
    assert lvl2_resp.status_code == 200
    lvl2_data = lvl2_resp.get_json()
    assert lvl2_data['current_folder']['id'] == sub_folder.id
    assert lvl2_data['parent_folder_id'] == root_folder.id
    assert lvl2_data['breadcrumbs'] == [
        {'id': root_folder.id, 'name': 'Projekte'},
        {'id': sub_folder.id, 'name': 'Mellowjam 2027'},
    ]
    assert lvl2_data['folders'] == []
    assert [f['id'] for f in lvl2_data['files']] == [nested_file.id]

    # Global search finds nested_file regardless of depth
    search_resp = client.get('/kanban/api/portal-files?q=Lineup')
    assert search_resp.status_code == 200
    search_data = search_resp.get_json()
    assert search_data['is_search'] is True
    assert any(f['id'] == nested_file.id for f in search_data['files'])

    # Invalid / missing folder_id
    assert client.get('/kanban/api/portal-files?folder_id=abc').status_code == 400
    assert client.get('/kanban/api/portal-files?folder_id=999999').status_code == 404
