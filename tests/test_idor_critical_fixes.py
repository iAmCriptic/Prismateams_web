"""Regression tests for critical IDOR fixes (1: public iCal feed, 2: files delete, 3: setup wizard)."""

from datetime import datetime, timedelta
import uuid

from app import db
from app.models.calendar import Calendar, CalendarEvent, PublicCalendarFeed
from app.models.file import File, Folder
from app.models.role import UserModuleRole
from app.models.settings import SystemSettings
from app.models.user import User


def _make_user(email, *, is_admin=False, folder_restricted=False):
    user = User(
        email=email,
        first_name="Test",
        last_name="User",
        is_active=True,
        is_admin=is_admin,
        is_email_confirmed=True,
        has_full_access=True,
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


def test_public_ical_feed_excludes_other_users_hidden_personal_events(client):
    _set_setting("calendar_export_enabled", "True")
    _set_setting("calendar_multi_enabled", "True")
    _set_setting("calendar_personal_enabled", "True")
    _set_setting("calendar_public_enabled", "True")

    alice = _make_user("alice_ical@example.com")
    bob = _make_user("bob_ical@example.com")

    alice_cal = Calendar(
        name="Alice Private",
        calendar_type="personal",
        owner_id=alice.id,
        hidden_from_others=True,
    )
    public_cal = Calendar(
        name="Public Cal",
        calendar_type="public",
    )
    db.session.add_all([alice_cal, public_cal])
    db.session.flush()

    now = datetime.utcnow()
    secret_ev = CalendarEvent(
        title="SECRET_ALICE_EVENT",
        start_time=now + timedelta(hours=1),
        end_time=now + timedelta(hours=2),
        created_by=alice.id,
        calendar_id=alice_cal.id,
    )
    public_ev = CalendarEvent(
        title="PUBLIC_TEAM_EVENT",
        start_time=now + timedelta(hours=3),
        end_time=now + timedelta(hours=4),
        created_by=alice.id,
        calendar_id=public_cal.id,
    )
    feed = PublicCalendarFeed(
        token="test-feed-token-12345",
        created_by=bob.id,
        name="Bobs Feed",
        include_all_events=True,
    )
    db.session.add_all([secret_ev, public_ev, feed])
    db.session.commit()

    resp = client.get("/calendar/feed/public/test-feed-token-12345.ics")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "PUBLIC_TEAM_EVENT" in body
    assert "SECRET_ALICE_EVENT" not in body


def test_delete_file_and_folder_blocked_when_spaces_disabled(client, tmp_path):
    _set_setting("files_private_folders_enabled", "False")
    _set_setting("files_team_folders_enabled", "False")

    owner = _make_user("owner_del@example.com")
    restricted = _make_user("restricted_del@example.com", folder_restricted=True)

    allowed_folder = Folder(name="Allowed", created_by=owner.id, space="public")
    other_folder = Folder(name="OtherPublic", created_by=owner.id, space="public")
    personal_folder = Folder(name="OwnerPersonal", created_by=owner.id, space="personal")
    db.session.add_all([allowed_folder, other_folder, personal_folder])
    db.session.flush()

    from app.models.file import ResourceACL
    db.session.add(ResourceACL(
        resource_type="folder",
        resource_id=allowed_folder.id,
        grantee_user_id=restricted.id,
        permission="view",
        created_by=owner.id,
    ))

    f_path = tmp_path / "other.txt"
    f_path.write_text("keep-me", encoding="utf-8")
    other_file = File(
        name="other.txt",
        original_name="other.txt",
        file_path=str(f_path),
        file_size=7,
        mime_type="text/plain",
        uploaded_by=owner.id,
        folder_id=other_folder.id,
        space="public",
        is_current=True,
    )
    p_path = tmp_path / "personal.txt"
    p_path.write_text("private", encoding="utf-8")
    personal_file = File(
        name="personal.txt",
        original_name="personal.txt",
        file_path=str(p_path),
        file_size=7,
        mime_type="text/plain",
        uploaded_by=owner.id,
        folder_id=personal_folder.id,
        space="personal",
        is_current=True,
    )
    db.session.add_all([other_file, personal_file])
    db.session.commit()

    # Folder-restricted user cannot delete other_file or other_folder
    _login(client, restricted)
    client.post(f"/files/delete/{other_file.id}", follow_redirects=False)
    client.post(f"/files/delete-folder/{other_folder.id}", follow_redirects=False)
    assert db.session.get(File, other_file.id) is not None
    assert db.session.get(Folder, other_folder.id) is not None

    # Regular user cannot delete another user's personal_file even when spaces are disabled
    regular = _make_user("regular_del@example.com")
    _login(client, regular)
    client.post(f"/files/delete/{personal_file.id}", follow_redirects=False)
    assert db.session.get(File, personal_file.id) is not None


def test_setup_steps_and_backup_import_require_admin_when_admin_exists(client):
    _set_setting("setup_completed", "false")
    _set_setting("portal_name", "TestPortal")

    admin = _make_user("setup_admin@example.com", is_admin=True)
    non_admin = _make_user("setup_user@example.com", is_admin=False)

    # Unauthenticated callers blocked on backup import APIs once admin exists
    resp = client.post("/setup/import-backup/upload/init", json={"filename": "a.prismateams", "total_size": 10, "total_chunks": 1})
    assert resp.status_code == 401
    resp = client.get(f"/setup/import-backup/status/{uuid.uuid4()}")
    assert resp.status_code == 401

    # Authenticated non-admin blocked on setup steps 3-5 and backup import
    _login(client, non_admin)
    assert client.get("/setup/step3").status_code == 403
    assert client.post("/setup/step5", data={}).status_code == 403
    assert client.get("/setup/import-backup").status_code == 403
    resp = client.post("/setup/import-backup/upload/init", json={"filename": "a.prismateams", "total_size": 10, "total_chunks": 1})
    assert resp.status_code == 403

    # Authenticated admin still allowed
    _login(client, admin)
    assert client.get("/setup/step3").status_code == 200
