"""Ownership claiming for resources orphaned to the 'Deleted User' sentinel."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any

from app import db
from app.utils.account_deletion import DELETED_USER_EMAIL, get_or_create_deleted_user


@dataclass(frozen=True)
class ClaimableSpec:
    module_path: str
    class_name: str
    owner_field: str
    access_module: str
    title_attr: str = 'name'
    label_key: str = ''


CLAIMABLE_RESOURCES: dict[str, ClaimableSpec] = {
    'kanban_board': ClaimableSpec('app.models.kanban', 'KanbanBoard', 'created_by', 'kanban', 'title', 'ownership.type.kanban_board'),
    'wiki_page': ClaimableSpec('app.models.wiki', 'WikiPage', 'created_by', 'wiki', 'title', 'ownership.type.wiki_page'),
    'folder': ClaimableSpec('app.models.file', 'Folder', 'created_by', 'files', 'name', 'ownership.type.folder'),
    'file': ClaimableSpec('app.models.file', 'File', 'uploaded_by', 'files', 'name', 'ownership.type.file'),
    'calendar': ClaimableSpec('app.models.calendar', 'Calendar', 'owner_id', 'calendar', 'name', 'ownership.type.calendar'),
    'event': ClaimableSpec('app.models.event', 'Event', 'owner_id', 'events', 'title', 'ownership.type.event'),
    'canvas': ClaimableSpec('app.models.canvas', 'CanvasDocument', 'created_by', 'canvas', 'name', 'ownership.type.canvas'),
    'excalidraw': ClaimableSpec('app.models.excalidraw', 'ExcalidrawDrawing', 'created_by', 'excalidraw', 'name', 'ownership.type.excalidraw'),
    'protocol': ClaimableSpec('app.models.protocol', 'Protocol', 'created_by', 'protocols', 'title', 'ownership.type.protocol'),
    'manual': ClaimableSpec('app.models.manual', 'Manual', 'uploaded_by', 'manuals', 'title', 'ownership.type.manual'),
    'survey': ClaimableSpec('app.models.survey', 'Survey', 'created_by', 'surveys', 'title', 'ownership.type.survey'),
    'booking_form': ClaimableSpec('app.models.booking', 'BookingForm', 'created_by', 'bookings', 'title', 'ownership.type.booking_form'),
    'contact': ClaimableSpec('app.models.contact', 'Contact', 'created_by', 'contacts', 'name', 'ownership.type.contact'),
    'shortlink': ClaimableSpec('app.models.shortlink', 'ShortLink', 'created_by', 'shortlinks', 'slug', 'ownership.type.shortlink'),
    'credential_folder': ClaimableSpec('app.models.credential', 'CredentialFolder', 'created_by', 'credentials', 'name', 'ownership.type.credential_folder'),
    'credential': ClaimableSpec('app.models.credential', 'Credential', 'created_by', 'credentials', 'title', 'ownership.type.credential'),
}


def _load_model(spec: ClaimableSpec):
    mod = importlib.import_module(spec.module_path)
    return getattr(mod, spec.class_name)


def _get_sentinel_id() -> int | None:
    from app.models.user import User

    sentinel = User.query.filter_by(email=DELETED_USER_EMAIL).first()
    return sentinel.id if sentinel is not None else None


def _user_in_team(user_id: int, team_id: int | None) -> bool:
    if not team_id:
        return True
    from app.models.team import TeamMember

    return TeamMember.query.filter_by(user_id=user_id, team_id=team_id).first() is not None


def _canonical_module_key(access_module: str) -> str:
    if access_module.startswith('module_'):
        return access_module
    if access_module == 'bookings':
        return 'module_booking'
    return f'module_{access_module}'


def can_user_claim_resource(user, resource_type: str, obj: Any) -> bool:
    """True when `user` may claim ownership of `obj` from 'Deleted User'."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if not getattr(user, 'is_active', False) or getattr(user, 'is_guest', False):
        return False
    if (getattr(user, 'email', None) or '').lower() == DELETED_USER_EMAIL:
        return False

    spec = CLAIMABLE_RESOURCES.get(resource_type)
    if spec is None or obj is None:
        return False

    from app.utils.common import is_module_enabled
    module_key = _canonical_module_key(spec.access_module)
    if not is_module_enabled(module_key):
        return False

    sentinel_id = _get_sentinel_id()
    if sentinel_id is None or getattr(obj, spec.owner_field, None) != sentinel_id:
        return False

    visibility = (getattr(obj, 'visibility', None) or getattr(obj, 'space', None) or '').lower()
    if resource_type in ('credential', 'credential_folder') and visibility in ('', 'private'):
        return False

    if getattr(user, 'is_admin', False):
        return True

    if resource_type == 'kanban_board':
        from app.utils.kanban_access import can_view_board

        return can_view_board(user, obj, allow_closed=True)

    from app.utils.access_control import has_module_access

    if not has_module_access(user, module_key):
        return False

    visibility = (getattr(obj, 'visibility', None) or getattr(obj, 'space', None) or '').lower()
    if visibility == 'private':
        return False
    team_id = getattr(obj, 'team_id', None)
    if team_id and not _user_in_team(user.id, team_id):
        return False

    return True


def claim_resource_ownership(user, resource_type: str, resource_id: int) -> tuple[bool, str, Any]:
    """Claim ownership of an orphaned resource for `user`. Returns (ok, code, obj)."""
    spec = CLAIMABLE_RESOURCES.get(resource_type)
    if spec is None:
        return False, 'invalid_type', None

    model = _load_model(spec)
    obj = db.session.get(model, resource_id)
    if obj is None:
        return False, 'not_found', None

    sentinel = get_or_create_deleted_user()
    if getattr(obj, spec.owner_field, None) != sentinel.id:
        return False, 'already_claimed', obj

    if not can_user_claim_resource(user, resource_type, obj):
        return False, 'forbidden', obj

    setattr(obj, spec.owner_field, user.id)
    db.session.commit()
    return True, 'ok', obj


def list_claimable_resources_for_user(user, limit_per_type: int = 50) -> list[dict[str, Any]]:
    """Return all 'Deleted User' resources claimable by `user`."""
    sentinel_id = _get_sentinel_id()
    if sentinel_id is None:
        return []

    from app.utils.common import is_module_enabled

    results: list[dict[str, Any]] = []
    for rtype, spec in CLAIMABLE_RESOURCES.items():
        if not is_module_enabled(_canonical_module_key(spec.access_module)):
            continue
        try:
            model = _load_model(spec)
            col = getattr(model, spec.owner_field)
            rows = model.query.filter(col == sentinel_id).limit(limit_per_type).all()
        except Exception:
            continue
        for obj in rows:
            if not can_user_claim_resource(user, rtype, obj):
                continue
            title = getattr(obj, spec.title_attr, None) or f'#{obj.id}'
            results.append({
                'resource_type': rtype,
                'resource_id': obj.id,
                'title': str(title),
                'label_key': spec.label_key,
            })
    return results
