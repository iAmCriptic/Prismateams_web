"""Regression tests for files module security audit fixes (1, 2, 3)."""

from io import BytesIO

from app import db
from app.models.file import File, Folder, ResourceACL
from app.models.guest import GuestShareAccess
from app.models.public_share import PublicShare
from app.models.role import UserModuleRole
from app.models.settings import SystemSettings
from app.models.user import User
from app.utils.private_files import (
    can_edit_file,
    can_edit_folder,
    can_view_file,
    can_view_folder,
)
from app.utils.upload_scanner import EICAR_SIGNATURE


def _make_user(email, *, is_guest=False, full_access=True):
    user = User(
        email=email,
        first_name="Sec",
        last_name="Tester",
        is_active=True,
        is_admin=False,
        is_guest=is_guest,
        is_email_confirmed=True,
        has_full_access=full_access,
        can_access_public=True,
        can_access_private=True,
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


def test_guest_cannot_zip_download_public_files_or_folders(client, tmp_path):
    owner = _make_user("owner_zip@example.com")
    guest = _make_user("guest_zip@example.com", is_guest=True, full_access=False)

    pub_file_path = tmp_path / "public_secret.txt"
    pub_file_path.write_text("public-data", encoding="utf-8")

    pub_folder = Folder(
        name="PublicFolder",
        created_by=owner.id,
        space="public",
    )
    db.session.add(pub_folder)
    db.session.flush()

    pub_file = File(
        name="public_secret.txt",
        original_name="public_secret.txt",
        folder_id=pub_folder.id,
        uploaded_by=owner.id,
        file_path=str(pub_file_path),
        file_size=11,
        mime_type="text/plain",
        is_current=True,
        space="public",
    )
    db.session.add(pub_file)

    shared_path = tmp_path / "shared_ok.txt"
    shared_path.write_text("shared-ok", encoding="utf-8")
    shared_file = File(
        name="shared_ok.txt",
        original_name="shared_ok.txt",
        uploaded_by=owner.id,
        file_path=str(shared_path),
        file_size=9,
        mime_type="text/plain",
        is_current=True,
        space="public",
    )
    db.session.add(shared_file)
    db.session.flush()

    share = PublicShare(
        token="guest-zip-test-token",
        resource_type="file",
        resource_id=shared_file.id,
        mode="view",
        created_by=owner.id,
        enabled=True,
    )
    db.session.add(share)
    db.session.flush()
    db.session.add(
        GuestShareAccess(
            user_id=guest.id,
            share_token=share.token,
            share_type="file",
        )
    )
    db.session.add(
        UserModuleRole(
            user_id=guest.id,
            module_key="module_files",
            has_access=True,
        )
    )
    db.session.commit()

    assert can_view_file(pub_file, guest) is False
    assert can_view_folder(pub_folder, guest) is False
    assert can_edit_file(pub_file, guest) is False
    assert can_edit_folder(pub_folder, guest) is False

    _login(client, guest)
    resp = client.post(
        "/files/api/download-zip",
        json={"items": [{"type": "file", "id": pub_file.id}]},
    )
    assert resp.status_code == 400
    data = resp.get_json()
    assert data["success"] is False

    resp_folder = client.post(
        "/files/api/download-zip",
        json={"items": [{"type": "folder", "id": pub_folder.id}]},
    )
    assert resp_folder.status_code == 400
    assert resp_folder.get_json()["success"] is False


def test_resource_acl_get_blocks_unauthorized_users(client, tmp_path):
    Setting = SystemSettings.query.filter_by(key="files_private_folders_enabled").first()
    if Setting:
        Setting.value = "true"
    else:
        db.session.add(SystemSettings(key="files_private_folders_enabled", value="true"))

    owner = _make_user("acl_owner@example.com")
    grantee = _make_user("acl_grantee@example.com")
    attacker = _make_user("acl_attacker@example.com")

    priv_folder = Folder(
        name="PrivateDocs",
        created_by=owner.id,
        space="personal",
    )
    db.session.add(priv_folder)
    db.session.flush()

    priv_path = tmp_path / "priv.txt"
    priv_path.write_text("secret", encoding="utf-8")
    priv_file = File(
        name="priv.txt",
        original_name="priv.txt",
        folder_id=priv_folder.id,
        uploaded_by=owner.id,
        file_path=str(priv_path),
        file_size=6,
        mime_type="text/plain",
        is_current=True,
        space="personal",
    )
    db.session.add(priv_file)
    db.session.flush()

    db.session.add(
        ResourceACL(
            resource_type="file",
            resource_id=priv_file.id,
            grantee_user_id=grantee.id,
            permission="view",
            created_by=owner.id,
        )
    )
    db.session.commit()

    _login(client, attacker)
    r_file = client.get(f"/files/api/resource-acl/file/{priv_file.id}")
    assert r_file.status_code == 403

    r_folder = client.get(f"/files/api/resource-acl/folder/{priv_folder.id}")
    assert r_folder.status_code == 403

    _login(client, owner)
    r_owner = client.get(f"/files/api/resource-acl/file/{priv_file.id}")
    assert r_owner.status_code == 200
    assert len(r_owner.get_json()["entries"]) == 1


def test_regular_upload_runs_upload_scanner(client, app, tmp_path):
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    user = _make_user("uploader@example.com")
    _login(client, user)

    # Disguised HTML as PDF
    resp_pdf = client.post(
        "/files/upload",
        data={"file": (BytesIO(b"<html><script>alert(1)</script></html>"), "evil.pdf")},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp_pdf.status_code == 200
    assert resp_pdf.get_json()["success"] is False
    assert File.query.filter_by(name="evil.pdf").first() is None

    # EICAR signature in txt
    resp_eicar = client.post(
        "/files/upload",
        data={"file": (BytesIO(EICAR_SIGNATURE), "eicar.txt")},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp_eicar.status_code == 200
    assert resp_eicar.get_json()["success"] is False
    assert File.query.filter_by(name="eicar.txt").first() is None

    # Multi-file upload: one valid txt, one disguised executable
    resp_multi = client.post(
        "/files/upload",
        data={
            "file": [
                (BytesIO(b"hello world"), "clean.txt"),
                (BytesIO(b"MZ\x90\x00" + b"\x00" * 32), "payload.txt"),
            ]
        },
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp_multi.status_code == 200
    assert File.query.filter_by(name="clean.txt").first() is not None
    assert File.query.filter_by(name="payload.txt").first() is None


def _set_system_setting(key, value):
    row = SystemSettings.query.filter_by(key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(SystemSettings(key=key, value=value))


def test_share_auth_lockout_ignores_spoofed_x_forwarded_for(client, tmp_path):
    from werkzeug.security import generate_password_hash
    from app.utils.share_auth_lockout import clear_share_auth_failures

    _set_system_setting("files_sharing_enabled", "true")
    owner = _make_user("share_owner@example.com")
    file_path = tmp_path / "locked.txt"
    file_path.write_text("secret", encoding="utf-8")
    file_obj = File(
        name="locked.txt",
        original_name="locked.txt",
        uploaded_by=owner.id,
        file_path=str(file_path),
        file_size=6,
        mime_type="text/plain",
        is_current=True,
        space="public",
    )
    db.session.add(file_obj)
    db.session.flush()

    token = "spoof-lockout-test-token"
    db.session.add(
        PublicShare(
            token=token,
            resource_type="file",
            resource_id=file_obj.id,
            mode="view",
            password_hash=generate_password_hash("CorrectPass#1"),
            created_by=owner.id,
            enabled=True,
        )
    )
    db.session.commit()
    clear_share_auth_failures("share", token, ip="198.51.100.2")

    try:
        for i in range(5):
            resp = client.post(
                f"/files/share/{token}",
                data={"password": f"wrong-{i}"},
                headers={"X-Forwarded-For": f"10.0.0.{i + 1}, 198.51.100.2"},
                follow_redirects=False,
            )
            assert resp.status_code == 200

        # 6th attempt with yet another spoofed leftmost X-Forwarded-For must still be locked
        resp_locked = client.post(
            f"/files/share/{token}",
            data={"password": "CorrectPass#1"},
            headers={"X-Forwarded-For": "203.0.113.99, 198.51.100.2"},
            follow_redirects=False,
        )
        assert resp_locked.status_code == 200
        assert b"Zu viele Fehlversuche" in resp_locked.data
    finally:
        clear_share_auth_failures("share", token, ip="198.51.100.2")


def test_private_files_remain_protected_when_private_folders_disabled(client, tmp_path):
    owner = _make_user("priv_owner@example.com")
    other = _make_user("priv_other@example.com")

    priv_folder = Folder(
        name="OwnerPrivate",
        created_by=owner.id,
        space="personal",
    )
    db.session.add(priv_folder)
    db.session.flush()

    priv_path = tmp_path / "secret.txt"
    priv_path.write_text("secret", encoding="utf-8")
    priv_file = File(
        name="secret.txt",
        original_name="secret.txt",
        folder_id=priv_folder.id,
        uploaded_by=owner.id,
        file_path=str(priv_path),
        file_size=6,
        mime_type="text/plain",
        is_current=True,
        space="personal",
    )
    db.session.add(priv_file)

    setting = SystemSettings.query.filter_by(key="files_private_folders_enabled").first()
    if setting:
        setting.value = "false"
    else:
        db.session.add(SystemSettings(key="files_private_folders_enabled", value="false"))
    db.session.commit()

    assert can_view_folder(priv_folder, other) is False
    assert can_view_file(priv_file, other) is False
    assert can_edit_folder(priv_folder, other) is False
    assert can_edit_file(priv_file, other) is False


def test_preview_escapes_non_markdown_and_blocks_xss(client, tmp_path):
    user = _make_user("preview_xss@example.com")
    _login(client, user)

    txt_path = tmp_path / "note.txt"
    txt_path.write_text("hello", encoding="utf-8")
    file_obj = File(
        name="note.txt",
        original_name="note.txt",
        uploaded_by=user.id,
        file_path=str(txt_path),
        file_size=5,
        mime_type="text/plain",
        is_current=True,
        space="public",
    )
    db.session.add(file_obj)
    db.session.commit()

    resp = client.post(
        f"/files/preview/{file_obj.id}",
        data={"content": "<img src=x onerror=alert(1)>"},
    )
    assert resp.status_code == 200
    html_out = resp.get_json()["html"]
    assert "<img" not in html_out
    assert "&lt;img src=x onerror=alert(1)&gt;" in html_out


def test_public_share_and_dropbox_enforce_cumulative_quota(client, app, tmp_path):
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    _set_system_setting("files_sharing_enabled", "true")
    _set_system_setting("files_dropbox_enabled", "true")
    owner = _make_user("quota_owner@example.com")
    # Enable global quota and limit to 100 bytes
    for key, val in (("files_storage_quota_enabled", "true"), ("files_storage_quota_bytes", "100")):
        row = SystemSettings.query.filter_by(key=key).first()
        if row:
            row.value = val
        else:
            db.session.add(SystemSettings(key=key, value=val))

    shared_folder = Folder(
        name="QuotaShare",
        created_by=owner.id,
        space="public",
    )
    db.session.add(shared_folder)
    db.session.flush()

    db.session.add(
        PublicShare(
            token="quota-share-tok",
            resource_type="folder",
            resource_id=shared_folder.id,
            mode="edit",
            created_by=owner.id,
            enabled=True,
        )
    )
    db.session.add(
        PublicShare(
            token="quota-dropbox-tok",
            resource_type="folder",
            resource_id=shared_folder.id,
            mode="dropbox",
            created_by=owner.id,
            enabled=True,
        )
    )
    db.session.commit()

    with client.session_transaction() as sess:
        sess["share_guest_name_quota-share-tok"] = "Tester"
        sess["share_bot_verified_quota-share-tok"] = True
        sess["mailbox_bot_verified_quota-dropbox-tok"] = True

    # Two 60-byte files = 120 bytes > 100 byte quota -> 2nd must be rejected
    resp_share = client.post(
        "/files/share/quota-share-tok/upload",
        data={
            "file": [
                (BytesIO(b"a" * 60), "first.txt"),
                (BytesIO(b"b" * 60), "second.txt"),
            ]
        },
        follow_redirects=False,
    )
    assert resp_share.status_code == 302
    assert File.query.filter_by(folder_id=shared_folder.id).count() == 1

    # Uploading 30 + 80 in dropbox (110 > 100 byte quota) must allow at most 1
    resp_dbx = client.post(
        "/files/dropbox/quota-dropbox-tok/upload",
        data={
            "file": [
                (BytesIO(b"c" * 30), "third.txt"),
                (BytesIO(b"d" * 80), "fourth.txt"),
            ]
        },
        follow_redirects=False,
    )
    assert resp_dbx.status_code == 302
    assert File.query.filter_by(folder_id=shared_folder.id).count() == 2


def test_create_file_rejects_disallowed_type(client):
    user = _make_user("create_file@example.com")
    _login(client, user)

    resp = client.post(
        "/files/create-file",
        data={"filename": "evil.html", "file_type": "html", "content": "<script>1</script>"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert File.query.filter_by(name="evil.html").first() is None


def test_public_share_create_folder_inherits_space_and_team(client):
    _set_system_setting("files_sharing_enabled", "true")
    owner = _make_user("team_share_owner@example.com")
    team_folder = Folder(
        name="TeamRootShare",
        created_by=owner.id,
        space="team",
        team_id=42,
    )
    db.session.add(team_folder)
    db.session.flush()

    token = "team-share-folder-tok"
    db.session.add(
        PublicShare(
            token=token,
            resource_type="folder",
            resource_id=team_folder.id,
            mode="edit",
            created_by=owner.id,
            enabled=True,
        )
    )
    db.session.commit()

    with client.session_transaction() as sess:
        sess[f"share_guest_name_{token}"] = "Guest"
        sess[f"share_bot_verified_{token}"] = True

    resp = client.post(
        f"/files/share/{token}/create-folder",
        data={"folder_name": "SubTeamFolder"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    created = Folder.query.filter_by(parent_id=team_folder.id, name="SubTeamFolder").first()
    assert created is not None
    assert created.space == "team"
    assert created.team_id == 42


def test_api_dropbox_enable_respects_feature_flag(client):
    user = _make_user("api_dbx@example.com")
    folder = Folder(name="ApiDbxFolder", created_by=user.id, space="public")
    db.session.add(folder)

    setting = SystemSettings.query.filter_by(key="files_dropbox_enabled").first()
    if setting:
        setting.value = "false"
    else:
        db.session.add(SystemSettings(key="files_dropbox_enabled", value="false"))
    db.session.commit()

    _login(client, user)
    resp = client.post(f"/api/folders/{folder.id}/dropbox/enable")
    assert resp.status_code == 403
    assert resp.get_json()["success"] is False


def test_deleted_files_return_404_on_media_routes(client, tmp_path):
    from datetime import datetime

    user = _make_user("deleted_media@example.com")
    _login(client, user)

    txt_path = tmp_path / "trashed.txt"
    txt_path.write_text("trashed", encoding="utf-8")
    trashed = File(
        name="trashed.txt",
        original_name="trashed.txt",
        uploaded_by=user.id,
        file_path=str(txt_path),
        file_size=7,
        mime_type="text/plain",
        is_current=True,
        space="public",
        deleted_at=datetime.utcnow(),
    )
    db.session.add(trashed)
    db.session.commit()

    assert client.get(f"/files/view/{trashed.id}").status_code == 404
    assert client.get(f"/files/edit/{trashed.id}").status_code == 404
    assert client.get(f"/files/download/{trashed.id}").status_code == 404
    assert client.get(f"/files/serve-pdf/{trashed.id}").status_code == 404


def test_api_download_sets_nosniff_header(client, app, tmp_path):
    from app.models.api_token import ApiToken

    user = _make_user("api_nosniff@example.com")
    txt_path = tmp_path / "api_dl.txt"
    txt_path.write_text("hello", encoding="utf-8")
    file_obj = File(
        name="api_dl.txt",
        original_name="api_dl.txt",
        uploaded_by=user.id,
        file_path=str(txt_path),
        file_size=5,
        mime_type="text/plain",
        is_current=True,
        space="public",
    )
    db.session.add(file_obj)
    db.session.flush()

    raw_token = "test-nosniff-api-token-12345"
    token_obj, raw = ApiToken.create_token(user_id=user.id, name="test")
    db.session.commit()

    resp = client.get(
        f"/api/files/{file_obj.id}/download",
        headers={"Authorization": f"Bearer {raw}"},
    )
    assert resp.status_code == 200
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"


def test_onlyoffice_ssrf_restricts_loopback_ports_and_untrusted_host(app):
    from app.utils.onlyoffice import is_onlyoffice_callback_download_url_allowed

    app.config["ONLYOFFICE_DOCUMENT_SERVER_URL"] = "/eurooffice"
    app.config["ONLYOFFICE_PUBLIC_URL"] = ""
    app.config["PUBLIC_BASE_URL"] = ""
    app.config["SERVER_NAME"] = None

    with app.app_context():
        ok_8080, _ = is_onlyoffice_callback_download_url_allowed("http://127.0.0.1:8080/cache/file.docx")
        assert ok_8080 is True

        ok_6379, reason = is_onlyoffice_callback_download_url_allowed("http://127.0.0.1:6379/evil")
        assert ok_6379 is False
        assert reason == "port_not_allowed"


def test_unique_disk_filepath_adds_random_token():
    from app.blueprints.files.helpers import _unique_disk_filepath

    p1 = _unique_disk_filepath("report.docx")
    p2 = _unique_disk_filepath("report.docx")
    assert p1 != p2
    assert p1.endswith("_report.docx")
    assert p2.endswith("_report.docx")


def test_disabled_sharing_and_dropbox_flags_block_existing_links(client, tmp_path):
    from app.blueprints.files.helpers import _get_public_share_context

    owner = _make_user("flag_block@example.com")
    folder = Folder(name="FlagFolder", created_by=owner.id, space="public")
    db.session.add(folder)
    db.session.flush()

    db.session.add(
        PublicShare(
            token="disabled-share-tok",
            resource_type="folder",
            resource_id=folder.id,
            mode="view",
            created_by=owner.id,
            enabled=True,
        )
    )
    db.session.add(
        PublicShare(
            token="disabled-dropbox-tok",
            resource_type="folder",
            resource_id=folder.id,
            mode="dropbox",
            created_by=owner.id,
            enabled=True,
        )
    )
    _set_system_setting("files_sharing_enabled", "false")
    _set_system_setting("files_dropbox_enabled", "false")
    db.session.commit()

    assert _get_public_share_context("disabled-share-tok") == (None, None)
    resp_share = client.get("/files/share/disabled-share-tok", follow_redirects=False)
    assert resp_share.status_code == 302

    assert client.get("/files/dropbox/disabled-dropbox-tok").status_code == 404
    assert (
        client.post(
            "/files/dropbox/disabled-dropbox-tok/upload",
            data={"file": (BytesIO(b"hi"), "hi.txt")},
        ).status_code
        == 404
    )


def test_share_auth_lockout_uses_redis_when_enabled(app, monkeypatch):
    from app.utils import share_auth_lockout

    class FakeRedis:
        def __init__(self):
            self.kv = {}
            self.ttls = {}

        def ttl(self, key):
            return self.ttls.get(key, -2)

        def incr(self, key):
            val = int(self.kv.get(key, 0)) + 1
            self.kv[key] = str(val)
            return val

        def expire(self, key, seconds):
            self.ttls[key] = seconds
            return True

        def setex(self, key, seconds, value):
            self.kv[key] = value
            self.ttls[key] = seconds
            return True

        def delete(self, *keys):
            for k in keys:
                self.kv.pop(k, None)
                self.ttls.pop(k, None)

    fake_r = FakeRedis()
    monkeypatch.setattr(share_auth_lockout, "_get_redis", lambda: fake_r)

    with app.app_context():
        share_auth_lockout.clear_share_auth_failures("share", "redis-tok", ip="1.2.3.4")
        for _ in range(4):
            locked, _ = share_auth_lockout.register_share_auth_failure("share", "redis-tok", ip="1.2.3.4")
            assert locked is False
        locked, rem = share_auth_lockout.register_share_auth_failure("share", "redis-tok", ip="1.2.3.4")
        assert locked is True
        assert rem == 900
        assert share_auth_lockout.share_auth_locked("share", "redis-tok", ip="1.2.3.4") == (True, 900)
        share_auth_lockout.clear_share_auth_failures("share", "redis-tok", ip="1.2.3.4")
        assert share_auth_lockout.share_auth_locked("share", "redis-tok", ip="1.2.3.4") == (False, 0)
