"""Shared chat send helpers used by web and API routes."""

from __future__ import annotations

import logging

from flask import current_app

from app import db
from app.models.chat import ChatMember, ChatMessage
from app.utils.chat_mentions import record_message_mentions, unread_mention_counts_for_users
from app.utils.chat_unread import total_unread_counts_for_users
from app.utils.dashboard_events import emit_dashboard_update
from app.utils.notifications import enqueue_chat_notification

logger = logging.getLogger(__name__)


def emit_chat_live(chat_id, event_type, data=None):
    """Publiziert ein Chat-SSE-Event; ohne Redis ein No-Op."""
    try:
        from app.blueprints.sse import emit_chat_update
        payload = dict(data or {})
        payload.setdefault("chat_id", chat_id)
        emit_chat_update(chat_id, event_type, payload)
    except Exception:
        logger.debug("Chat-SSE-Emit übersprungen", exc_info=True)


def resolve_message_type(filename, mimetype):
    ext = filename.rsplit(".", 1)[1].lower() if "." in (filename or "") else ""
    mimetype = (mimetype or "").lower()
    if ext in {"png", "jpg", "jpeg", "gif", "webp"} or mimetype.startswith("image/"):
        return "image"
    if ext in {"mp4", "mov", "avi"} or mimetype.startswith("video/"):
        return "video"
    if ext in {"mp3", "wav", "m4a", "aac", "ogg"} or mimetype.startswith("audio/") or (filename or "").startswith("voice_message"):
        return "voice"
    if ext == "webm":
        return "voice" if mimetype.startswith("audio/") or (filename or "").startswith("voice_message") else "video"
    return "file"


def safe_upload_filename(raw_filename, prefix_timestamp):
    """Build a safe timestamped filename, preserving extension even if stem is stripped."""
    from werkzeug.utils import secure_filename

    ext = raw_filename.rsplit(".", 1)[1].lower() if "." in (raw_filename or "") else ""
    safe_name = secure_filename(raw_filename or "")
    if not safe_name or ("." not in safe_name and ext):
        safe_name = f"file.{ext}" if ext else "file"
    return f"{prefix_timestamp}_{safe_name}", safe_name


def user_can_manage_chat(user, chat):
    """Only chat creator or admin (never guest accounts) may edit/delete a group chat."""
    if not user or not chat or getattr(user, "is_guest", False):
        return False
    if getattr(user, "is_admin", False):
        return True
    return chat.created_by is not None and int(chat.created_by) == int(user.id)


def user_can_view_calendar_event(user, event):
    """Check whether `user` is allowed to view/share/RSVP to `event`."""
    from app.models.calendar import EventParticipant
    from app.utils.multi_calendars import can_view_calendar, is_calendar_multi_enabled

    if not user or not event:
        return False, None, "Keine Berechtigung für diesen Termin."

    participation = EventParticipant.query.filter_by(
        event_id=event.id, user_id=user.id
    ).first()
    if participation and participation.status == "removed":
        return False, participation, "Sie wurden aus diesem Termin entfernt."

    if (
        event.created_by == user.id
        or participation is not None
        or bool(getattr(event, "is_public", False))
    ):
        return True, participation, None

    if event.calendar is not None:
        if can_view_calendar(user, event.calendar):
            return True, participation, None
        return False, participation, "Keine Berechtigung für diesen Termin."

    if is_calendar_multi_enabled():
        return False, participation, "Keine Berechtigung für diesen Termin."

    return True, participation, None


def sanitize_poll_metadata(raw_metadata):
    """Normalize poll metadata with server-generated option IDs and bounded fields."""
    if not isinstance(raw_metadata, dict):
        return {}
    question = str(raw_metadata.get("question") or "").strip()[:250]
    description = str(raw_metadata.get("description") or "").strip()[:1500]
    allow_multiple = bool(raw_metadata.get("allow_multiple", False))
    raw_options = raw_metadata.get("options")
    options = []
    if isinstance(raw_options, list):
        for opt in raw_options:
            if not isinstance(opt, dict):
                continue
            opt_text = str(opt.get("text") or "").strip()[:200]
            if not opt_text:
                continue
            options.append({
                "id": f"opt_{len(options) + 1}",
                "text": opt_text,
                "votes": [],
            })
            if len(options) >= 8:
                break
    return {
        "question": question,
        "description": description,
        "options": options,
        "allow_multiple": allow_multiple,
        "total_votes": 0,
    }


def has_structured_message_content(message_type, metadata):
    if not isinstance(metadata, dict):
        return False
    if message_type == "folder_link":
        folder_id = metadata.get("folder_id")
        folder_name = (metadata.get("folder_name") or "").strip()
        try:
            has_folder_id = int(folder_id) > 0
        except (TypeError, ValueError):
            has_folder_id = False
        return has_folder_id or bool(folder_name)
    if message_type == "calendar_event":
        return bool((metadata.get("title") or "").strip())
    if message_type == "poll":
        question = (metadata.get("question") or "").strip()
        options = metadata.get("options") if isinstance(metadata.get("options"), list) else []
        valid_options = [
            option for option in options
            if isinstance(option, dict) and (option.get("text") or "").strip()
        ]
        return bool(question and len(valid_options) >= 2)
    if message_type == "meeting":
        try:
            meeting_id = int(metadata.get("meeting_id"))
        except (TypeError, ValueError):
            meeting_id = 0
        return meeting_id > 0 or bool((metadata.get("join_url") or "").strip())
    return False


def persist_outgoing_message(*, chat, sender_id, content, message_type, media_url, metadata):
    """Insert a chat message, enqueue push, emit dashboard unread updates."""
    message = ChatMessage(
        chat_id=chat.id,
        sender_id=sender_id,
        content=content,
        message_type=message_type,
        media_url=media_url,
    )
    if isinstance(metadata, dict):
        message.set_metadata(metadata)
    db.session.add(message)
    db.session.commit()

    try:
        explicit_user_ids = metadata.get("mentioned_user_ids") if isinstance(metadata, dict) else None
        record_message_mentions(
            message,
            chat_id=chat.id,
            sender_id=sender_id,
            content=content,
            explicit_user_ids=explicit_user_ids,
            commit=True,
        )
    except Exception:
        logger.warning("Chat-Mention-Erfassung fehlgeschlagen", exc_info=True)

    try:
        enqueue_chat_notification(
            chat_id=chat.id,
            sender_id=sender_id,
            message_content=content or f"[{message_type}]",
            chat_name=chat.name,
            message_id=message.id,
        )
    except Exception:
        logger.warning("Chat-Push-Benachrichtigung fehlgeschlagen", exc_info=True)

    try:
        chat_members = ChatMember.query.filter_by(chat_id=chat.id).all()
        member_ids = [member.user_id for member in chat_members if member.user_id != sender_id]
        if member_ids:
            unread_by_user = total_unread_counts_for_users(member_ids)
            mention_by_user = unread_mention_counts_for_users(member_ids)
            for user_id in member_ids:
                emit_dashboard_update(
                    user_id,
                    "chat_update",
                    {
                        "count": unread_by_user.get(user_id, 0),
                        "mention_count": mention_by_user.get(user_id, 0),
                    },
                )
    except Exception as exc:
        current_app.logger.error("Fehler beim Senden der Dashboard-Updates für Chat: %s", exc)

    emit_chat_live(
        chat.id,
        "message",
        {"chat_id": chat.id, "message_id": message.id, "sender_id": sender_id},
    )

    return message
