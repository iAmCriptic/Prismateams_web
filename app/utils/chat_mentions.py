"""Helpers for explicit @mentions in chat messages."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable

from sqlalchemy import func

from app import db
from app.models.chat import ChatMember, ChatMessage, ChatMessageMention
from app.models.user import User


def _boundary_match(text_lower: str, needle_lower: str) -> bool:
    """Return True if @needle_lower appears in text_lower on a token boundary."""
    if not needle_lower:
        return False
    pattern = r'(?:^|(?<=\s)|(?<=[^\w@]))@' + re.escape(needle_lower) + r'(?=$|[\s.,!?;:)\]}\'"/\\])'
    return bool(re.search(pattern, text_lower))


def extract_mentioned_users(
    content: str | None,
    chat_id: int,
    *,
    sender_id: int | None = None,
    explicit_user_ids: Iterable[int] | None = None,
) -> list[User]:
    """
    Resolve explicit @mentions in `content` (plus optional `explicit_user_ids`)
    against active members of `chat_id`, excluding `sender_id`.
    """
    if not chat_id:
        return []

    members = (
        User.query.join(ChatMember, ChatMember.user_id == User.id)
        .filter(
            ChatMember.chat_id == int(chat_id),
            User.is_active.is_(True),
        )
        .all()
    )
    if sender_id is not None:
        members = [u for u in members if u.id != int(sender_id)]
    if not members:
        return []

    by_id = {u.id: u for u in members}
    matched_ids: list[int] = []
    seen: set[int] = set()

    if explicit_user_ids:
        for raw_id in explicit_user_ids:
            try:
                uid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if uid in by_id and uid not in seen:
                seen.add(uid)
                matched_ids.append(uid)

    text = (content or "").strip()
    if "@" in text:
        text_lower = text.lower()
        # Longest full names first so "@Max Mustermann" matches before "@Max"
        sorted_members = sorted(
            members,
            key=lambda u: len((u.full_name or "").strip()),
            reverse=True,
        )
        first_name_counts: dict[str, int] = {}
        for u in members:
            fn = (u.first_name or "").strip().lower()
            if fn:
                first_name_counts[fn] = first_name_counts.get(fn, 0) + 1

        for u in sorted_members:
            if u.id in seen:
                continue
            full_name = (u.full_name or "").strip().lower()
            email = (u.email or "").strip().lower()
            first_name = (u.first_name or "").strip().lower()

            matched = False
            if full_name and _boundary_match(text_lower, full_name):
                matched = True
            elif email and _boundary_match(text_lower, email):
                matched = True
            elif first_name and first_name_counts.get(first_name, 0) == 1 and _boundary_match(text_lower, first_name):
                matched = True

            if matched:
                seen.add(u.id)
                matched_ids.append(u.id)

    return [by_id[uid] for uid in matched_ids]


def record_message_mentions(
    message: ChatMessage,
    *,
    chat_id: int,
    sender_id: int | None,
    content: str | None,
    explicit_user_ids: Iterable[int] | None = None,
    commit: bool = True,
) -> list[int]:
    """Create ChatMessageMention rows for all mentioned chat members."""
    if not message or not message.id or not chat_id:
        return []

    users = extract_mentioned_users(
        content,
        chat_id,
        sender_id=sender_id,
        explicit_user_ids=explicit_user_ids,
    )
    if not users:
        return []

    existing_user_ids = {
        row[0]
        for row in db.session.query(ChatMessageMention.user_id)
        .filter(
            ChatMessageMention.message_id == message.id,
            ChatMessageMention.user_id.in_([u.id for u in users]),
        )
        .all()
    }
    created_ids: list[int] = []
    for u in users:
        if u.id not in existing_user_ids:
            db.session.add(
                ChatMessageMention(
                    message_id=message.id,
                    chat_id=chat_id,
                    user_id=u.id,
                    is_read=False,
                )
            )
            existing_user_ids.add(u.id)
            created_ids.append(u.id)

    if created_ids and commit:
        db.session.commit()
    return created_ids


def mark_chat_mentions_read(user_id: int, chat_id: int, *, commit: bool = False) -> int:
    """Mark all unread mentions in `chat_id` for `user_id` as read."""
    if not user_id or not chat_id:
        return 0
    updated = (
        ChatMessageMention.query.filter_by(
            user_id=int(user_id),
            chat_id=int(chat_id),
            is_read=False,
        ).update(
            {
                ChatMessageMention.is_read: True,
                ChatMessageMention.read_at: datetime.utcnow(),
            },
            synchronize_session=False,
        )
    )
    if commit and updated:
        db.session.commit()
    return int(updated or 0)


def unread_mention_counts_for_users(user_ids: Iterable[int]) -> dict[int, int]:
    """Unread mention counts per user (one GROUP BY query)."""
    ids = sorted({int(uid) for uid in user_ids if uid is not None})
    if not ids:
        return {}
    rows = (
        db.session.query(ChatMessageMention.user_id, func.count(ChatMessageMention.id))
        .join(ChatMessage, ChatMessage.id == ChatMessageMention.message_id)
        .filter(
            ChatMessageMention.user_id.in_(ids),
            ChatMessageMention.is_read.is_(False),
            ChatMessage.is_deleted.is_(False),
        )
        .group_by(ChatMessageMention.user_id)
        .all()
    )
    counts = {uid: 0 for uid in ids}
    for uid, count in rows:
        counts[int(uid)] = int(count or 0)
    return counts


def unread_mention_count_for_user(user_id: int | None) -> int:
    """Total unread chat mentions for a single user."""
    if user_id is None:
        return 0
    return unread_mention_counts_for_users([user_id]).get(int(user_id), 0)


def unread_mention_chat_ids_for_user(user_id: int | None) -> set[int]:
    """Set of chat IDs where `user_id` has at least one unread mention."""
    if user_id is None:
        return set()
    rows = (
        db.session.query(ChatMessageMention.chat_id)
        .join(ChatMessage, ChatMessage.id == ChatMessageMention.message_id)
        .filter(
            ChatMessageMention.user_id == int(user_id),
            ChatMessageMention.is_read.is_(False),
            ChatMessage.is_deleted.is_(False),
        )
        .distinct()
        .all()
    )
    return {int(row[0]) for row in rows}
