import uuid

from app import db
from app.models.chat import Chat, ChatMember, ChatMessage, ChatMessageMention
from app.models.user import User
from app.utils.chat_mentions import unread_mention_count_for_user
from app.utils.chat_service import persist_outgoing_message


def _make_user(first_name, last_name, *, is_admin=False):
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"{first_name.lower()}.{uid}@example.com",
        first_name=first_name,
        last_name=last_name,
        is_active=True,
        is_email_confirmed=True,
        is_admin=is_admin,
        has_full_access=True,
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


def test_chat_mentions_only_trigger_red_dot_when_explicitly_mentioned(app, client, monkeypatch):
    monkeypatch.setattr("app.utils.chat_service.enqueue_chat_notification", lambda **kwargs: None)
    alice = _make_user("Alice", "Sender")
    bob = _make_user("Bob", "Target")
    charlie = _make_user("Charlie", "Other")

    main_chat = Chat(name="Haupt-Chat", is_main_chat=True, is_direct_message=False, created_by=alice.id)
    group_chat = Chat(name="Projekt-Gruppe", is_main_chat=False, is_direct_message=False, created_by=alice.id)
    dm_chat = Chat(name="DM", is_main_chat=False, is_direct_message=True, created_by=alice.id)
    db.session.add_all([main_chat, group_chat, dm_chat])
    db.session.flush()

    db.session.add_all([
        ChatMember(chat_id=group_chat.id, user_id=alice.id),
        ChatMember(chat_id=group_chat.id, user_id=bob.id),
        ChatMember(chat_id=group_chat.id, user_id=charlie.id),
        ChatMember(chat_id=dm_chat.id, user_id=alice.id),
        ChatMember(chat_id=dm_chat.id, user_id=bob.id),
    ])
    db.session.commit()

    # 1. Normal group message & normal DM without @mention -> NO mention dot
    persist_outgoing_message(
        chat=group_chat,
        sender_id=alice.id,
        content="Hallo zusammen!",
        message_type="text",
        media_url=None,
        metadata=None,
    )
    persist_outgoing_message(
        chat=dm_chat,
        sender_id=alice.id,
        content="Kurze Frage im Privatchat",
        message_type="text",
        media_url=None,
        metadata=None,
    )

    assert unread_mention_count_for_user(bob.id) == 0
    assert unread_mention_count_for_user(charlie.id) == 0
    assert ChatMessageMention.query.count() == 0

    _login_as(client, bob)
    res = client.get("/dashboard")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "data-chat-mention-dot" in html
    assert 'class="nav-mention-dot d-none" data-chat-mention-dot' in html

    # 2. Explicit @Bob Target mention -> Bob gets red dot, Charlie does NOT
    persist_outgoing_message(
        chat=group_chat,
        sender_id=alice.id,
        content="Bitte schau mal @Bob Target drauf!",
        message_type="text",
        media_url=None,
        metadata=None,
    )

    assert unread_mention_count_for_user(bob.id) == 1
    assert unread_mention_count_for_user(charlie.id) == 0
    assert unread_mention_count_for_user(alice.id) == 0

    res = client.get("/dashboard")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'class="nav-mention-dot" data-chat-mention-dot' in html

    notif_res = client.get("/api/notifications/pending?limit=1")
    assert notif_res.status_code == 200
    assert notif_res.get_json()["chat_mention_count"] == 1

    # Charlie sees 0
    _login_as(client, charlie)
    charlie_notif = client.get("/api/notifications/pending?limit=1")
    assert charlie_notif.status_code == 200
    assert charlie_notif.get_json()["chat_mention_count"] == 0

    # 3. Bob opens the group chat -> mention marked read, red dot disappears
    _login_as(client, bob)
    view_res = client.get(f"/chat/{group_chat.id}")
    assert view_res.status_code == 200
    assert unread_mention_count_for_user(bob.id) == 0

    res_after = client.get("/dashboard")
    html_after = res_after.get_data(as_text=True)
    assert 'class="nav-mention-dot d-none" data-chat-mention-dot' in html_after


def test_chat_navbar_search_finds_accessible_chats_and_messages(app, client):
    alice = _make_user("Alice", "Search")
    bob = _make_user("Bob", "Peer")
    outsider = _make_user("Eve", "Outsider")

    main_chat = Chat(name="Haupt-Chat", is_main_chat=True, is_direct_message=False, created_by=alice.id)
    visible_chat = Chat(name="Technik Team", is_main_chat=False, is_direct_message=False, created_by=alice.id)
    hidden_chat = Chat(name="Technik Geheim", is_main_chat=False, is_direct_message=False, created_by=outsider.id)
    dm_chat = Chat(name="DM", is_main_chat=False, is_direct_message=True, created_by=alice.id)
    db.session.add_all([main_chat, visible_chat, hidden_chat, dm_chat])
    db.session.flush()

    db.session.add_all([
        ChatMember(chat_id=visible_chat.id, user_id=alice.id),
        ChatMember(chat_id=visible_chat.id, user_id=bob.id),
        ChatMember(chat_id=hidden_chat.id, user_id=outsider.id),
        ChatMember(chat_id=dm_chat.id, user_id=alice.id),
        ChatMember(chat_id=dm_chat.id, user_id=bob.id),
    ])
    db.session.flush()

    msg_hit = ChatMessage(chat_id=visible_chat.id, sender_id=bob.id, content="Der Projektor braucht ein Kabel", message_type="text")
    msg_deleted = ChatMessage(chat_id=visible_chat.id, sender_id=bob.id, content="Gelöschter Projektor", message_type="text", is_deleted=True)
    msg_hidden = ChatMessage(chat_id=hidden_chat.id, sender_id=outsider.id, content="Geheimer Projektor", message_type="text")
    db.session.add_all([msg_hit, msg_deleted, msg_hidden])
    db.session.commit()

    _login_as(client, alice)

    # Navbar search input is rendered on chat view
    view_res = client.get(f"/chat/{visible_chat.id}")
    assert view_res.status_code == 200
    assert "chatNavbarSearchInput" in view_res.get_data(as_text=True)

    # Search for chat name ("Technik")
    res_chats = client.get("/chat/api/search?q=Technik")
    assert res_chats.status_code == 200
    data_chats = res_chats.get_json()
    assert data_chats["success"] is True
    chat_names = [c["name"] for c in data_chats["chats"]]
    assert "Technik Team" in chat_names
    assert "Technik Geheim" not in chat_names

    # Search for DM peer ("Bob")
    res_dm = client.get("/chat/api/search?q=Bob")
    assert res_dm.status_code == 200
    assert any("Bob Peer" in c["name"] for c in res_dm.get_json()["chats"])

    # Search for message content ("Projektor")
    res_msgs = client.get("/chat/api/search?q=Projektor")
    assert res_msgs.status_code == 200
    msgs = res_msgs.get_json()["messages"]
    assert len(msgs) == 1
    assert msgs[0]["id"] == msg_hit.id
    assert f"highlight={msg_hit.id}" in msgs[0]["url"]
