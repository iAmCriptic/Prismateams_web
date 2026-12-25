"""Erweiterte Backup-Export/Import-Funktionen für neue Module (Backup 1.1)."""
from __future__ import annotations

import base64
import json
import os
from datetime import datetime
from typing import Dict, List, Optional, Any

from flask import current_app

from app import db
from app.models import (
    User, Chat, ChatPin, Folder, ResourceACL, FolderFavorite,
    Calendar, CalendarEvent, CalendarSyncSource, PublicCalendarFeed,
    Contact, ShortLink,
    Event, EventAppointment, EventAssignment, EventInventoryNeed, EventContact, EventTimelineItem,
    MusicSettings, MusicWish, MusicQueue,
    MediaDownloadJob,
    AssessmentUser, AssessmentRole, AssessmentUserRole, AssessmentUserList, AssessmentStandType,
    AssessmentList, AssessmentListSubject, AssessmentRoom, AssessmentStand,
    AssessmentCriterion, AssessmentEvaluation, AssessmentEvaluationScore,
    AssessmentVisitorEvaluation, AssessmentVisitorEvaluationScore,
    AssessmentWarning, AssessmentRoomInspection, AssessmentAppSetting,
    ExcalidrawDrawing, ExcalidrawDrawingVersion,
)
from app.models.role import UserModuleRole
from app.models.booking import (
    BookingRoom, BookingForm, BookingFormField, BookingFormImage, BookingRequest, BookingRequestField,
    BookingFormRole, BookingFormRoleUser, BookingRequestApproval,
)
from app.utils.backup.file_io import (
    parse_date,
    parse_dt,
    parse_time,
    read_file_base64,
    upload_root,
    write_base64_file,
)


from app.utils.backup_lookups import (
    id_name_map,
    lookup_entity,
    lookup_entity_name,
    lookup_team_name,
    lookup_user_email,
    objects_by_name,
)


def _user_email(user_id) -> Optional[str]:
    return lookup_user_email(user_id)


def _resolve_user(email, user_map, current_user_id):
    if email and email in user_map:
        return user_map[email]
    return current_user_id


def export_user_module_roles() -> List[Dict]:
    roles = UserModuleRole.query.all()
    return [{
        'user_email': _user_email(r.user_id),
        'module_key': r.module_key,
        'has_access': r.has_access,
    } for r in roles]


def import_user_module_roles(data: List[Dict], user_map: Dict[str, int], current_user_id=None):
    existing_roles = {(r.user_id, r.module_key): r for r in UserModuleRole.query.all()}
    for row in data:
        uid = _resolve_user(row.get('user_email'), user_map, current_user_id)
        module_key = row.get('module_key') or row.get('module_name')
        if not uid or not module_key:
            continue
        existing = existing_roles.get((uid, module_key))
        if existing:
            existing.has_access = bool(row.get('has_access', True))
        else:
            db.session.add(UserModuleRole(
                user_id=uid,
                module_key=module_key,
                has_access=bool(row.get('has_access', True)),
            ))


def export_chat_pins() -> List[Dict]:
    pins = ChatPin.query.all()
    return [{
        'user_email': _user_email(p.user_id),
        'chat_name': lookup_entity_name('chat', p.chat_id),
        'created_at': p.created_at.isoformat() if getattr(p, 'created_at', None) else None,
    } for p in pins]


def import_chat_pins(data: List[Dict], chat_map: Dict[str, int], user_map: Dict[str, int], current_user_id=None):
    existing_pins = {(p.user_id, p.chat_id) for p in ChatPin.query.all()}
    for row in data:
        chat_name = row.get('chat_name')
        if not chat_name or chat_name not in chat_map:
            continue
        uid = _resolve_user(row.get('user_email'), user_map, current_user_id)
        if not uid:
            continue
        chat_id = chat_map[chat_name]
        if (uid, chat_id) not in existing_pins:
            db.session.add(ChatPin(user_id=uid, chat_id=chat_id))
            existing_pins.add((uid, chat_id))


def export_calendars() -> List[Dict]:
    out = []
    for c in Calendar.query.all():
        out.append({
            'name': c.name,
            'calendar_type': c.calendar_type,
            'owner_email': _user_email(c.owner_id),
            'team_name': lookup_team_name(getattr(c, 'team_id', None)),
            'color': c.color,
            'is_default': bool(getattr(c, 'is_default', False)),
            'hidden_from_others': bool(getattr(c, 'hidden_from_others', False)),
            'created_at': c.created_at.isoformat() if c.created_at else None,
            '_export_id': c.id,
        })
    return out


def import_calendars(data: List[Dict], user_map: Dict[str, int], current_user_id=None) -> Dict[int, int]:
    """Map: backup calendar id -> local id"""
    from app.models.team import Team
    id_map = {}
    teams_by_name = objects_by_name(Team)
    for row in data:
        owner_id = _resolve_user(row.get('owner_email'), user_map, current_user_id)
        team_id = None
        if row.get('team_name'):
            team = teams_by_name.get(row.get('team_name'))
            if team:
                team_id = team.id
        existing = Calendar.query.filter_by(
            name=row.get('name'),
            calendar_type=row.get('calendar_type', 'personal'),
            owner_id=owner_id,
            team_id=team_id,
        ).first()
        if existing:
            cal = existing
        else:
            cal = Calendar(
                name=row.get('name') or 'Kalender',
                calendar_type=row.get('calendar_type') or 'personal',
                owner_id=owner_id,
                team_id=team_id,
                color=row.get('color') or '#0d6efd',
                is_default=bool(row.get('is_default', False)),
                hidden_from_others=bool(row.get('hidden_from_others', False)),
            )
            db.session.add(cal)
            db.session.flush()
        if row.get('is_default'):
            cal.is_default = True
        if row.get('hidden_from_others') is not None:
            cal.hidden_from_others = bool(row.get('hidden_from_others'))
        if row.get('_export_id') is not None:
            id_map[int(row['_export_id'])] = cal.id
    return id_map


def export_calendar_sync_sources() -> List[Dict]:
    out = []
    for s in CalendarSyncSource.query.all():
        out.append({
            'name': getattr(s, 'name', None),
            'url': getattr(s, 'url', None),
            'owner_email': _user_email(getattr(s, 'owner_id', None) or getattr(s, 'created_by', None)),
            'is_active': getattr(s, 'is_active', True),
        })
    return out


def import_calendar_sync_sources(data: List[Dict], user_map: Dict[str, int], current_user_id=None):
    # Best-effort: skip if schema mismatch
    existing_urls = (
        {s.url for s in CalendarSyncSource.query.all() if getattr(s, 'url', None)}
        if hasattr(CalendarSyncSource, 'url') else set()
    )
    for row in data:
        try:
            url = row.get('url')
            if not url:
                continue
            if hasattr(CalendarSyncSource, 'url') and url in existing_urls:
                continue
            kwargs = {}
            if hasattr(CalendarSyncSource, 'url'):
                kwargs['url'] = url
            if hasattr(CalendarSyncSource, 'name'):
                kwargs['name'] = row.get('name') or 'Import'
            owner = _resolve_user(row.get('owner_email'), user_map, current_user_id)
            if hasattr(CalendarSyncSource, 'owner_id') and owner:
                kwargs['owner_id'] = owner
            if kwargs:
                db.session.add(CalendarSyncSource(**kwargs))
                existing_urls.add(url)
        except Exception as e:
            current_app.logger.warning(f'calendar_sync_sources import skip: {e}')


def export_public_calendar_feeds() -> List[Dict]:
    out = []
    for f in PublicCalendarFeed.query.all():
        out.append({
            'name': getattr(f, 'name', None),
            'token': getattr(f, 'token', None),
            'owner_email': _user_email(getattr(f, 'owner_id', None) or getattr(f, 'user_id', None)),
            'is_active': getattr(f, 'is_active', True),
        })
    return out


def import_public_calendar_feeds(data: List[Dict], user_map: Dict[str, int], current_user_id=None):
    existing_tokens = (
        {f.token for f in PublicCalendarFeed.query.all() if getattr(f, 'token', None)}
        if hasattr(PublicCalendarFeed, 'token') else set()
    )
    for row in data:
        try:
            token = row.get('token')
            if token and hasattr(PublicCalendarFeed, 'token'):
                if token in existing_tokens:
                    continue
                existing_tokens.add(token)
            kwargs = {}
            for field in ('name', 'token', 'is_active'):
                if hasattr(PublicCalendarFeed, field) and row.get(field) is not None:
                    kwargs[field] = row[field]
            owner = _resolve_user(row.get('owner_email'), user_map, current_user_id)
            if hasattr(PublicCalendarFeed, 'owner_id') and owner:
                kwargs['owner_id'] = owner
            elif hasattr(PublicCalendarFeed, 'user_id') and owner:
                kwargs['user_id'] = owner
            if kwargs:
                db.session.add(PublicCalendarFeed(**kwargs))
        except Exception as e:
            current_app.logger.warning(f'public_calendar_feeds import skip: {e}')


def export_resource_acls() -> List[Dict]:
    out = []
    for a in ResourceACL.query.all():
        folder_name = (
            lookup_entity_name('folder', a.resource_id)
            if a.resource_type == 'folder'
            else None
        )
        out.append({
            'resource_type': a.resource_type,
            'folder_name': folder_name,
            'grantee_email': _user_email(a.grantee_user_id),
            'grantee_team_id': getattr(a, 'grantee_team_id', None),
            'permission': a.permission,
            'created_by_email': _user_email(a.created_by),
        })
    return out


def import_resource_acls(data: List[Dict], folder_map: Dict[str, int], user_map: Dict[str, int], current_user_id=None):
    for row in data:
        if row.get('resource_type') != 'folder':
            continue
        folder_name = row.get('folder_name')
        if not folder_name or folder_name not in folder_map:
            continue
        creator = _resolve_user(row.get('created_by_email'), user_map, current_user_id)
        if not creator:
            continue
        grantee = None
        if row.get('grantee_email') or row.get('user_email'):
            grantee = _resolve_user(row.get('grantee_email') or row.get('user_email'), user_map, current_user_id)
        rid = folder_map[folder_name]
        existing = ResourceACL.query.filter_by(
            resource_type='folder',
            resource_id=rid,
            grantee_user_id=grantee,
        ).first()
        if existing:
            existing.permission = row.get('permission') or existing.permission
        else:
            db.session.add(ResourceACL(
                resource_type='folder',
                resource_id=rid,
                grantee_user_id=grantee,
                grantee_team_id=row.get('grantee_team_id'),
                permission=row.get('permission') or 'view',
                created_by=creator,
            ))


def export_folder_favorites() -> List[Dict]:
    return [{
        'folder_name': lookup_entity_name('folder', f.folder_id),
        'user_email': _user_email(f.user_id),
    } for f in FolderFavorite.query.all()]


def import_folder_favorites(data: List[Dict], folder_map: Dict[str, int], user_map: Dict[str, int], current_user_id=None):
    existing_favs = {(f.folder_id, f.user_id) for f in FolderFavorite.query.all()}
    for row in data:
        fname = row.get('folder_name')
        if not fname or fname not in folder_map:
            continue
        uid = _resolve_user(row.get('user_email'), user_map, current_user_id)
        if not uid:
            continue
        fid = folder_map[fname]
        if (fid, uid) not in existing_favs:
            db.session.add(FolderFavorite(folder_id=fid, user_id=uid))
            existing_favs.add((fid, uid))


def export_contacts() -> List[Dict]:
    return [{
        'salutation': c.salutation,
        'name': c.name,
        'sort_name': c.sort_name,
        'email': c.email,
        'phone': c.phone,
        'notes': c.notes,
        'old_folder_id': getattr(c, 'folder_id', None),
        'visibility': getattr(c, 'visibility', 'public'),
        'team_id': getattr(c, 'team_id', None),
        'team_name': lookup_team_name(c.team_id) if getattr(c, 'team_id', None) else None,
        'created_by_email': _user_email(c.created_by),
        'created_at': c.created_at.isoformat() if c.created_at else None,
        'updated_at': c.updated_at.isoformat() if getattr(c, 'updated_at', None) else None,
    } for c in Contact.query.all()]


def import_contacts(
    data: List[Dict],
    user_map: Dict[str, int],
    current_user_id=None,
    folder_map: Optional[Dict[int, int]] = None,
    team_map: Optional[Dict[str, int]] = None,
):
    from app.utils.backup.file_io import parse_dt, resolve_team_id

    all_contacts = Contact.query.all()
    contacts_by_email_vis = {(c.email, getattr(c, 'visibility', 'public'), getattr(c, 'team_id', None)): c for c in all_contacts if c.email}
    contacts_by_email = {c.email: c for c in all_contacts if c.email}
    contacts_by_name = {(c.name, c.phone, getattr(c, 'visibility', 'public'), getattr(c, 'team_id', None)): c for c in all_contacts}

    for row in data:
        email = (row.get('email') or '').strip() or None
        name = (row.get('name') or '').strip() or None
        if not name and not email:
            continue
        created_by = _resolve_user(row.get('created_by_email'), user_map, current_user_id)
        if not created_by:
            continue
        visibility = row.get('visibility') or 'public'
        resolved_team_id = resolve_team_id(
            row.get('team_name'),
            team_map,
            fallback_team_id=row.get('team_id'),
        )
        folder_id = (
            folder_map.get(row.get('old_folder_id'))
            if folder_map and row.get('old_folder_id') is not None
            else None
        )
        if email:
            existing = contacts_by_email_vis.get((email, visibility, resolved_team_id))
            if not existing and visibility == 'public' and resolved_team_id is None:
                existing = contacts_by_email.get(email)
        else:
            existing = contacts_by_name.get((name, row.get('phone'), visibility, resolved_team_id))
        if existing:
            existing.name = name or existing.name
            existing.sort_name = row.get('sort_name') or existing.sort_name
            existing.phone = row.get('phone')
            existing.notes = row.get('notes')
            existing.salutation = row.get('salutation')
            existing.visibility = visibility
            existing.team_id = resolved_team_id
            if folder_id is not None:
                existing.folder_id = folder_id
        else:
            db.session.add(Contact(
                salutation=row.get('salutation'),
                name=name or email,
                sort_name=row.get('sort_name') or name or email,
                email=email,
                phone=row.get('phone'),
                notes=row.get('notes'),
                folder_id=folder_id,
                created_by=created_by,
                visibility=visibility,
                team_id=resolved_team_id,
                created_at=parse_dt(row.get('created_at')),
                updated_at=parse_dt(row.get('updated_at')),
            ))


def export_portal_events() -> List[Dict]:
    return [{
        '_export_id': e.id,
        'name': e.name,
        'description': e.description,
        'default_location': e.default_location,
        'owner_email': _user_email(e.owner_id),
        'created_by_email': _user_email(e.created_by),
        'is_archived': e.is_archived,
        'archived_at': e.archived_at.isoformat() if e.archived_at else None,
        'created_at': e.created_at.isoformat() if e.created_at else None,
    } for e in Event.query.all()]


def import_portal_events(data: List[Dict], user_map: Dict[str, int], current_user_id=None) -> Dict[int, int]:
    id_map = {}
    existing_events = {(e.name, e.owner_id): e for e in Event.query.all()}
    for row in data:
        owner = _resolve_user(row.get('owner_email'), user_map, current_user_id)
        creator = _resolve_user(row.get('created_by_email'), user_map, current_user_id) or owner
        if not owner or not creator:
            continue
        existing = existing_events.get((row.get('name'), owner))
        if existing:
            ev = existing
        else:
            ev = Event(
                name=row.get('name') or 'Event',
                description=row.get('description'),
                default_location=row.get('default_location'),
                owner_id=owner,
                created_by=creator,
                is_archived=bool(row.get('is_archived')),
            )
            db.session.add(ev)
            db.session.flush()
        if row.get('_export_id') is not None:
            id_map[int(row['_export_id'])] = ev.id
    return id_map


def export_event_appointments() -> List[Dict]:
    return [{
        'event_export_id': a.event_id,
        'label': a.label,
        'description': a.description,
        'start_time': a.start_time.isoformat() if a.start_time else None,
        'end_time': a.end_time.isoformat() if a.end_time else None,
        'location': a.location,
        '_export_id': a.id,
    } for a in EventAppointment.query.all()]


def import_event_appointments(data: List[Dict], event_id_map: Dict[int, int]) -> Dict[int, int]:
    appt_map = {}
    for row in data:
        eid = event_id_map.get(row.get('event_export_id'))
        if not eid:
            continue
        appt = EventAppointment(
            event_id=eid,
            label=row.get('label') or 'Termin',
            description=row.get('description'),
            start_time=datetime.fromisoformat(row['start_time']) if row.get('start_time') else datetime.utcnow(),
            end_time=datetime.fromisoformat(row['end_time']) if row.get('end_time') else datetime.utcnow(),
            location=row.get('location'),
        )
        db.session.add(appt)
        db.session.flush()
        if row.get('_export_id') is not None:
            appt_map[int(row['_export_id'])] = appt.id
    return appt_map


def export_event_assignments() -> List[Dict]:
    return [{
        'event_export_id': a.event_id,
        'user_email': _user_email(getattr(a, 'user_id', None)),
        'role': getattr(a, 'role', None),
        'notes': getattr(a, 'notes', None),
    } for a in EventAssignment.query.all()]


def import_event_assignments(data: List[Dict], event_id_map: Dict[int, int], user_map: Dict[str, int], current_user_id=None):
    for row in data:
        eid = event_id_map.get(row.get('event_export_id'))
        uid = _resolve_user(row.get('user_email'), user_map, current_user_id)
        if not eid or not uid:
            continue
        kwargs = {'event_id': eid}
        if hasattr(EventAssignment, 'user_id'):
            kwargs['user_id'] = uid
        if hasattr(EventAssignment, 'role'):
            kwargs['role'] = row.get('role')
        if hasattr(EventAssignment, 'notes'):
            kwargs['notes'] = row.get('notes')
        try:
            db.session.add(EventAssignment(**kwargs))
        except Exception as e:
            current_app.logger.warning(f'event_assignment skip: {e}')


def export_event_inventory_needs() -> List[Dict]:
    return [{
        'appointment_export_id': n.appointment_id,
        'product_name': getattr(n, 'product_name', None) or getattr(n, 'notes', None),
        'quantity': getattr(n, 'quantity', None),
    } for n in EventInventoryNeed.query.all()]


def import_event_inventory_needs(data: List[Dict], event_id_map: Dict[int, int]):
    # appointments mapped only if we have appt map – skip soft if missing
    for row in data:
        try:
            appt_id = row.get('appointment_export_id')
            if not appt_id:
                continue
            # Without appointment map in caller, best-effort skip
        except Exception:
            pass


def export_event_contacts() -> List[Dict]:
    return [{
        'event_export_id': c.event_id,
        'contact_name': getattr(c, 'name', None) or getattr(c, 'contact_name', None),
        'email': getattr(c, 'email', None),
        'phone': getattr(c, 'phone', None),
        'role': getattr(c, 'role', None),
    } for c in EventContact.query.all()]


def import_event_contacts(data: List[Dict], event_id_map: Dict[int, int]):
    for row in data:
        eid = event_id_map.get(row.get('event_export_id'))
        if not eid:
            continue
        kwargs = {'event_id': eid}
        for field, key in [('name', 'contact_name'), ('contact_name', 'contact_name'), ('email', 'email'), ('phone', 'phone'), ('role', 'role')]:
            if hasattr(EventContact, field) and row.get(key) is not None:
                kwargs[field] = row.get(key)
        try:
            db.session.add(EventContact(**kwargs))
        except Exception as e:
            current_app.logger.warning(f'event_contact skip: {e}')


def export_event_timeline_items() -> List[Dict]:
    return [{
        'event_export_id': t.event_id,
        'title': getattr(t, 'title', None) or getattr(t, 'label', None),
        'position': getattr(t, 'position', 0),
        'description': getattr(t, 'description', None),
    } for t in EventTimelineItem.query.all()]


def import_event_timeline_items(data: List[Dict], event_id_map: Dict[int, int]):
    for row in data:
        eid = event_id_map.get(row.get('event_export_id'))
        if not eid:
            continue
        kwargs = {'event_id': eid}
        if hasattr(EventTimelineItem, 'title'):
            kwargs['title'] = row.get('title') or 'Item'
        if hasattr(EventTimelineItem, 'label'):
            kwargs['label'] = row.get('title') or 'Item'
        if hasattr(EventTimelineItem, 'position'):
            kwargs['position'] = row.get('position') or 0
        if hasattr(EventTimelineItem, 'description'):
            kwargs['description'] = row.get('description')
        try:
            db.session.add(EventTimelineItem(**kwargs))
        except Exception as e:
            current_app.logger.warning(f'event_timeline skip: {e}')


def export_booking_forms() -> List[Dict]:
    room_names = {r.id: r.name for r in BookingRoom.query.all()}
    out = []
    for f in BookingForm.query.order_by(BookingForm.id).all():
        allowed_room_names = []
        if f.allowed_room_ids:
            try:
                ids = json.loads(f.allowed_room_ids)
                if isinstance(ids, list):
                    allowed_room_names = [room_names[int(rid)] for rid in ids if int(rid) in room_names]
            except Exception:
                pass
        entry = {
            '_export_id': f.id,
            'title': f.title,
            'description': f.description,
            'is_active': f.is_active,
            'created_by_email': _user_email(f.created_by),
            'room_name': room_names.get(f.room_id) if f.room_id else None,
            'allow_room_selection': f.allow_room_selection,
            'allowed_room_names': allowed_room_names,
            'archive_days': f.archive_days,
            'enable_mailbox': f.enable_mailbox,
            'enable_shared_folder': f.enable_shared_folder,
            'secondary_logo_path': f.secondary_logo_path,
            'pdf_application_text': f.pdf_application_text,
            'pdf_footer_text': f.pdf_footer_text,
            'created_at': f.created_at.isoformat() if f.created_at else None,
            'updated_at': f.updated_at.isoformat() if f.updated_at else None,
        }
        if f.secondary_logo_path:
            b64 = read_file_base64([
                f.secondary_logo_path,
                os.path.join(upload_root(), 'booking_forms', str(f.id), os.path.basename(f.secondary_logo_path)),
                os.path.join(upload_root(), 'bookings', os.path.basename(f.secondary_logo_path)),
            ])
            if b64:
                entry['secondary_logo_base64'] = b64
                entry['secondary_logo_name'] = os.path.basename(f.secondary_logo_path)
        out.append(entry)
    return out


def export_booking_form_fields() -> List[Dict]:
    return [{
        '_export_id': f.id,
        'form_export_id': f.form_id,
        'field_type': f.field_type,
        'field_name': f.field_name,
        'field_label': f.field_label,
        'is_required': f.is_required,
        'field_order': f.field_order,
        'field_options': f.field_options,
        'placeholder': f.placeholder,
    } for f in BookingFormField.query.order_by(BookingFormField.id).all()]


def export_booking_form_images() -> List[Dict]:
    out = []
    for img in BookingFormImage.query.order_by(BookingFormImage.id).all():
        row = {
            'form_export_id': img.form_id,
            'display_order': img.display_order,
            'image_path': img.image_path,
            'created_at': img.created_at.isoformat() if img.created_at else None,
        }
        if img.image_path:
            b64 = read_file_base64([
                img.image_path,
                os.path.join(upload_root(), 'booking_forms', str(img.form_id), os.path.basename(img.image_path)),
                os.path.join(upload_root(), 'bookings', os.path.basename(img.image_path)),
            ])
            if b64:
                row['content_base64'] = b64
                row['original_name'] = os.path.basename(img.image_path)
        out.append(row)
    return out


def export_booking_form_roles() -> List[Dict]:
    return [{
        '_export_id': r.id,
        'form_export_id': r.form_id,
        'role_name': r.role_name,
        'name': r.role_name,
        'role_order': r.role_order,
        'is_required': r.is_required,
    } for r in BookingFormRole.query.order_by(BookingFormRole.id).all()]


def export_booking_form_role_users() -> List[Dict]:
    return [{
        'role_export_id': ru.role_id,
        'user_email': _user_email(ru.user_id),
    } for ru in BookingFormRoleUser.query.order_by(BookingFormRoleUser.id).all()]


def export_booking_requests() -> List[Dict]:
    room_names = {r.id: r.name for r in BookingRoom.query.all()}
    return [{
        '_export_id': r.id,
        'form_export_id': r.form_id,
        'room_name': room_names.get(r.room_id) if r.room_id else None,
        'booking_type': r.booking_type,
        'booked_by_user_email': _user_email(r.booked_by_user_id) if r.booked_by_user_id else None,
        'event_export_id': r.event_id,
        'event_name': r.event_name,
        'applicant_name': r.applicant_name,
        'email': r.email,
        'token': r.token,
        'status': r.status,
        'event_date': r.event_date.isoformat() if r.event_date else None,
        'event_start_time': r.event_start_time.isoformat() if r.event_start_time else None,
        'event_end_time': r.event_end_time.isoformat() if r.event_end_time else None,
        'calendar_event_title': r.calendar_event.title if r.calendar_event else None,
        'folder_name': r.folder.name if r.folder else None,
        'has_conflict': r.has_conflict,
        'conflict_notes': r.conflict_notes,
        'issue_reported': r.issue_reported,
        'issue_comment': r.issue_comment,
        'issue_reported_by_email': _user_email(r.issue_reported_by) if r.issue_reported_by else None,
        'issue_reported_at': r.issue_reported_at.isoformat() if r.issue_reported_at else None,
        'rejection_reason': r.rejection_reason,
        'rejected_by_email': _user_email(r.rejected_by) if r.rejected_by else None,
        'rejected_at': r.rejected_at.isoformat() if r.rejected_at else None,
        'accepted_by_email': _user_email(r.accepted_by) if r.accepted_by else None,
        'accepted_at': r.accepted_at.isoformat() if r.accepted_at else None,
        'created_at': r.created_at.isoformat() if r.created_at else None,
        'updated_at': r.updated_at.isoformat() if r.updated_at else None,
    } for r in BookingRequest.query.order_by(BookingRequest.id).all()]


def export_booking_request_fields() -> List[Dict]:
    out = []
    for f in BookingRequestField.query.order_by(BookingRequestField.id).all():
        item = {
            'request_export_id': f.request_id,
            'field_export_id': f.field_id,
            'field_value': f.field_value,
            'file_path': f.file_path,
        }
        if f.file_path:
            b64 = read_file_base64([
                f.file_path,
                os.path.join(upload_root(), 'bookings', str(f.request_id), os.path.basename(f.file_path)),
            ])
            if b64:
                item['file_content_base64'] = b64
                item['file_original_name'] = os.path.basename(f.file_path)
        out.append(item)
    return out


def export_booking_request_approvals() -> List[Dict]:
    return [{
        'request_export_id': a.request_id,
        'role_export_id': a.role_id,
        'user_email': _user_email(a.user_id) if a.user_id else None,
        'status': a.status,
        'comment': a.comment,
        'approved_at': a.approved_at.isoformat() if a.approved_at else None,
        'rejected_at': a.rejected_at.isoformat() if a.rejected_at else None,
        'acknowledged_at': a.acknowledged_at.isoformat() if a.acknowledged_at else None,
        'reported_at': a.reported_at.isoformat() if a.reported_at else None,
        'created_at': a.created_at.isoformat() if a.created_at else None,
    } for a in BookingRequestApproval.query.order_by(BookingRequestApproval.id).all()]


def import_booking_bundle(
    backup_data: Dict,
    user_map: Dict[str, int],
    current_user_id,
    results: Dict,
    event_id_map: Optional[Dict[int, int]] = None,
    calendar_event_map: Optional[Dict[str, int]] = None,
    folder_map: Optional[Dict[str, int]] = None,
) -> tuple[Dict[int, int], Dict[int, int]]:
    event_id_map = event_id_map or {}
    calendar_event_map = calendar_event_map or {}
    folder_map = folder_map or {}
    form_map: Dict[int, int] = {}
    if 'booking_forms' in backup_data:
        existing_forms = {(bf.title, bf.created_by): bf for bf in BookingForm.query.all()}
        for row in backup_data['booking_forms']:
            creator = _resolve_user(row.get('created_by_email'), user_map, current_user_id)
            if not creator:
                continue
            existing = existing_forms.get((row.get('title'), creator))
            if existing:
                form = existing
            else:
                form = BookingForm(
                    title=row.get('title') or 'Form',
                    description=row.get('description'),
                    is_active=bool(row.get('is_active', True)),
                    created_by=creator,
                    allow_room_selection=bool(row.get('allow_room_selection', False)),
                    archive_days=row.get('archive_days') if row.get('archive_days') is not None else 30,
                    enable_mailbox=bool(row.get('enable_mailbox')),
                    enable_shared_folder=bool(row.get('enable_shared_folder')),
                    secondary_logo_path=row.get('secondary_logo_path'),
                    pdf_application_text=row.get('pdf_application_text'),
                    pdf_footer_text=row.get('pdf_footer_text'),
                    created_at=parse_dt(row.get('created_at')) or datetime.utcnow(),
                )
                db.session.add(form)
                db.session.flush()
                if row.get('secondary_logo_base64'):
                    saved = write_base64_file(
                        row['secondary_logo_base64'],
                        os.path.join('booking_forms', str(form.id)),
                        row.get('secondary_logo_name') or 'logo.png',
                    )
                    if saved:
                        form.secondary_logo_path = saved
            if row.get('_export_id') is not None:
                form_map[int(row['_export_id'])] = form.id
        results['imported'].append('booking_forms')

    field_map: Dict[int, int] = {}
    if 'booking_form_fields' in backup_data:
        for row in backup_data['booking_form_fields']:
            fid = form_map.get(row.get('form_export_id'))
            if not fid:
                continue
            field_options = row.get('field_options') if 'field_options' in row else row.get('options')
            field = BookingFormField(
                form_id=fid,
                field_type=row.get('field_type') or 'text',
                field_name=row.get('field_name') or 'field',
                field_label=row.get('field_label') or 'Feld',
                is_required=bool(row.get('is_required')),
                field_order=row.get('field_order') or 0,
                field_options=field_options,
                placeholder=row.get('placeholder'),
            )
            db.session.add(field)
            db.session.flush()
            if row.get('_export_id') is not None:
                field_map[int(row['_export_id'])] = field.id
        results['imported'].append('booking_form_fields')

    if 'booking_form_images' in backup_data:
        for row in backup_data['booking_form_images']:
            fid = form_map.get(row.get('form_export_id'))
            if not fid:
                continue
            img_path = row.get('image_path') or row.get('file_path') or ''
            if row.get('content_base64'):
                saved = write_base64_file(
                    row['content_base64'],
                    os.path.join('booking_forms', str(fid)),
                    row.get('original_name') or os.path.basename(img_path) or 'image.png',
                )
                if saved:
                    img_path = saved
            if not img_path:
                continue
            db.session.add(BookingFormImage(
                form_id=fid,
                image_path=img_path,
                display_order=row.get('display_order') or 0,
                created_at=parse_dt(row.get('created_at')) or datetime.utcnow(),
            ))
        results['imported'].append('booking_form_images')

    role_map: Dict[int, int] = {}
    if 'booking_form_roles' in backup_data:
        for row in backup_data['booking_form_roles']:
            fid = form_map.get(row.get('form_export_id'))
            if not fid:
                continue
            role = BookingFormRole(
                form_id=fid,
                role_name=row.get('role_name') or row.get('name') or 'Role',
                role_order=row.get('role_order') or 0,
                is_required=bool(row.get('is_required', True)),
            )
            db.session.add(role)
            db.session.flush()
            if row.get('_export_id') is not None:
                role_map[int(row['_export_id'])] = role.id
        results['imported'].append('booking_form_roles')

    if 'booking_form_role_users' in backup_data:
        role_ids = list(set(role_map.values()))
        seen_role_users = (
            {(ru.role_id, ru.user_id) for ru in BookingFormRoleUser.query.filter(BookingFormRoleUser.role_id.in_(role_ids)).all()}
            if role_ids else set()
        )
        for row in backup_data['booking_form_role_users']:
            rid = role_map.get(row.get('role_export_id'))
            uid = _resolve_user(row.get('user_email'), user_map, current_user_id)
            if not rid or not uid or (rid, uid) in seen_role_users:
                continue
            seen_role_users.add((rid, uid))
            db.session.add(BookingFormRoleUser(role_id=rid, user_id=uid))
        results['imported'].append('booking_form_role_users')

    req_map: Dict[int, int] = {}
    if 'booking_requests' in backup_data:
        req_tokens = [r.get('token') for r in backup_data['booking_requests'] if r.get('token')]
        existing_reqs = (
            {br.token: br for br in BookingRequest.query.filter(BookingRequest.token.in_(req_tokens)).all()}
            if req_tokens else {}
        )
        for row in backup_data['booking_requests']:
            fid = form_map.get(row.get('form_export_id')) if row.get('form_export_id') is not None else None
            tok = row.get('token')
            existing = existing_reqs.get(tok) if tok else None
            if existing:
                req = existing
            else:
                booked_by_uid = (
                    _resolve_user(row.get('booked_by_user_email'), user_map, None)
                    if row.get('booked_by_user_email') else None
                )
                issue_by_uid = (
                    _resolve_user(row.get('issue_reported_by_email'), user_map, None)
                    if row.get('issue_reported_by_email') else None
                )
                rejected_by_uid = (
                    _resolve_user(row.get('rejected_by_email'), user_map, None)
                    if row.get('rejected_by_email') else None
                )
                accepted_by_uid = (
                    _resolve_user(row.get('accepted_by_email'), user_map, None)
                    if row.get('accepted_by_email') else None
                )
                ev_id = event_id_map.get(row.get('event_export_id')) if row.get('event_export_id') is not None else None
                cal_ev_id = calendar_event_map.get(row.get('calendar_event_title')) if row.get('calendar_event_title') else None
                fld_ref_id = folder_map.get(row.get('folder_name')) if row.get('folder_name') else None
                req = BookingRequest(
                    form_id=fid,
                    booking_type=row.get('booking_type') or 'external',
                    booked_by_user_id=booked_by_uid,
                    event_id=ev_id,
                    calendar_event_id=cal_ev_id,
                    folder_id=fld_ref_id,
                    event_name=row.get('event_name') or 'Buchung',
                    applicant_name=row.get('applicant_name'),
                    email=row.get('email') or 'unknown@example.invalid',
                    token=tok,
                    status=row.get('status') or 'pending',
                    event_date=parse_date(row.get('event_date')),
                    event_start_time=parse_time(row.get('event_start_time')),
                    event_end_time=parse_time(row.get('event_end_time')),
                    has_conflict=bool(row.get('has_conflict', False)),
                    conflict_notes=row.get('conflict_notes'),
                    issue_reported=bool(row.get('issue_reported', False)),
                    issue_comment=row.get('issue_comment'),
                    issue_reported_by=issue_by_uid,
                    issue_reported_at=parse_dt(row.get('issue_reported_at')),
                    rejection_reason=row.get('rejection_reason'),
                    rejected_by=rejected_by_uid,
                    rejected_at=parse_dt(row.get('rejected_at')),
                    accepted_by=accepted_by_uid,
                    accepted_at=parse_dt(row.get('accepted_at')),
                    created_at=parse_dt(row.get('created_at')) or datetime.utcnow(),
                )
                db.session.add(req)
                db.session.flush()
            if row.get('_export_id') is not None:
                req_map[int(row['_export_id'])] = req.id
        results['imported'].append('booking_requests')

    if 'booking_request_fields' in backup_data:
        for row in backup_data['booking_request_fields']:
            rid = req_map.get(row.get('request_export_id'))
            fld_id = field_map.get(row.get('field_export_id'))
            if not rid or not fld_id:
                continue
            fpath = row.get('file_path')
            if row.get('file_content_base64'):
                saved = write_base64_file(
                    row['file_content_base64'],
                    os.path.join('bookings', str(rid)),
                    row.get('file_original_name') or 'upload.bin',
                )
                if saved:
                    fpath = saved
            val = row.get('field_value') if 'field_value' in row else row.get('value')
            db.session.add(BookingRequestField(
                request_id=rid,
                field_id=fld_id,
                field_value=val,
                file_path=fpath,
            ))
        results['imported'].append('booking_request_fields')

    if 'booking_request_approvals' in backup_data:
        req_ids = list(set(req_map.values()))
        seen_approvals = (
            {(a.request_id, a.role_id) for a in BookingRequestApproval.query.filter(BookingRequestApproval.request_id.in_(req_ids)).all()}
            if req_ids else set()
        )
        for row in backup_data['booking_request_approvals']:
            rid = req_map.get(row.get('request_export_id'))
            role_id = role_map.get(row.get('role_export_id'))
            if not rid or not role_id or (rid, role_id) in seen_approvals:
                continue
            seen_approvals.add((rid, role_id))
            uid = _resolve_user(row.get('user_email'), user_map, None) if row.get('user_email') else None
            db.session.add(BookingRequestApproval(
                request_id=rid,
                role_id=role_id,
                user_id=uid,
                status=row.get('status') or 'pending',
                comment=row.get('comment'),
                approved_at=parse_dt(row.get('approved_at')),
                rejected_at=parse_dt(row.get('rejected_at')),
                acknowledged_at=parse_dt(row.get('acknowledged_at')),
                reported_at=parse_dt(row.get('reported_at')),
                created_at=parse_dt(row.get('created_at')) or datetime.utcnow(),
            ))
        results['imported'].append('booking_request_approvals')

    return form_map, req_map


def export_music_settings() -> List[Dict]:
    return [{
        'key': getattr(s, 'key', None) or getattr(s, 'setting_key', None),
        'value': getattr(s, 'value', None) or getattr(s, 'setting_value', None),
    } for s in MusicSettings.query.all()]


def import_music_settings(data: List[Dict]):
    existing_music = (
        {s.key: s for s in MusicSettings.query.all() if getattr(s, 'key', None)}
        if hasattr(MusicSettings, 'key') else {}
    )
    for row in data:
        key = row.get('key')
        if not key:
            continue
        try:
            if hasattr(MusicSettings, 'key'):
                existing = existing_music.get(key)
                if existing:
                    if hasattr(existing, 'value'):
                        existing.value = row.get('value')
                    continue
                kwargs = {'key': key}
                if hasattr(MusicSettings, 'value'):
                    kwargs['value'] = row.get('value')
                db.session.add(MusicSettings(**kwargs))
        except Exception as e:
            current_app.logger.warning(f'music_settings skip: {e}')


def export_music_wishes() -> List[Dict]:
    return [{
        '_export_id': w.id,
        'provider': w.provider,
        'track_id': w.track_id,
        'title': w.title,
        'artist': w.artist,
        'album': w.album,
        'image_url': w.image_url,
        'track_url': w.track_url,
        'duration_ms': w.duration_ms,
        'added_by_name': w.added_by_name,
        'status': w.status,
        'wish_count': w.wish_count,
        'created_at': w.created_at.isoformat() if w.created_at else None,
        'updated_at': w.updated_at.isoformat() if w.updated_at else None,
    } for w in MusicWish.query.order_by(MusicWish.id).all()]


def import_music_wishes(data: List[Dict], user_map: Dict[str, int], current_user_id=None) -> Dict[int, int]:
    wish_map: Dict[int, int] = {}
    for row in data:
        provider = row.get('provider') or 'spotify'
        track_id = row.get('track_id') or row.get('title') or 'unknown'
        title = row.get('title') or 'Wish'
        wish = MusicWish(
            provider=provider,
            track_id=track_id,
            title=title,
            artist=row.get('artist'),
            album=row.get('album'),
            image_url=row.get('image_url'),
            track_url=row.get('track_url'),
            duration_ms=row.get('duration_ms'),
            added_by_name=row.get('added_by_name'),
            status=row.get('status') or 'pending',
            wish_count=row.get('wish_count') if row.get('wish_count') is not None else 1,
            created_at=parse_dt(row.get('created_at')) or datetime.utcnow(),
        )
        try:
            db.session.add(wish)
            db.session.flush()
            if row.get('_export_id') is not None:
                wish_map[int(row['_export_id'])] = wish.id
        except Exception as e:
            current_app.logger.warning(f'music_wish skip: {e}')
    return wish_map


def export_music_queue() -> List[Dict]:
    return [{
        'wish_export_id': q.wish_id,
        'position': q.position,
        'status': q.status,
        'added_by_email': _user_email(q.added_by) if q.added_by else None,
        'added_at': q.added_at.isoformat() if q.added_at else None,
        'played_at': q.played_at.isoformat() if q.played_at else None,
    } for q in MusicQueue.query.order_by(MusicQueue.position, MusicQueue.id).all()]


def import_music_queue(
    data: List[Dict],
    user_map: Dict[str, int],
    current_user_id=None,
    wish_map: Optional[Dict[int, int]] = None,
):
    wish_map = wish_map or {}
    for idx, row in enumerate(data):
        wid = wish_map.get(row.get('wish_export_id'))
        if not wid:
            continue
        uid = _resolve_user(row.get('added_by_email') or row.get('user_email'), user_map, None)
        try:
            db.session.add(MusicQueue(
                wish_id=wid,
                position=row.get('position') if row.get('position') is not None else idx,
                status=row.get('status') or 'queued',
                added_by=uid,
                added_at=parse_dt(row.get('added_at')) or datetime.utcnow(),
                played_at=parse_dt(row.get('played_at')),
            ))
        except Exception as e:
            current_app.logger.warning(f'music_queue skip: {e}')


def export_media_download_jobs() -> List[Dict]:
    return [{
        'source_url': j.source_url,
        'url': j.source_url,
        'format': j.format,
        'start_time': j.start_time,
        'end_time': j.end_time,
        'title': j.title,
        'filename': j.filename,
        'file_size': j.file_size,
        'status': j.status,
        'error_message': j.error_message,
        'user_email': _user_email(j.user_id),
        'created_at': j.created_at.isoformat() if j.created_at else None,
        'completed_at': j.completed_at.isoformat() if j.completed_at else None,
        'expires_at': j.expires_at.isoformat() if j.expires_at else None,
    } for j in MediaDownloadJob.query.order_by(MediaDownloadJob.id).all()]


def import_media_download_jobs(data: List[Dict], user_map: Dict[str, int], current_user_id=None):
    for row in data:
        uid = _resolve_user(row.get('user_email'), user_map, current_user_id)
        source_url = row.get('source_url') or row.get('url')
        if not source_url or not uid:
            continue
        try:
            db.session.add(MediaDownloadJob(
                user_id=uid,
                source_url=source_url,
                format=row.get('format') or 'mp4',
                start_time=row.get('start_time'),
                end_time=row.get('end_time'),
                title=row.get('title'),
                filename=row.get('filename'),
                file_size=row.get('file_size'),
                status=row.get('status') or 'completed',
                error_message=row.get('error_message'),
                created_at=parse_dt(row.get('created_at')) or datetime.utcnow(),
                completed_at=parse_dt(row.get('completed_at')),
                expires_at=parse_dt(row.get('expires_at')),
            ))
        except Exception as e:
            current_app.logger.warning(f'media_download_job skip: {e}')


def export_assessment_bundle() -> Dict[str, List]:
    """Pragmatischer Assessment-Export (Kern-Entities)."""
    stand_types_by_id = id_name_map(AssessmentStandType)
    rooms_by_id = id_name_map(AssessmentRoom)
    data = {
        'assessment_roles': [{'name': r.name} for r in AssessmentRole.query.order_by(AssessmentRole.id).all()],
        'assessment_stand_types': [{
            'name': t.name,
            'sort_order': t.sort_order,
            'color': t.color,
        } for t in AssessmentStandType.query.order_by(AssessmentStandType.id).all()],
        'assessment_app_settings': [{
            'setting_key': s.setting_key,
            'setting_value': s.setting_value,
            'key': s.setting_key,
            'value': s.setting_value,
        } for s in AssessmentAppSetting.query.order_by(AssessmentAppSetting.id).all()],
        'assessment_lists': [{
            '_export_id': lst.id,
            'name': lst.name,
            'slug': lst.slug,
            'description': lst.description,
            'subject_mode': lst.subject_mode,
            'stand_type_ids': lst.stand_type_ids,
            'is_active': lst.is_active,
            'sort_order': lst.sort_order,
            'enable_visitor_rating': lst.enable_visitor_rating,
            'ranking_mode': lst.ranking_mode,
            'ranking_sort': lst.ranking_sort,
            'welcome_label': lst.welcome_label,
        } for lst in AssessmentList.query.order_by(AssessmentList.id).all()],
        'assessment_rooms': [{
            'name': r.name,
        } for r in AssessmentRoom.query.order_by(AssessmentRoom.id).all()],
        'assessment_criteria': [{
            'name': c.name,
            'list_export_id': c.list_id,
            'max_score': c.max_score,
            'description': c.description,
        } for c in AssessmentCriterion.query.order_by(AssessmentCriterion.id).all()],
        'assessment_stands': [{
            'name': s.name,
            'description': s.description,
            'room_name': rooms_by_id.get(s.room_id) if s.room_id else None,
            'stand_type_name': stand_types_by_id.get(s.stand_type_id) if s.stand_type_id else None,
        } for s in AssessmentStand.query.order_by(AssessmentStand.id).all()],
        'assessment_users': [{
            'username': u.username,
            'display_name': u.display_name,
            'is_admin': u.is_admin,
            'role_names': u.role_names,
            'list_names': [lst.name for lst in (u.evaluation_lists or [])],
        } for u in AssessmentUser.query.order_by(AssessmentUser.id).all()],
    }
    return data


def import_assessment_bundle(backup_data: Dict, results: Dict):
    import re as _re

    list_map: Dict[int, int] = {}
    if 'assessment_roles' in backup_data:
        roles_by_name = objects_by_name(AssessmentRole)
        for row in backup_data['assessment_roles']:
            name = row.get('name')
            if name and name not in roles_by_name:
                role = AssessmentRole(name=name)
                db.session.add(role)
                roles_by_name[name] = role
        results['imported'].append('assessment_roles')

    types_by_name = objects_by_name(AssessmentStandType)
    if 'assessment_stand_types' in backup_data:
        for row in backup_data['assessment_stand_types']:
            name = row.get('name')
            if name and name not in types_by_name:
                st = AssessmentStandType(
                    name=name,
                    sort_order=row.get('sort_order') if row.get('sort_order') is not None else 0,
                    color=row.get('color') or '#0d6efd',
                )
                db.session.add(st)
                db.session.flush()
                types_by_name[name] = st
        results['imported'].append('assessment_stand_types')

    if 'assessment_app_settings' in backup_data:
        existing_app_settings = {s.setting_key: s for s in AssessmentAppSetting.query.all()}
        for row in backup_data['assessment_app_settings']:
            key = row.get('setting_key') or row.get('key')
            if not key:
                continue
            val = row.get('setting_value') if 'setting_value' in row else row.get('value')
            existing = existing_app_settings.get(key)
            if existing:
                existing.setting_value = val
            else:
                obj = AssessmentAppSetting(setting_key=key, setting_value=val)
                db.session.add(obj)
                existing_app_settings[key] = obj
        results['imported'].append('assessment_app_settings')

    if 'assessment_lists' in backup_data:
        all_lists = AssessmentList.query.all()
        lists_by_name = {l.name: l for l in all_lists if l.name}
        lists_by_slug = {l.slug: l for l in all_lists if l.slug}
        for row in backup_data['assessment_lists']:
            name = row.get('name')
            if not name:
                continue
            slug = row.get('slug') or _re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'list'
            existing = lists_by_name.get(name) or lists_by_slug.get(slug)
            if existing:
                lst = existing
            else:
                lst = AssessmentList(
                    name=name,
                    slug=slug,
                    description=row.get('description'),
                    subject_mode=row.get('subject_mode') or 'stands',
                    stand_type_ids=row.get('stand_type_ids'),
                    is_active=bool(row.get('is_active', True)),
                    sort_order=row.get('sort_order') if row.get('sort_order') is not None else 0,
                    enable_visitor_rating=bool(row.get('enable_visitor_rating', False)),
                    ranking_mode=row.get('ranking_mode') or 'sum',
                    ranking_sort=row.get('ranking_sort') or 'desc',
                    welcome_label=row.get('welcome_label'),
                )
                db.session.add(lst)
                db.session.flush()
                lists_by_name[name] = lst
            if row.get('_export_id') is not None:
                list_map[int(row['_export_id'])] = lst.id
        results['imported'].append('assessment_lists')

    room_map = {r.name: r.id for r in AssessmentRoom.query.all()}
    if 'assessment_rooms' in backup_data:
        for row in backup_data['assessment_rooms']:
            name = row.get('name')
            if not name or name in room_map:
                continue
            room = AssessmentRoom(name=name)
            db.session.add(room)
            db.session.flush()
            room_map[name] = room.id
        results['imported'].append('assessment_rooms')

    if 'assessment_criteria' in backup_data:
        existing_criteria = {(c.list_id, c.name) for c in AssessmentCriterion.query.all()}
        for row in backup_data['assessment_criteria']:
            lid = list_map.get(row.get('list_export_id'))
            name = row.get('name')
            if not name or not lid:
                continue
            if (lid, name) in existing_criteria:
                continue
            existing_criteria.add((lid, name))
            db.session.add(AssessmentCriterion(
                list_id=lid,
                name=name,
                max_score=row.get('max_score') if row.get('max_score') is not None else 10,
                description=row.get('description'),
            ))
        results['imported'].append('assessment_criteria')

    if 'assessment_stands' in backup_data:
        existing_stands = {s.name for s in AssessmentStand.query.all()}
        for row in backup_data['assessment_stands']:
            name = row.get('name')
            if not name:
                continue
            if name in existing_stands:
                continue
            existing_stands.add(name)
            room_id = room_map.get(row.get('room_name'))
            st_obj = types_by_name.get(row.get('stand_type_name')) if row.get('stand_type_name') else None
            db.session.add(AssessmentStand(
                name=name,
                description=row.get('description'),
                room_id=room_id,
                stand_type_id=st_obj.id if st_obj else None,
            ))
        results['imported'].append('assessment_stands')


def export_short_links() -> List[Dict]:
    return [{
        'slug': s.slug,
        'target_url': s.target_url,
        'is_active': s.is_active,
        'password_hash': s.password_hash,
        'expires_at': s.expires_at.isoformat() if s.expires_at else None,
        'max_clicks': s.max_clicks,
        'click_count': s.click_count,
        'created_by_email': _user_email(s.created_by),
        'visibility': getattr(s, 'visibility', 'private'),
        'team_id': getattr(s, 'team_id', None),
        'created_at': s.created_at.isoformat() if s.created_at else None,
    } for s in ShortLink.query.all()]


def import_short_links(data: List[Dict], user_map: Dict[str, int], current_user_id=None):
    existing_links = {s.slug: s for s in ShortLink.query.all()}
    for row in data:
        slug = row.get('slug')
        if not slug:
            continue
        creator = _resolve_user(row.get('created_by_email'), user_map, current_user_id)
        if not creator:
            continue
        existing = existing_links.get(slug)
        if existing:
            existing.target_url = row.get('target_url') or existing.target_url
            existing.is_active = bool(row.get('is_active', True))
            existing.password_hash = row.get('password_hash')
            existing.max_clicks = row.get('max_clicks')
            if row.get('expires_at'):
                existing.expires_at = datetime.fromisoformat(row['expires_at'])
            if row.get('visibility'):
                existing.visibility = row['visibility']
            if 'team_id' in row:
                existing.team_id = row.get('team_id')
        else:
            link = ShortLink(
                slug=slug,
                target_url=row.get('target_url') or '',
                is_active=bool(row.get('is_active', True)),
                password_hash=row.get('password_hash'),
                max_clicks=row.get('max_clicks'),
                click_count=row.get('click_count') or 0,
                created_by=creator,
                visibility=row.get('visibility') or 'private',
                team_id=row.get('team_id'),
            )
            if row.get('expires_at'):
                link.expires_at = datetime.fromisoformat(row['expires_at'])
            db.session.add(link)


def export_excalidraw_drawings() -> List[Dict]:
    rows = []
    for drawing in ExcalidrawDrawing.query.order_by(ExcalidrawDrawing.id).all():
        item = {
            'name': drawing.name,
            'created_by_email': _user_email(drawing.created_by),
            'visibility': drawing.visibility,
            'team_id': drawing.team_id,
            'room_id': drawing.room_id,
            'room_key': drawing.room_key,
            'version_number': drawing.version_number,
            'created_at': drawing.created_at.isoformat() if drawing.created_at else None,
            'updated_at': drawing.updated_at.isoformat() if drawing.updated_at else None,
            'file_content': None,
            'thumbnail_b64': None,
        }
        if drawing.file_path and os.path.exists(drawing.file_path):
            try:
                with open(drawing.file_path, 'r', encoding='utf-8') as handle:
                    item['file_content'] = handle.read()
            except OSError as exc:
                current_app.logger.error('Excalidraw backup read failed for %s: %s', drawing.file_path, exc)
        if drawing.thumbnail_path and os.path.exists(drawing.thumbnail_path):
            try:
                with open(drawing.thumbnail_path, 'rb') as handle:
                    item['thumbnail_b64'] = base64.b64encode(handle.read()).decode('ascii')
            except OSError:
                pass
        rows.append(item)
    return rows


def export_excalidraw_drawing_versions() -> List[Dict]:
    rows = []
    for version in ExcalidrawDrawingVersion.query.order_by(ExcalidrawDrawingVersion.id).all():
        drawing = lookup_entity('excalidraw', version.drawing_id)
        item = {
            'drawing_name': drawing.name if drawing else lookup_entity_name('excalidraw', version.drawing_id),
            'drawing_room_id': drawing.room_id if drawing else None,
            'version_number': version.version_number,
            'created_by_email': _user_email(version.created_by),
            'created_at': version.created_at.isoformat() if version.created_at else None,
            'file_content': None,
        }
        if version.file_path and os.path.exists(version.file_path):
            try:
                with open(version.file_path, 'r', encoding='utf-8') as handle:
                    item['file_content'] = handle.read()
            except OSError:
                pass
        rows.append(item)
    return rows


def import_excalidraw_drawings(data: List[Dict], user_map: Dict[str, int], current_user_id=None) -> Dict[str, int]:
    from app.utils.excalidraw import ensure_upload_dirs, new_scene_path, thumbnail_path_for, write_scene_file, EMPTY_SCENE
    ensure_upload_dirs()
    room_map = {}
    existing_drawings = {d.room_id: d for d in ExcalidrawDrawing.query.all() if d.room_id}
    for row in data or []:
        creator = _resolve_user(row.get('created_by_email'), user_map, current_user_id)
        if not creator:
            continue
        room_id = row.get('room_id') or ExcalidrawDrawing.generate_room_id()
        existing = existing_drawings.get(room_id)
        drawing = existing or ExcalidrawDrawing(
            name=row.get('name') or 'Drawing',
            file_path='',
            created_by=creator,
            room_id=room_id,
            room_key=row.get('room_key') or ExcalidrawDrawing.generate_room_key(),
            visibility=row.get('visibility') or 'public',
            team_id=row.get('team_id'),
            version_number=row.get('version_number') or 1,
        )
        if existing:
            drawing.name = row.get('name') or drawing.name
            drawing.visibility = row.get('visibility') or drawing.visibility
            drawing.team_id = row.get('team_id')
            if row.get('room_key'):
                drawing.room_key = row['room_key']
        else:
            db.session.add(drawing)
            db.session.flush()
        content = row.get('file_content')
        try:
            scene = json.loads(content) if content else dict(EMPTY_SCENE)
        except Exception:
            scene = dict(EMPTY_SCENE)
        path = new_scene_path(drawing.id, drawing.name)
        try:
            write_scene_file(path, scene if isinstance(scene, dict) else dict(EMPTY_SCENE))
            drawing.file_path = path
        except ValueError:
            pass
        thumb_b64 = row.get('thumbnail_b64')
        if thumb_b64:
            try:
                thumb_path = thumbnail_path_for(drawing.id)
                with open(thumb_path, 'wb') as handle:
                    handle.write(base64.b64decode(thumb_b64))
                drawing.thumbnail_path = thumb_path
            except Exception:
                pass
        room_map[room_id] = drawing.id
    return room_map


def import_excalidraw_drawing_versions(data: List[Dict], room_map: Dict[str, int], user_map: Dict[str, int], current_user_id=None):
    from app.utils.excalidraw import new_scene_path, write_scene_file, EMPTY_SCENE
    for row in data or []:
        drawing_id = room_map.get(row.get('drawing_room_id'))
        if not drawing_id:
            continue
        creator = _resolve_user(row.get('created_by_email'), user_map, current_user_id) or current_user_id
        if not creator:
            continue
        content = row.get('file_content')
        try:
            scene = json.loads(content) if content else dict(EMPTY_SCENE)
        except Exception:
            scene = dict(EMPTY_SCENE)
        path = new_scene_path(drawing_id, row.get('drawing_name') or 'drawing')
        try:
            write_scene_file(path, scene if isinstance(scene, dict) else dict(EMPTY_SCENE))
        except ValueError:
            continue
        db.session.add(ExcalidrawDrawingVersion(
            drawing_id=drawing_id,
            version_number=row.get('version_number') or 1,
            file_path=path,
            created_by=creator,
        ))

