import io
import uuid
from datetime import datetime, timedelta

from app import db
from app.models.calendar import Calendar, CalendarEvent, EventParticipant
from app.models.chat import Chat, ChatMember, ChatMessage
from app.models.file import Folder
from app.models.team import Team
from app.models.user import User
from app.utils.chat_service import resolve_message_type, safe_upload_filename


def _make_user(first_name, last_name, *, is_admin=False, is_guest=False, has_full_access=True):
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"{first_name.lower()}.{uid}@example.com",
        first_name=first_name,
        last_name=last_name,
        is_active=True,
        is_email_confirmed=True,
        is_admin=is_admin,
        is_guest=is_guest,
        has_full_access=has_full_access,
    )
    user.set_password("Secret123!@#")
    db.session.add(user)
    db.session.flush()
    return user


def _login_as(client, user):
    client.post("/logout", follow_redirects=False)
    res = client.post(
        "/login",
        data={"email": user.email, "password": "Secret123!@#"},
        follow_redirects=False,
    )
    assert res.status_code in (200, 302)


def test_chat_folder_link_idor_blocked(app, client, monkeypatch):
    monkeypatch.setattr("app.utils.chat_service.enqueue_chat_notification", lambda **kwargs: None)
    alice = _make_user("Alice", "Owner")
    bob = _make_user("Bob", "Attacker")

    main_chat = Chat(name="Haupt-Chat", is_main_chat=True, is_direct_message=False, created_by=alice.id)
    chat = Chat(name="Gruppe", is_main_chat=False, is_direct_message=False, created_by=alice.id)
    db.session.add_all([main_chat, chat])
    db.session.flush()
    db.session.add_all([
        ChatMember(chat_id=chat.id, user_id=alice.id),
        ChatMember(chat_id=chat.id, user_id=bob.id),
    ])

    secret_folder = Folder(
        name="Geheimer Privatordner",
        space="personal",
        created_by=alice.id,
    )
    db.session.add(secret_folder)
    db.session.commit()

    _login_as(client, bob)
    res = client.post(
        f"/chat/{chat.id}/send",
        json={"message_type": "folder_link", "metadata": {"folder_id": secret_folder.id}},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert res.status_code == 403
    assert "Geheimer Privatordner" not in res.get_data(as_text=True)


def test_chat_calendar_event_idor_and_rsvp_blocked(app, client, monkeypatch):
    monkeypatch.setattr("app.utils.chat_service.enqueue_chat_notification", lambda **kwargs: None)
    alice = _make_user("Alice", "CalOwner")
    bob = _make_user("Bob", "CalOther")

    main_chat = Chat(name="Haupt-Chat", is_main_chat=True, is_direct_message=False, created_by=alice.id)
    chat = Chat(name="Gruppe", is_main_chat=False, is_direct_message=False, created_by=alice.id)
    db.session.add_all([main_chat, chat])
    db.session.flush()
    db.session.add_all([
        ChatMember(chat_id=chat.id, user_id=alice.id),
        ChatMember(chat_id=chat.id, user_id=bob.id),
    ])

    private_cal = Calendar(
        name="Privatkalender",
        calendar_type="personal",
        owner_id=alice.id,
        hidden_from_others=True,
    )
    db.session.add(private_cal)
    db.session.flush()

    now = datetime.utcnow()
    private_event = CalendarEvent(
        title="Vertrauliches Meeting",
        description="Geheim",
        start_time=now + timedelta(hours=1),
        end_time=now + timedelta(hours=2),
        created_by=alice.id,
        calendar_id=private_cal.id,
        is_public=False,
    )
    db.session.add(private_event)
    db.session.flush()

    # Also test a message referencing the private event in the chat
    msg = ChatMessage(
        chat_id=chat.id,
        sender_id=alice.id,
        message_type="calendar_event",
    )
    msg.set_metadata({"event_id": private_event.id, "title": private_event.title})
    db.session.add(msg)
    db.session.commit()

    _login_as(client, bob)

    # 1. Bob cannot share Alice's hidden personal event via web or API
    res_web = client.post(
        f"/chat/{chat.id}/send",
        json={"message_type": "calendar_event", "metadata": {"event_id": private_event.id}},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert res_web.status_code == 403

    res_api = client.post(
        f"/api/chats/{chat.id}/send",
        json={"message_type": "calendar_event", "metadata": {"event_id": private_event.id}},
    )
    assert res_api.status_code == 403

    # 2. Bob cannot force-join Alice's hidden personal event via calendar-rsvp
    res_rsvp = client.post(
        f"/api/chats/{chat.id}/messages/{msg.id}/calendar-rsvp",
        json={"status": "accepted"},
    )
    assert res_rsvp.status_code == 403
    assert EventParticipant.query.filter_by(event_id=private_event.id, user_id=bob.id).first() is None


def test_chat_poll_metadata_sanitizes_option_ids(app, client, monkeypatch):
    monkeypatch.setattr("app.utils.chat_service.enqueue_chat_notification", lambda **kwargs: None)
    alice = _make_user("Alice", "Poll")
    main_chat = Chat(name="Haupt-Chat", is_main_chat=True, is_direct_message=False, created_by=alice.id)
    chat = Chat(name="Poll-Chat", is_main_chat=False, is_direct_message=False, created_by=alice.id)
    db.session.add_all([main_chat, chat])
    db.session.flush()
    db.session.add(ChatMember(chat_id=chat.id, user_id=alice.id))
    db.session.commit()

    _login_as(client, alice)
    res = client.post(
        f"/api/chats/{chat.id}/send",
        json={
            "message_type": "poll",
            "metadata": {
                "question": "Welche Farbe?",
                "options": [
                    {"id": '" autofocus onfocus="alert(1)', "text": "Blau", "votes": [999]},
                    {"id": "custom_2", "text": "Grün", "votes": [888]},
                ],
            },
        },
    )
    assert res.status_code == 200
    payload = res.get_json()["message"]["metadata"]
    assert [o["id"] for o in payload["options"]] == ["opt_1", "opt_2"]
    assert payload["options"][0]["votes"] == []
    assert payload["options"][1]["votes"] == []


def test_chat_update_and_delete_require_creator_or_admin(app, client):
    alice = _make_user("Alice", "Creator")
    bob = _make_user("Bob", "Member")
    guest = _make_user("Gast", "User", is_guest=True, has_full_access=False)
    admin = _make_user("Admin", "Boss", is_admin=True)

    main_chat = Chat(name="Haupt-Chat", is_main_chat=True, is_direct_message=False, created_by=alice.id)
    group = Chat(name="Projekt", is_main_chat=False, is_direct_message=False, created_by=alice.id)
    dm = Chat(name="DM", is_main_chat=False, is_direct_message=True, created_by=alice.id)
    team = Team(name="Team A", leader_id=alice.id)
    db.session.add_all([main_chat, group, dm, team])
    db.session.flush()
    team_chat = Chat(name="Team A", is_main_chat=False, is_direct_message=False, team_id=team.id, created_by=alice.id)
    db.session.add(team_chat)
    db.session.flush()

    db.session.add_all([
        ChatMember(chat_id=group.id, user_id=alice.id),
        ChatMember(chat_id=group.id, user_id=bob.id),
        ChatMember(chat_id=group.id, user_id=guest.id),
        ChatMember(chat_id=group.id, user_id=admin.id),
        ChatMember(chat_id=dm.id, user_id=alice.id),
        ChatMember(chat_id=dm.id, user_id=bob.id),
        ChatMember(chat_id=team_chat.id, user_id=alice.id),
    ])
    db.session.commit()

    # Non-creator member cannot update or delete group chat
    _login_as(client, bob)
    assert client.post(
        f"/chat/{group.id}/update",
        data={"name": "Hijacked", "members": [str(bob.id)]},
        headers={"X-Requested-With": "XMLHttpRequest"},
    ).status_code == 403
    assert client.post(
        f"/chat/{group.id}/delete",
        headers={"X-Requested-With": "XMLHttpRequest"},
    ).status_code == 403
    assert client.put(f"/api/chats/{group.id}/update", json={"name": "Hijacked"}).status_code == 403
    assert client.delete(f"/api/chats/{group.id}").status_code == 403

    # DM cannot be deleted even by creator
    _login_as(client, alice)
    assert client.post(
        f"/chat/{dm.id}/delete",
        headers={"X-Requested-With": "XMLHttpRequest"},
    ).status_code == 400
    assert client.delete(f"/api/chats/{dm.id}").status_code == 400

    # Team chat cannot be edited via chat update endpoints
    assert client.put(f"/api/chats/{team_chat.id}/update", json={"name": "Renamed"}).status_code == 400

    # Creator can update and delete own group chat
    assert client.put(f"/api/chats/{group.id}/update", json={"name": "Neu"}).status_code == 200
    assert client.delete(f"/api/chats/{group.id}").status_code == 200


def test_safe_upload_filename_and_resolve_message_type_no_crash():
    filename, orig = safe_upload_filename(".png", "20261219_135000")
    assert filename == "20261219_135000_file.png"
    assert orig == "file.png"
    assert resolve_message_type(filename, "image/png") == "image"
    assert resolve_message_type("20261219_135000_noext", "application/octet-stream") == "file"


def test_sse_chat_events_requires_module_access(app, client, monkeypatch):
    user = _make_user("NoChat", "User", has_full_access=False)
    main_chat = Chat(name="Haupt-Chat", is_main_chat=True, is_direct_message=False, created_by=user.id)
    chat = Chat(name="Test", is_main_chat=False, is_direct_message=False, created_by=user.id)
    db.session.add_all([main_chat, chat])
    db.session.flush()
    db.session.add(ChatMember(chat_id=chat.id, user_id=user.id))
    db.session.commit()

    _login_as(client, user)
    res = client.get(f"/sse/events/chat/{chat.id}")
    assert res.status_code == 403
