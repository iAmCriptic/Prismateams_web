"""Regression tests for remaining IDOR fixes (4–18)."""

from datetime import datetime, timedelta

from app import db
from app.models.assessment import (
    AssessmentCriterion,
    AssessmentEvaluation,
    AssessmentList,
    AssessmentRole,
    AssessmentUser,
    AssessmentUserList,
)
from app.models.calendar import Calendar, CalendarEvent
from app.models.email import EmailMessage, EmailPermission, Mailbox
from app.models.excalidraw import ExcalidrawDrawing
from app.models.file import Folder, UserFolderAccess
from app.models.kanban import KanbanBoard, KanbanBoardMember, KanbanCard, KanbanList
from app.models.settings import SystemSettings
from app.models.todo import TodoItem
from app.models.user import User


def _make_user(email, *, is_admin=False, folder_restricted=False, is_active=True):
    user = User(
        email=email,
        first_name="Sec",
        last_name="Tester",
        is_active=is_active,
        is_admin=is_admin,
        is_email_confirmed=True,
        has_full_access=not folder_restricted,
        can_access_public=True,
        can_access_team=True,
        can_access_private=True,
        files_folder_restricted=folder_restricted,
    )
    user.set_password("StrongPass#2026!")
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, user):
    client.post("/logout", follow_redirects=False)
    resp = client.post(
        "/login",
        data={"email": user.email, "password": "StrongPass#2026!"},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302)


def _set_setting(key, value):
    row = SystemSettings.query.filter_by(key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(SystemSettings(key=key, value=value))
    db.session.commit()


def test_calendar_query_param_and_event_detail_block_unauthorized_calendar(client):
    _set_setting("calendar_multi_enabled", "True")
    _set_setting("calendar_personal_enabled", "True")
    _set_setting("calendar_public_enabled", "True")

    alice = _make_user("alice_cal2@example.com")
    bob = _make_user("bob_cal2@example.com")

    alice_cal = Calendar(
        name="Alice Hidden",
        calendar_type="personal",
        owner_id=alice.id,
        hidden_from_others=True,
    )
    db.session.add(alice_cal)
    db.session.flush()

    now = datetime.utcnow()
    secret_ev = CalendarEvent(
        title="HIDDEN_ALICE_MEETING",
        start_time=now + timedelta(hours=2),
        end_time=now + timedelta(hours=3),
        created_by=alice.id,
        calendar_id=alice_cal.id,
    )
    db.session.add(secret_ev)
    db.session.commit()

    _login(client, bob)
    resp = client.get(
        f"/calendar/api/events/{now.year}/{now.month}?calendars={alice_cal.id}"
    )
    assert resp.status_code == 200
    assert "HIDDEN_ALICE_MEETING" not in resp.get_data(as_text=True)

    assert client.get(f"/calendar/event/{secret_ev.id}").status_code == 403
    assert client.post(f"/calendar/participate/{secret_ev.id}/accepted").status_code == 403
    assert client.get(f"/api/events/{secret_ev.id}").status_code == 403


def test_dashboard_termine_widget_strips_unauthorized_calendar_ids(client):
    _set_setting("calendar_multi_enabled", "True")
    _set_setting("calendar_personal_enabled", "True")

    alice = _make_user("alice_dash@example.com")
    bob = _make_user("bob_dash@example.com")

    alice_cal = Calendar(
        name="Alice Secret Dash",
        calendar_type="personal",
        owner_id=alice.id,
        hidden_from_others=True,
    )
    db.session.add(alice_cal)
    db.session.flush()
    now = datetime.utcnow()
    db.session.add(CalendarEvent(
        title="SECRET_DASH_EVENT",
        start_time=now + timedelta(hours=2),
        end_time=now + timedelta(hours=3),
        created_by=alice.id,
        calendar_id=alice_cal.id,
    ))
    db.session.commit()

    _login(client, bob)
    resp = client.post(
        "/api/dashboard/config",
        json={"widgets": [{"id": "w1", "type": "termine", "calendar_ids": [alice_cal.id]}]},
    )
    assert resp.status_code == 200
    saved_widgets = resp.get_json()["config"]["widgets"]
    assert saved_widgets[0]["calendar_ids"] == []

    dash_html = client.get("/dashboard").get_data(as_text=True)
    assert "SECRET_DASH_EVENT" not in dash_html


def test_contacts_search_does_not_leak_inaccessible_mailbox_emails(client):
    _set_setting("email_multi_enabled", "True")
    alice = _make_user("alice_mb@example.com")
    bob = _make_user("bob_mb@example.com")

    mb = Mailbox(
        name="Alice Private MB",
        display_name="Alice Private MB",
        mailbox_type="personal",
        owner_id=alice.id,
        is_active=True,
    )
    db.session.add(mb)
    db.session.flush()
    db.session.add(EmailPermission(user_id=bob.id, can_read=True, can_send=False))
    db.session.add(EmailMessage(
        message_id="msg-secret-1",
        subject="Secret",
        sender="secret-vip-contact@example.com",
        recipients=alice.email,
        mailbox_id=mb.id,
    ))
    db.session.commit()

    _login(client, bob)
    resp = client.get("/contacts/api/search?q=secret-vip")
    assert resp.status_code == 200
    assert resp.get_json()["results"] == []


def test_cloud_import_dest_folders_blocks_other_users_parent_id(client):
    alice = _make_user("alice_ci@example.com")
    bob = _make_user("bob_ci@example.com")

    alice_personal = Folder(name="AliceSecretFolder", created_by=alice.id, space="personal")
    db.session.add(alice_personal)
    db.session.flush()
    db.session.add(Folder(
        name="SubSecret",
        created_by=alice.id,
        space="personal",
        parent_id=alice_personal.id,
    ))
    db.session.commit()

    _login(client, bob)
    resp = client.get(f"/settings/cloud-import/dest-folders?space=personal&parent_id={alice_personal.id}")
    assert resp.status_code == 403


def test_files_browse_and_create_file_enforce_folder_restrictions(client):
    _set_setting("files_private_folders_enabled", "False")
    _set_setting("files_team_folders_enabled", "False")

    alice = _make_user("alice_fb@example.com")
    restricted = _make_user("restricted_fb@example.com", folder_restricted=True)

    alice_personal = Folder(name="AlicePersonal", created_by=alice.id, space="personal")
    allowed_pub = Folder(name="AllowedPub", created_by=alice.id, space="public")
    db.session.add_all([alice_personal, allowed_pub])
    db.session.flush()
    db.session.add(UserFolderAccess(
        user_id=restricted.id,
        folder_id=allowed_pub.id,
        permission="view",
    ))
    db.session.commit()

    _login(client, restricted)
    resp = client.get(f"/files/folder/{alice_personal.id}", follow_redirects=False)
    assert resp.status_code == 302

    client.post(
        "/files/create-file",
        data={"filename": "escape.txt", "content": "x", "file_type": "txt"},
        follow_redirects=False,
    )
    from app.models.file import File
    assert File.query.filter_by(name="escape.txt").first() is None


def test_events_kanban_blocks_private_board_access(client):
    alice = _make_user("alice_kb@example.com")
    bob = _make_user("bob_kb@example.com")

    board = KanbanBoard(title="Alice Private Board", visibility="private", created_by=alice.id)
    db.session.add(board)
    db.session.flush()
    db.session.add(KanbanBoardMember(board_id=board.id, user_id=alice.id, role="admin"))
    klist = KanbanList(board_id=board.id, title="Todo", position=0)
    db.session.add(klist)
    db.session.flush()
    db.session.add(KanbanCard(list_id=klist.id, title="SECRET_CARD", position=0, created_by=alice.id))
    db.session.commit()

    _login(client, bob)
    assert client.get(f"/events/kanban/board/{board.id}/cards").status_code == 403


def test_todos_public_cannot_be_deleted_by_non_owner_when_assigned(client):
    _set_setting("todos_public_enabled", "True")
    alice = _make_user("alice_td@example.com")
    bob = _make_user("bob_td@example.com")

    todo = TodoItem(
        title="Alice Claimed Public Todo",
        visibility="public",
        created_by_id=alice.id,
        assignee_id=alice.id,
    )
    db.session.add(todo)
    db.session.commit()

    _login(client, bob)
    assert client.delete(f"/todos/api/items/todo/{todo.id}").status_code == 403
    assert client.patch(f"/todos/api/items/todo/{todo.id}", json={"title": "Hacked"}).status_code == 403
    assert db.session.get(TodoItem, todo.id) is not None


def test_assessment_lists_criteria_and_evaluations_enforce_acl(client):
    admin = _make_user("admin_as@example.com", is_admin=True)
    list_a = AssessmentList(name="List A", slug="list-a", subject_mode="stand", is_active=True)
    list_b = AssessmentList(name="List B", slug="list-b", subject_mode="stand", is_active=True)
    db.session.add_all([list_a, list_b])
    db.session.flush()

    crit_b = AssessmentCriterion(list_id=list_b.id, name="Crit B", max_score=10)
    db.session.add(crit_b)

    role_bewerter = AssessmentRole.query.filter_by(name="Bewerter").first()
    if not role_bewerter:
        role_bewerter = AssessmentRole(name="Bewerter")
        db.session.add(role_bewerter)
        db.session.flush()

    assessor1 = AssessmentUser(username="assessor1", display_name="Assessor 1", is_active=True)
    assessor1.set_password("StrongPass#2026!")
    assessor1.roles.append(role_bewerter)
    assessor2 = AssessmentUser(username="assessor2", display_name="Assessor 2", is_active=True)
    assessor2.set_password("StrongPass#2026!")
    assessor2.roles.append(role_bewerter)
    db.session.add_all([assessor1, assessor2])
    db.session.flush()

    assessor1.evaluation_lists.append(list_a)
    ev2 = AssessmentEvaluation(
        list_id=list_a.id,
        user_type="assessment_user",
        user_id=assessor2.id,
    )
    db.session.add(ev2)
    db.session.commit()

    client.post("/logout", follow_redirects=False)
    resp = client.post(
        "/login",
        data={"email": "assessor1", "password": "StrongPass#2026!"},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302)

    # Cannot create/delete/view unassigned list
    assert client.post("/assessment/api/lists", json={"name": "Rogue"}).status_code == 403
    assert client.get(f"/assessment/api/lists/{list_b.id}").status_code == 403

    # Cannot read criteria of unassigned list
    assert client.get(f"/assessment/api/criteria/{crit_b.id}").status_code == 403
    assert client.get(f"/assessment/api/criteria?list_id={list_b.id}").status_code == 403

    # Cannot download another assessor's evaluation PDF
    assert client.get(f"/assessment/pdf/evaluation/{ev2.id}").status_code == 403


def test_api_windows_resolve_path_and_users_enforce_visibility(client):
    alice = _make_user("alice_win@example.com")
    bob = _make_user("bob_win@example.com")
    inactive = _make_user("inactive_usr@example.com", is_active=False)

    drawing = ExcalidrawDrawing(
        name="SecretBoard",
        file_path="secret_board.excalidraw",
        room_id="room-secret-1",
        room_key="key-secret-1",
        visibility="private",
        created_by=alice.id,
    )
    db.session.add(drawing)
    db.session.commit()

    _login(client, bob)
    resp = client.get("/api/windows/resolve-path?path=SecretBoard.excalidraw")
    assert resp.status_code == 200
    assert resp.get_json()["found"] is False

    assert client.get(f"/api/users/{inactive.id}").status_code == 404
    assert client.get(f"/api/users/{inactive.id}/status").status_code == 404
