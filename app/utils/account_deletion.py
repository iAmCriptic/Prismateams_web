"""Self-service and admin account erasure helpers (GDPR Art. 17)."""

from __future__ import annotations

import os
from flask import current_app, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app import db

DELETE_TOKEN_SALT = 'prismateams-account-deletion'
DELETE_TOKEN_MAX_AGE = 3600  # 1 hour
PASSKEY_SESSION_KEY = 'account_deletion_passkey_verified'
PASSKEY_SESSION_TS_KEY = 'account_deletion_passkey_verified_ts'
PASSKEY_SESSION_TTL = 600  # 10 minutes
DELETED_USER_EMAIL = 'deleted-user@system.invalid'


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.secret_key, salt=DELETE_TOKEN_SALT)


def generate_deletion_token(user_id: int) -> str:
    return _serializer().dumps({'uid': int(user_id), 'purpose': 'account_deletion'})


def verify_deletion_token(token: str, expected_user_id: int | None = None) -> int | None:
    try:
        data = _serializer().loads(token, max_age=DELETE_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('purpose') != 'account_deletion':
        return None
    try:
        uid = int(data.get('uid'))
    except (TypeError, ValueError):
        return None
    if expected_user_id is not None and uid != int(expected_user_id):
        return None
    return uid


def user_requires_second_factor(user) -> bool:
    if bool(getattr(user, 'totp_enabled', False)):
        return True
    try:
        from app.models.passkey import UserPasskey
        return UserPasskey.query.filter_by(user_id=user.id).count() > 0
    except Exception:
        return False


def mark_passkey_verified(session) -> None:
    import time
    session[PASSKEY_SESSION_KEY] = True
    session[PASSKEY_SESSION_TS_KEY] = int(time.time())


def clear_passkey_verified(session) -> None:
    session.pop(PASSKEY_SESSION_KEY, None)
    session.pop(PASSKEY_SESSION_TS_KEY, None)


def passkey_recently_verified(session) -> bool:
    import time
    if not session.get(PASSKEY_SESSION_KEY):
        return False
    ts = session.get(PASSKEY_SESSION_TS_KEY) or 0
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return False
    return (time.time() - ts) <= PASSKEY_SESSION_TTL


def second_factor_ok(user, *, totp_code: str | None, session) -> bool:
    """True when no 2FA is required, or TOTP/passkey proof is present."""
    if not user_requires_second_factor(user):
        return True
    if getattr(user, 'totp_enabled', False) and totp_code:
        from app.utils.totp import verify_totp
        if verify_totp(user.totp_secret, totp_code.strip(), user=user):
            return True
    if passkey_recently_verified(session):
        return True
    return False


def is_deleted_user_sentinel(user_or_id) -> bool:
    """True when the given User or user_id is the 'Deleted User' sentinel."""
    if user_or_id is None:
        return False
    if hasattr(user_or_id, 'email'):
        return (getattr(user_or_id, 'email', None) or '').lower() == DELETED_USER_EMAIL
    try:
        uid = int(user_or_id)
    except (TypeError, ValueError):
        return False
    from app.models.user import User
    sentinel = User.query.filter_by(email=DELETED_USER_EMAIL).first()
    return sentinel is not None and sentinel.id == uid


def get_or_create_deleted_user():
    """Return the system 'Deleted User' sentinel, creating it if missing."""
    import secrets
    from app.models.user import User

    sentinel = User.query.filter_by(email=DELETED_USER_EMAIL).first()
    if sentinel is not None:
        return sentinel

    sentinel = User(
        email=DELETED_USER_EMAIL,
        first_name='Deleted',
        last_name='User',
        is_active=False,
        is_admin=False,
        is_super_admin=False,
        is_guest=False,
        is_email_confirmed=False,
        can_access_public=False,
        can_access_team=False,
        can_access_private=False,
        notifications_enabled=False,
        chat_notifications=False,
        email_notifications=False,
    )
    sentinel.set_password(secrets.token_urlsafe(48))
    db.session.add(sentinel)
    db.session.flush()
    return sentinel


def can_self_delete(user) -> tuple[bool, str | None]:
    """Return (allowed, reason_key_suffix). reason is i18n suffix under settings.profile.delete.*"""
    if is_deleted_user_sentinel(user):
        return False, 'blocked_super_admin'
    if getattr(user, 'is_super_admin', False):
        return False, 'blocked_super_admin'
    if getattr(user, 'is_guest', False):
        return True, None
    return True, None


def send_account_deletion_email(user, token: str) -> bool:
    from app.utils.email_sender import render_and_send_portal_email, _mail_configured, _portal_name

    if not _mail_configured():
        current_app.logger.warning(
            'Account deletion email not sent (mail not configured) for user_id=%s',
            user.id,
        )
        return False

    try:
        confirm_url = url_for('settings.profile_delete_confirm', token=token, _external=True)
    except Exception:
        confirm_url = None

    portal_name = _portal_name()
    plain = (
        f'Konto-Löschung bestätigen\n\n'
        + (f'Link: {confirm_url}\n\n' if confirm_url else f'Token: {token}\n\n')
        + 'Der Link ist 1 Stunde gültig. Wenn Sie diese Anfrage nicht gestellt haben, ignorieren Sie diese E-Mail.'
    )
    try:
        return bool(
            render_and_send_portal_email(
                subject=f'Konto löschen bestätigen - {portal_name}',
                recipients=[user.email],
                template_name='emails/account_deletion.html',
                body_text=plain,
                user=user,
                confirm_url=confirm_url,
                token=token,
            )
        )
    except Exception as exc:
        from app.utils.log_privacy import mask_email
        current_app.logger.error(
            'Failed to send account deletion email to %s: %s',
            mask_email(user.email),
            exc,
        )
        return False


def _erase_survey_data(user, sentinel_id: int) -> None:
    from app.models.survey import Survey, SurveyResponse

    Survey.query.filter_by(created_by=user.id).update(
        {'created_by': sentinel_id}, synchronize_session=False
    )

    clauses = [SurveyResponse.user_id == user.id]
    if user.email:
        clauses.append(SurveyResponse.respondent_email == user.email)
    responses = SurveyResponse.query.filter(db.or_(*clauses)).all()
    for resp in responses:
        db.session.delete(resp)


def _anonymize_share_access_logs(user) -> None:
    """Scrub IP/UA/guest_name that can identify the deleted person."""
    from app.models.public_share import PublicShare, ShareAccessLog

    names = set()
    for value in (
        getattr(user, 'guest_username', None),
        getattr(user, 'first_name', None),
        getattr(user, 'last_name', None),
        (f"{getattr(user, 'first_name', '') or ''} {getattr(user, 'last_name', '') or ''}").strip(),
        getattr(user, 'email', None),
    ):
        if value and str(value).strip():
            names.add(str(value).strip().lower())

    if names:
        for log in ShareAccessLog.query.filter(ShareAccessLog.guest_name.isnot(None)).all():
            if (log.guest_name or '').strip().lower() in names:
                log.ip_address = None
                log.user_agent = None
                log.guest_name = '[gelöscht]'

    share_ids = [row.id for row in PublicShare.query.filter_by(created_by=user.id).all()]
    if share_ids:
        # IP/UA on shares created by the user often relate to their own tests;
        # keep third-party guest_name unless it matched the deleted user above.
        ShareAccessLog.query.filter(ShareAccessLog.public_share_id.in_(share_ids)).update(
            {
                'ip_address': None,
                'user_agent': None,
            },
            synchronize_session=False,
        )


def _erase_chat_data(user_id: int) -> None:
    from app.models.chat import Chat, ChatMember, ChatMessage, ChatPin

    ChatPin.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    ChatMember.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    Chat.query.filter_by(created_by=user_id).update({'created_by': None}, synchronize_session=False)

    messages = ChatMessage.query.filter_by(sender_id=user_id).all()
    for msg in messages:
        msg.content = '[gelöscht]'
        msg.media_url = None
        msg.metadata_json = None
        msg.is_deleted = True
        msg.sender_id = None


    # Stub replaced below


def _erase_email_data(user_id: int) -> None:
    from app.models.email import (
        EmailMessage,
        EmailPermission,
        Mailbox,
        MailboxMembership,
        MailboxUserPref,
    )

    EmailPermission.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    MailboxMembership.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    MailboxUserPref.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    EmailMessage.query.filter_by(sent_by_user_id=user_id).update(
        {'sent_by_user_id': None}, synchronize_session=False
    )

    # Private mailboxes owned by the user: delete (messages cascade)
    for mailbox in Mailbox.query.filter_by(owner_id=user_id, mailbox_type='private').all():
        db.session.delete(mailbox)

    # Shared/team mailboxes: drop ownership link only
    Mailbox.query.filter(
        Mailbox.owner_id == user_id,
        Mailbox.mailbox_type != 'private',
    ).update({'owner_id': None}, synchronize_session=False)


def _reassign_shared_ownership(user_id: int, sentinel_id: int) -> None:
    """Transfer non-personal / shared / team ownership FKs to the 'Deleted User' sentinel."""
    reassignments = [
        ('app.models.contact', 'Contact', 'created_by'),
        ('app.models.file', 'Folder', 'created_by'),
        ('app.models.file', 'File', 'uploaded_by'),
        ('app.models.file', 'FileVersion', 'uploaded_by'),
        ('app.models.file', 'ResourceACL', 'created_by'),
        ('app.models.public_share', 'PublicShare', 'created_by'),
        ('app.models.inventory', 'Checkout', 'created_by'),
        ('app.models.kanban', 'KanbanBoard', 'created_by'),
        ('app.models.kanban', 'KanbanCard', 'created_by'),
        ('app.models.kanban', 'KanbanAttachment', 'uploaded_by'),
        ('app.models.kanban', 'KanbanBoardTemplate', 'created_by'),
        ('app.models.calendar', 'Calendar', 'owner_id'),
        ('app.models.calendar', 'CalendarEvent', 'created_by'),
        ('app.models.calendar', 'PublicCalendarFeed', 'created_by'),
        ('app.models.event', 'Event', 'owner_id'),
        ('app.models.event', 'Event', 'created_by'),
        ('app.models.event', 'EventTodoList', 'created_by'),
        ('app.models.wiki', 'WikiPage', 'created_by'),
        ('app.models.wiki', 'WikiPageVersion', 'created_by'),
        ('app.models.comment', 'Comment', 'author_id'),
        ('app.models.canvas', 'CanvasDocument', 'created_by'),
        ('app.models.excalidraw', 'ExcalidrawDrawing', 'created_by'),
        ('app.models.excalidraw', 'ExcalidrawDrawingVersion', 'created_by'),
        ('app.models.protocol', 'ProtocolFolder', 'created_by'),
        ('app.models.protocol', 'Protocol', 'created_by'),
        ('app.models.protocol', 'ProtocolTemplate', 'created_by'),
        ('app.models.manual', 'ManualFolder', 'created_by'),
        ('app.models.manual', 'Manual', 'uploaded_by'),
        ('app.models.key_management', 'KeyFolder', 'created_by'),
        ('app.models.key_management', 'KeyPerson', 'created_by'),
        ('app.models.key_management', 'KeyItem', 'created_by'),
        ('app.models.key_management', 'KeyHandover', 'issuer_user_id'),
        ('app.models.shortlink', 'ShortLink', 'created_by'),
        ('app.models.meetings', 'Meeting', 'created_by'),
        ('app.models.booking', 'BookingForm', 'created_by'),
        ('app.models.booking_personal', 'BookingPersonalEvent', 'created_by'),
        ('app.models.booking_personal', 'BookingPersonalTemplate', 'created_by'),
        ('app.models.credential', 'CredentialFolder', 'created_by'),
        ('app.models.credential', 'Credential', 'created_by'),
        ('app.models.todo', 'TodoItem', 'created_by_id'),
    ]
    import importlib
    existing_tables = set(db.inspect(db.session.connection()).get_table_names())
    for mod_name, cls_name, field in reassignments:
        try:
            mod = importlib.import_module(mod_name)
            model = getattr(mod, cls_name)
            if model.__tablename__ not in existing_tables:
                continue
            col = getattr(model, field)
            model.query.filter(col == user_id).update(
                {field: sentinel_id}, synchronize_session=False
            )
        except Exception:
            current_app.logger.exception(
                'Ownership reassignment failed for %s.%s (user %s)', cls_name, field, user_id
            )


def _cleanup_remaining_user_fks(user_id: int) -> None:
    """Delete personal module rows and NULL out nullable attribution FKs."""
    deletes = [
        ('app.models.notification', 'PushDeliveryLog', 'user_id'),
        ('app.models.media_downloader', 'MediaDownloadJob', 'user_id'),
        ('app.models.onlyoffice_session', 'OnlyOfficeSession', 'user_id'),
        ('app.models.calendar', 'CalendarSyncSource', 'created_by'),
        ('app.models.kanban', 'KanbanBoardMember', 'user_id'),
        ('app.models.kanban', 'KanbanCardAssignee', 'user_id'),
        ('app.models.kanban', 'KanbanChecklistItemAssignee', 'user_id'),
        ('app.models.kanban', 'KanbanCardVote', 'user_id'),
        ('app.models.kanban', 'KanbanActivityRead', 'user_id'),
        ('app.models.kanban', 'KanbanBoardView', 'user_id'),
        ('app.models.kanban', 'KanbanBoardNotificationPreference', 'user_id'),
        ('app.models.duty_roster', 'DutyPersonConfig', 'user_id'),
        ('app.models.duty_roster', 'DutyPersonVacationYear', 'user_id'),
        ('app.models.duty_roster', 'DutyRosterPlanner', 'user_id'),
        ('app.models.duty_roster', 'DutyTimeEntry', 'user_id'),
    ]
    nullifies = [
        ('app.models.file', 'Folder', 'deleted_by'),
        ('app.models.file', 'File', 'deleted_by'),
        ('app.models.kanban', 'KanbanChecklistItem', 'assignee_id'),
        ('app.models.kanban', 'KanbanActivity', 'user_id'),
        ('app.models.event', 'EventAssignment', 'user_id'),
        ('app.models.event', 'EventTodoItem', 'completed_by_id'),
        ('app.models.event', 'EventTodoItem', 'assigned_to_user_id'),
        ('app.models.booking', 'BookingRequest', 'booked_by_user_id'),
        ('app.models.booking', 'BookingRequest', 'issue_reported_by'),
        ('app.models.booking', 'BookingRequest', 'rejected_by'),
        ('app.models.booking', 'BookingRequest', 'accepted_by'),
        ('app.models.booking', 'BookingRequestMessage', 'created_by'),
        ('app.models.booking', 'BookingRequestApproval', 'user_id'),
        ('app.models.meetings', 'Meeting', 'ended_by'),
        ('app.models.whitelist', 'WhitelistEntry', 'created_by'),
        ('app.models.key_management', 'KeyPerson', 'user_id'),
        ('app.models.key_management', 'KeyItem', 'last_inventory_by_id'),
        ('app.models.todo', 'TodoItem', 'assignee_id'),
        ('app.models.todo', 'TodoItem', 'completed_by_id'),
        ('app.models.team', 'TeamInviteCode', 'created_by_id'),
        ('app.models.duty_roster', 'DutyRoster', 'created_by_id'),
        ('app.models.duty_roster', 'DutyRosterColumn', 'user_id'),
        ('app.models.music', 'MusicQueue', 'added_by'),
    ]
    import importlib
    existing_tables = set(db.inspect(db.session.connection()).get_table_names())
    for mod_name, cls_name, field in deletes:
        try:
            mod = importlib.import_module(mod_name)
            model = getattr(mod, cls_name)
            if model.__tablename__ not in existing_tables:
                continue
            col = getattr(model, field)
            model.query.filter(col == user_id).delete(synchronize_session=False)
        except Exception:
            current_app.logger.exception(
                'Personal row cleanup failed for %s.%s (user %s)', cls_name, field, user_id
            )
    for mod_name, cls_name, field in nullifies:
        try:
            mod = importlib.import_module(mod_name)
            model = getattr(mod, cls_name)
            if model.__tablename__ not in existing_tables:
                continue
            col = getattr(model, field)
            model.query.filter(col == user_id).update(
                {field: None}, synchronize_session=False
            )
        except Exception:
            current_app.logger.exception(
                'Nullable FK cleanup failed for %s.%s (user %s)', cls_name, field, user_id
            )


def erase_user_account(user) -> None:
    """Permanently remove a user and dependent rows. Caller commits."""
    if is_deleted_user_sentinel(user):
        raise ValueError('Cannot delete system Deleted User sentinel')

    user_id = user.id
    sentinel = get_or_create_deleted_user()
    sentinel_id = sentinel.id

    # Profile picture on disk
    if user.profile_picture:
        try:
            project_root = os.path.dirname(current_app.root_path)
            upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'profile_pics')
            old_path = os.path.join(upload_dir, user.profile_picture)
            if os.path.exists(old_path):
                os.remove(old_path)
        except OSError:
            pass

    from app.models.guest import GuestShareAccess
    GuestShareAccess.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.role import UserModuleRole
    UserModuleRole.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.notification import (
        NotificationSettings,
        ChatNotificationSettings,
        PushSubscription,
        NotificationLog,
    )
    NotificationSettings.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    ChatNotificationSettings.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    PushSubscription.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    NotificationLog.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.api_token import ApiToken
    ApiToken.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.app_password import AppPassword
    AppPassword.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.user_session import UserSession
    UserSession.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.inventory import ProductFavorite, SavedFilter
    ProductFavorite.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    SavedFilter.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.wiki import WikiFavorite
    WikiFavorite.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.credential import CredentialFavorite
    CredentialFavorite.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.comment import CommentMention
    CommentMention.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.music import MusicProviderToken
    MusicProviderToken.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.booking import BookingFormRoleUser
    BookingFormRoleUser.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    from app.models.passkey import UserPasskey
    if UserPasskey.__tablename__ in db.inspect(db.session.connection()).get_table_names():
        UserPasskey.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    try:
        from app.models.cookie_consent import CookieConsentLog
        CookieConsentLog.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    except Exception:
        current_app.logger.exception('Cookie-consent cleanup failed for user %s', user_id)

    try:
        from app.models.cloud_import import CloudImportConnection, CloudImportJob, KanbanImportJob
        CloudImportJob.query.filter_by(user_id=user_id).delete(synchronize_session=False)
        KanbanImportJob.query.filter_by(user_id=user_id).delete(synchronize_session=False)
        CloudImportConnection.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    except Exception:
        current_app.logger.exception('Cloud-import cleanup failed for user %s', user_id)

    try:
        from app.models.file_converter import ConversionJob
        ConversionJob.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    except Exception:
        current_app.logger.exception('Conversion-job cleanup failed for user %s', user_id)

    try:
        from app.models.file import FileStorageException, FolderFavorite, ResourceACL
        FileStorageException.query.filter_by(user_id=user_id).delete(synchronize_session=False)
        FolderFavorite.query.filter_by(user_id=user_id).delete(synchronize_session=False)
        ResourceACL.query.filter_by(grantee_user_id=user_id).delete(synchronize_session=False)
    except Exception:
        current_app.logger.exception('File ACL/favorite cleanup failed for user %s', user_id)

    try:
        from app.models.calendar import EventParticipant
        EventParticipant.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    except Exception:
        current_app.logger.exception('Calendar participant cleanup failed for user %s', user_id)

    try:
        from app.models.meetings import MeetingInvite
        MeetingInvite.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    except Exception:
        current_app.logger.exception('Meeting invite cleanup failed for user %s', user_id)

    try:
        _erase_chat_data(user_id)
    except Exception:
        current_app.logger.exception('Chat erasure failed for user %s', user_id)

    try:
        _erase_email_data(user_id)
    except Exception:
        current_app.logger.exception('Email erasure failed for user %s', user_id)

    try:
        _erase_survey_data(user, sentinel_id)
    except Exception:
        current_app.logger.exception('Survey erasure failed for user %s', user_id)

    try:
        _anonymize_share_access_logs(user)
    except Exception:
        current_app.logger.exception('ShareAccessLog anonymization failed for user %s', user_id)

    from app.models.contact import ContactFavorite
    ContactFavorite.query.filter_by(user_id=user_id).delete(synchronize_session=False)

    _reassign_shared_ownership(user_id, sentinel_id)
    _cleanup_remaining_user_fks(user_id)

    from app.models.team import Team, TeamMember
    from app.utils.team_chat import sync_team_chat_members
    Team.query.filter_by(leader_id=user_id).update({'leader_id': None}, synchronize_session=False)
    former_team_ids = [m.team_id for m in TeamMember.query.filter_by(user_id=user_id).all()]
    TeamMember.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    if former_team_ids:
        for team in Team.query.filter(Team.id.in_(former_team_ids)).all():
            sync_team_chat_members(team)

    # Soft-anonymize checkout / booking rows that reference the person by name/email
    try:
        from app.models.inventory import Checkout
        Checkout.query.filter(Checkout.borrower_id == user_id).update({
            'borrower_id': None,
            'borrower_name': '[gelöscht]',
            'contact_email': None,
        }, synchronize_session=False)
    except Exception:
        current_app.logger.exception('Checkout anonymization failed for user %s', user_id)

    try:
        from app.models.booking import BookingRequest
        if user.email:
            BookingRequest.query.filter_by(email=user.email).update({
                'applicant_name': '[gelöscht]',
                'email': f'deleted+{user_id}@invalid.local',
            }, synchronize_session=False)
    except Exception:
        current_app.logger.exception('Booking anonymization failed for user %s', user_id)

    db.session.flush()
    db.session.expunge(user)
    db.session.delete(db.session.get(type(user), user_id))
