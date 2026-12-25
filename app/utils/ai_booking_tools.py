"""AI assistant read and write tools for the Booking (booking_personal) module."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

from flask import url_for

from app import db
from app.utils.i18n import translate


BOOKING_TOOL_META: dict[str, tuple[str, Optional[str], bool]] = {
    'booking_list_events': ('booking_personal', 'module_booking_personal', False),
    'booking_get_event_details': ('booking_personal', 'module_booking_personal', False),
    'booking_get_entry': ('booking_personal', 'module_booking_personal', False),
    'booking_get_timetable': ('booking_personal', 'module_booking_personal', False),
    'booking_list_templates': ('booking_personal', 'module_booking_personal', False),
    'booking_create_event': ('booking_personal', 'module_booking_personal', True),
    'booking_update_event': ('booking_personal', 'module_booking_personal', True),
    'booking_delete_event': ('booking_personal', 'module_booking_personal', True),
    'booking_create_entry': ('booking_personal', 'module_booking_personal', True),
    'booking_update_entry': ('booking_personal', 'module_booking_personal', True),
    'booking_delete_entry': ('booking_personal', 'module_booking_personal', True),
    'booking_create_stage': ('booking_personal', 'module_booking_personal', True),
    'booking_update_stage': ('booking_personal', 'module_booking_personal', True),
    'booking_delete_stage': ('booking_personal', 'module_booking_personal', True),
    'booking_add_field': ('booking_personal', 'module_booking_personal', True),
    'booking_update_field': ('booking_personal', 'module_booking_personal', True),
    'booking_delete_field': ('booking_personal', 'module_booking_personal', True),
    'booking_create_timetable_day': ('booking_personal', 'module_booking_personal', True),
    'booking_update_timetable_day': ('booking_personal', 'module_booking_personal', True),
    'booking_delete_timetable_day': ('booking_personal', 'module_booking_personal', True),
    'booking_create_timetable_slot': ('booking_personal', 'module_booking_personal', True),
    'booking_update_timetable_slot': ('booking_personal', 'module_booking_personal', True),
    'booking_delete_timetable_slot': ('booking_personal', 'module_booking_personal', True),
    'booking_manage_timetable_custom_field': ('booking_personal', 'module_booking_personal', True),
    'booking_apply_template': ('booking_personal', 'module_booking_personal', True),
    'booking_send_entry_mail': ('booking_personal', 'module_booking_personal', True),
}


def get_booking_tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            'name': 'booking_list_events',
            'description': 'List Booking events (Veranstaltungen), optionally including archived ones or filtering by name.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'include_archived': {'type': 'boolean'},
                    'query': {'type': 'string'},
                },
                'required': [],
            },
        },
        {
            'name': 'booking_get_event_details',
            'description': 'Get details for a Booking event: budget, stages, columns/fields, timetable days, and acts/entries.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'query': {'type': 'string', 'description': 'Optional act name/email filter'},
                    'stage': {'type': 'string', 'description': 'Optional stage name filter'},
                    'status': {'type': 'string', 'description': 'Optional booking status filter'},
                },
                'required': ['event_id'],
            },
        },
        {
            'name': 'booking_get_entry',
            'description': 'Get full details and all custom field values of a Booking act/entry.',
            'parameters': {
                'type': 'object',
                'properties': {'entry_id': {'type': 'integer'}},
                'required': ['entry_id'],
            },
        },
        {
            'name': 'booking_get_timetable',
            'description': 'Get the timetable (days, stages, custom fields, and scheduled slots) for a Booking event.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'day_id': {'type': 'integer'},
                    'stage_id': {'type': 'integer'},
                },
                'required': ['event_id'],
            },
        },
        {
            'name': 'booking_list_templates',
            'description': 'List available Booking field templates.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        },
        {
            'name': 'booking_create_event',
            'description': 'Stage creating a new Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'name': {'type': 'string'},
                    'template_id': {'type': 'integer'},
                    'total_budget': {'type': 'number'},
                    'start_date': {'type': 'string', 'description': 'Optional YYYY-MM-DD'},
                    'end_date': {'type': 'string', 'description': 'Optional YYYY-MM-DD'},
                    'description': {'type': 'string'},
                },
                'required': ['name'],
            },
        },
        {
            'name': 'booking_update_event',
            'description': 'Stage updating a Booking event (name, dates, budget, description, archive state, apply_enabled) (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'name': {'type': 'string'},
                    'description': {'type': 'string'},
                    'start_date': {'type': 'string', 'description': 'YYYY-MM-DD or empty to clear'},
                    'end_date': {'type': 'string', 'description': 'YYYY-MM-DD or empty to clear'},
                    'total_budget': {'type': 'number', 'description': 'Set null to clear'},
                    'is_active': {'type': 'boolean', 'description': 'False to archive, True to restore'},
                    'apply_enabled': {'type': 'boolean'},
                },
                'required': ['event_id'],
            },
        },
        {
            'name': 'booking_delete_event',
            'description': 'Stage permanently deleting a Booking event and all its data (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {'event_id': {'type': 'integer'}},
                'required': ['event_id'],
            },
        },
        {
            'name': 'booking_create_entry',
            'description': 'Stage creating a new Act/Entry in a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'name': {'type': 'string'},
                    'status': {'type': 'string'},
                    'email': {'type': 'string'},
                    'gage': {'type': 'string'},
                    'steuersatz': {'type': 'string'},
                    'stage_id': {'type': 'integer'},
                    'stage_name': {'type': 'string'},
                    'custom_data': {'type': 'object', 'description': 'Optional map of field_key -> value'},
                },
                'required': ['event_id', 'name'],
            },
        },
        {
            'name': 'booking_update_entry',
            'description': 'Stage updating an existing Act/Entry (name, status, or any custom_data fields) (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'entry_id': {'type': 'integer'},
                    'name': {'type': 'string'},
                    'status': {'type': 'string'},
                    'custom_data': {'type': 'object', 'description': 'Map of field_key -> new value'},
                },
                'required': ['entry_id'],
            },
        },
        {
            'name': 'booking_delete_entry',
            'description': 'Stage deleting an Act/Entry from a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {'entry_id': {'type': 'integer'}},
                'required': ['entry_id'],
            },
        },
        {
            'name': 'booking_create_stage',
            'description': 'Stage creating a new Stage/Bühne in a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'name': {'type': 'string'},
                    'color': {'type': 'string'},
                    'budget': {'type': 'number'},
                    'notes': {'type': 'string'},
                },
                'required': ['event_id', 'name'],
            },
        },
        {
            'name': 'booking_update_stage',
            'description': 'Stage updating a Stage/Bühne (name, color, budget, notes) (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'stage_id': {'type': 'integer'},
                    'name': {'type': 'string'},
                    'color': {'type': 'string'},
                    'budget': {'type': 'number'},
                    'notes': {'type': 'string'},
                },
                'required': ['event_id', 'stage_id'],
            },
        },
        {
            'name': 'booking_delete_stage',
            'description': 'Stage deleting a Stage/Bühne from a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'stage_id': {'type': 'integer'},
                },
                'required': ['event_id', 'stage_id'],
            },
        },
        {
            'name': 'booking_add_field',
            'description': 'Stage adding a custom column/field to a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'label': {'type': 'string'},
                    'field_type': {'type': 'string', 'description': 'text, textarea, number, currency, select, multi_select, badge_select, email, phone, date, checkbox, url'},
                    'options': {'type': 'array', 'items': {'type': 'object'}},
                    'is_required': {'type': 'boolean'},
                    'is_external': {'type': 'boolean'},
                    'is_internal': {'type': 'boolean'},
                    'visible_in_overview': {'type': 'boolean'},
                    'help_text': {'type': 'string'},
                },
                'required': ['event_id', 'label'],
            },
        },
        {
            'name': 'booking_update_field',
            'description': 'Stage updating a custom column/field in a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'field_id': {'type': 'integer'},
                    'label': {'type': 'string'},
                    'field_type': {'type': 'string'},
                    'options': {'type': 'array', 'items': {'type': 'object'}},
                    'is_required': {'type': 'boolean'},
                    'is_external': {'type': 'boolean'},
                    'is_internal': {'type': 'boolean'},
                    'visible_in_overview': {'type': 'boolean'},
                    'help_text': {'type': 'string'},
                },
                'required': ['field_id'],
            },
        },
        {
            'name': 'booking_delete_field',
            'description': 'Stage deleting a custom column/field from a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {'field_id': {'type': 'integer'}},
                'required': ['field_id'],
            },
        },
        {
            'name': 'booking_create_timetable_day',
            'description': 'Stage creating a new timetable day for a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'label': {'type': 'string'},
                    'day_date': {'type': 'string', 'description': 'Optional YYYY-MM-DD'},
                    'start_hour': {'type': 'integer'},
                    'end_hour': {'type': 'integer'},
                },
                'required': ['event_id', 'label'],
            },
        },
        {
            'name': 'booking_update_timetable_day',
            'description': 'Stage updating a timetable day (label, day_date, start_hour, end_hour) (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'day_id': {'type': 'integer'},
                    'label': {'type': 'string'},
                    'day_date': {'type': 'string', 'description': 'YYYY-MM-DD or empty string to clear'},
                    'start_hour': {'type': 'integer'},
                    'end_hour': {'type': 'integer'},
                },
                'required': ['event_id', 'day_id'],
            },
        },
        {
            'name': 'booking_delete_timetable_day',
            'description': 'Stage deleting a timetable day from a Booking event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'day_id': {'type': 'integer'},
                },
                'required': ['event_id', 'day_id'],
            },
        },
        {
            'name': 'booking_create_timetable_slot',
            'description': 'Stage creating a timetable slot (artist, changeover, soundcheck, break, or custom) (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'day_id': {'type': 'integer'},
                    'stage_id': {'type': 'integer'},
                    'start_time': {'type': 'string', 'description': 'HH:MM'},
                    'end_time': {'type': 'string', 'description': 'HH:MM'},
                    'slot_type': {'type': 'string', 'enum': ['artist', 'changeover', 'soundcheck', 'break', 'custom']},
                    'entry_id': {'type': 'integer'},
                    'title': {'type': 'string'},
                    'is_public': {'type': 'boolean'},
                    'public_notes': {'type': 'string'},
                    'internal_notes': {'type': 'string'},
                    'color': {'type': 'string'},
                    'custom_values': {'type': 'object'},
                },
                'required': ['event_id', 'day_id', 'stage_id', 'start_time', 'end_time'],
            },
        },
        {
            'name': 'booking_update_timetable_slot',
            'description': 'Stage updating an existing timetable slot (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'slot_id': {'type': 'integer'},
                    'day_id': {'type': 'integer'},
                    'stage_id': {'type': 'integer'},
                    'entry_id': {'type': 'integer'},
                    'slot_type': {'type': 'string', 'enum': ['artist', 'changeover', 'soundcheck', 'break', 'custom']},
                    'title': {'type': 'string'},
                    'start_time': {'type': 'string', 'description': 'HH:MM'},
                    'end_time': {'type': 'string', 'description': 'HH:MM'},
                    'is_public': {'type': 'boolean'},
                    'public_notes': {'type': 'string'},
                    'internal_notes': {'type': 'string'},
                    'color': {'type': 'string'},
                    'custom_values': {'type': 'object'},
                },
                'required': ['event_id', 'slot_id'],
            },
        },
        {
            'name': 'booking_delete_timetable_slot',
            'description': 'Stage deleting a timetable slot (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'slot_id': {'type': 'integer'},
                },
                'required': ['event_id', 'slot_id'],
            },
        },
        {
            'name': 'booking_manage_timetable_custom_field',
            'description': 'Stage creating or deleting a timetable custom field (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'action': {'type': 'string', 'enum': ['create', 'delete']},
                    'label': {'type': 'string'},
                    'field_type': {'type': 'string'},
                    'is_internal': {'type': 'boolean'},
                    'cf_id': {'type': 'integer'},
                },
                'required': ['event_id', 'action'],
            },
        },
        {
            'name': 'booking_apply_template',
            'description': 'Stage applying a Booking field template to an event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'event_id': {'type': 'integer'},
                    'template_id': {'type': 'integer'},
                },
                'required': ['event_id', 'template_id'],
            },
        },
        {
            'name': 'booking_send_entry_mail',
            'description': 'Stage sending an acceptance, rejection, or questionnaire invite email to a Booking act/entry (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'entry_id': {'type': 'integer'},
                    'mail_type': {'type': 'string', 'enum': ['accept', 'reject', 'invite']},
                    'recipient': {'type': 'string'},
                    'subject': {'type': 'string'},
                    'body': {'type': 'string'},
                    'lang': {'type': 'string', 'enum': ['de', 'en']},
                },
                'required': ['entry_id', 'mail_type'],
            },
        },
    ]


def _parse_date_opt(raw: Any):
    s = str(raw or '').strip()
    if not s:
        return None
    return datetime.strptime(s[:10], '%Y-%m-%d').date()


def _parse_budget_opt(raw: Any) -> Optional[float]:
    if raw is None or raw == '':
        return None
    cleaned = str(raw).replace('€', '').replace(' ', '').replace(',', '.').strip()
    if not cleaned:
        return None
    val = float(cleaned)
    if val < 0:
        raise ValueError('Budget must not be negative')
    return round(val, 2)


def _entry_summary(entry, area_field) -> dict[str, Any]:
    from app.blueprints.booking_personal.views import _normalize_area_values

    custom = entry.get_custom_data()
    name = str(
        custom.get('project_name')
        or custom.get('auftrittsname_projektname')
        or custom.get('artist_name')
        or entry.name
        or ''
    ).strip()
    status = str(custom.get('status_booking') or entry.status or 'Angefragt').strip()
    areas = _normalize_area_values(custom.get(area_field.field_key), area_field) if area_field else []
    return {
        'id': entry.id,
        'name': name,
        'status': status,
        'email': entry.email or custom.get('mail') or custom.get('email') or '',
        'gage': custom.get('gage') or '',
        'stages': areas,
        'url': url_for('booking_personal.act_detail', event_id=entry.event_id, entry_id=entry.id),
    }


def exec_booking_read_tool(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    from app.models.booking_personal import (
        BookingPersonalEntry,
        BookingPersonalEvent,
        BookingPersonalTemplate,
    )
    from app.blueprints.booking_personal.views import (
        _compute_budget_summary,
        _ensure_stages_for_event,
        _ensure_timetable_days_for_event,
        _find_area_field,
    )

    if tool_name == 'booking_list_events':
        include_archived = bool(args.get('include_archived', False))
        q = (args.get('query') or '').strip().lower()
        query_obj = BookingPersonalEvent.query
        if not include_archived:
            query_obj = query_obj.filter_by(is_active=True)
        events = query_obj.order_by(BookingPersonalEvent.created_at.desc()).limit(25).all()
        if q:
            events = [e for e in events if q in (e.name or '').lower() or q in (e.description or '').lower()]
        return {
            'events': [
                {
                    'id': ev.id,
                    'name': ev.name,
                    'is_active': bool(ev.is_active),
                    'start_date': ev.start_date.isoformat() if ev.start_date else None,
                    'end_date': ev.end_date.isoformat() if ev.end_date else None,
                    'total_budget': ev.total_budget,
                    'entry_count': len(ev.entries),
                    'stage_count': len(ev.stages),
                    'url': url_for('booking_personal.index', event_id=ev.id),
                }
                for ev in events[:20]
            ]
        }

    if tool_name == 'booking_get_event_details':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}
        stages = _ensure_stages_for_event(event)
        days = _ensure_timetable_days_for_event(event)
        area_field = _find_area_field(event.fields)
        q = (args.get('query') or '').strip().lower()
        stage_filter = (args.get('stage') or '').strip().lower()
        status_filter = (args.get('status') or '').strip().lower()

        entries_out = []
        for entry in event.entries:
            summary = _entry_summary(entry, area_field)
            if q and q not in summary['name'].lower() and q not in summary['email'].lower():
                continue
            if stage_filter and not any(stage_filter == s.lower() for s in summary['stages']):
                continue
            if status_filter and status_filter != summary['status'].lower():
                continue
            entries_out.append(summary)

        return {
            'event': {
                'id': event.id,
                'name': event.name,
                'is_active': bool(event.is_active),
                'description': event.description or '',
                'start_date': event.start_date.isoformat() if event.start_date else None,
                'end_date': event.end_date.isoformat() if event.end_date else None,
                'budget_summary': _compute_budget_summary(event),
                'url': url_for('booking_personal.index', event_id=event.id),
            },
            'stages': [
                {'id': s.id, 'name': s.name, 'color': s.color, 'budget': s.budget}
                for s in stages
            ],
            'fields': [
                {
                    'id': f.id,
                    'field_key': f.field_key,
                    'label': f.label,
                    'field_type': f.field_type,
                    'options': [
                        opt.get('value') if isinstance(opt, dict) else opt
                        for opt in (f.get_options() or [])
                    ][:15],
                }
                for f in event.fields[:30]
            ],
            'timetable_days': [
                {
                    'id': d.id,
                    'label': d.label,
                    'day_date': d.day_date.isoformat() if d.day_date else None,
                    'start_hour': d.start_hour,
                    'end_hour': d.end_hour,
                }
                for d in days
            ],
            'entries': entries_out[:25],
            'total_entries': len(entries_out),
        }

    if tool_name == 'booking_get_entry':
        entry = db.session.get(BookingPersonalEntry, args.get('entry_id'))
        if not entry:
            return {'error': 'Booking entry not found'}
        entry.compute_formula_values(entry.event.fields)
        return {
            'entry': {
                'id': entry.id,
                'event_id': entry.event_id,
                'name': entry.name,
                'status': entry.status,
                'email': entry.email or '',
                'phone': entry.phone or '',
                'custom_data': entry.get_custom_data(),
                'url': url_for('booking_personal.act_detail', event_id=entry.event_id, entry_id=entry.id),
            },
            'fields': [
                {'id': f.id, 'field_key': f.field_key, 'label': f.label, 'field_type': f.field_type}
                for f in entry.event.fields[:30]
            ],
        }

    if tool_name == 'booking_get_timetable':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}
        stages = _ensure_stages_for_event(event)
        days = _ensure_timetable_days_for_event(event)
        day_filter = args.get('day_id')
        stage_filter = args.get('stage_id')
        slots_out = []
        for sl in event.timetable_slots:
            if day_filter and sl.day_id != int(day_filter):
                continue
            if stage_filter and sl.stage_id != int(stage_filter):
                continue
            slots_out.append(sl.to_dict())
        return {
            'event_id': event.id,
            'event_name': event.name,
            'url': url_for('booking_personal.timetable_view', event_id=event.id),
            'stages': [{'id': s.id, 'name': s.name, 'color': s.color} for s in stages],
            'days': [d.to_dict() for d in days],
            'custom_fields': [cf.to_dict() for cf in event.timetable_custom_fields],
            'slots': slots_out[:40],
        }

    if tool_name == 'booking_list_templates':
        templates = BookingPersonalTemplate.query.order_by(BookingPersonalTemplate.is_default.desc(), BookingPersonalTemplate.name.asc()).all()
        return {
            'templates': [
                {
                    'id': t.id,
                    'name': t.name,
                    'description': t.description or '',
                    'is_default': bool(t.is_default),
                    'field_count': len(t.get_fields() or []),
                }
                for t in templates
            ],
            'url': url_for('booking_personal.templates_view'),
        }

    return {'error': 'Unknown booking read tool'}


def _make_pending(user_id: int, tool_name: str, clean_args: dict[str, Any], action_key: str, detail: str, risk_level: str = 'normal', risk_text: str = '') -> tuple[dict[str, Any], dict[str, Any]]:
    from app.utils.ai_tools import sign_pending_action

    mod_label = translate('settings.admin.admin_modules.module_booking_personal')
    action_label = translate(f'ai_assistant.actions.{action_key}')
    pending = {
        'token': sign_pending_action(user_id, tool_name, clean_args),
        'module': mod_label,
        'action_chain': f"{mod_label} → {action_label} → {detail}",
        'risk_level': risk_level,
        'risk_text': risk_text,
    }
    return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending


def stage_booking_write_tool(user, tool_name: str, args: dict[str, Any]) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    from app.models.booking_personal import (
        BookingPersonalEntry,
        BookingPersonalEvent,
        BookingPersonalField,
        BookingPersonalStage,
        BookingPersonalTemplate,
        BookingPersonalTimetableCustomField,
        BookingPersonalTimetableDay,
        BookingPersonalTimetableSlot,
    )
    from app.blueprints.booking_personal.views import _parse_hhmm_to_minutes

    if tool_name == 'booking_create_event':
        name = (args.get('name') or '').strip()[:200]
        if not name:
            return {'error': 'Event name is required'}, None
        try:
            start_d = _parse_date_opt(args.get('start_date'))
            end_d = _parse_date_opt(args.get('end_date'))
            budget = _parse_budget_opt(args.get('total_budget'))
        except ValueError as exc:
            return {'error': str(exc)}, None
        template_id = args.get('template_id')
        if template_id is not None:
            if not db.session.get(BookingPersonalTemplate, int(template_id)):
                return {'error': 'Template not found'}, None
        clean = {
            'name': name,
            'template_id': int(template_id) if template_id else None,
            'total_budget': budget,
            'start_date': start_d.isoformat() if start_d else None,
            'end_date': end_d.isoformat() if end_d else None,
            'description': (args.get('description') or '').strip()[:2000],
        }
        return _make_pending(user.id, tool_name, clean, 'booking_create_event', f"„{name}“")

    if tool_name == 'booking_update_event':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        clean: dict[str, Any] = {'event_id': event.id}
        if 'name' in args and (args.get('name') or '').strip():
            clean['name'] = str(args['name']).strip()[:200]
        if 'description' in args:
            clean['description'] = str(args.get('description') or '').strip()[:2000]
        if 'start_date' in args:
            try:
                d = _parse_date_opt(args.get('start_date'))
                clean['start_date'] = d.isoformat() if d else None
            except ValueError:
                return {'error': 'Invalid start_date (expected YYYY-MM-DD)'}, None
        if 'end_date' in args:
            try:
                d = _parse_date_opt(args.get('end_date'))
                clean['end_date'] = d.isoformat() if d else None
            except ValueError:
                return {'error': 'Invalid end_date (expected YYYY-MM-DD)'}, None
        if 'total_budget' in args:
            try:
                clean['total_budget'] = _parse_budget_opt(args.get('total_budget'))
            except ValueError as exc:
                return {'error': str(exc)}, None
        if 'is_active' in args:
            clean['is_active'] = bool(args.get('is_active'))
        if 'apply_enabled' in args:
            clean['apply_enabled'] = bool(args.get('apply_enabled'))
        return _make_pending(user.id, tool_name, clean, 'booking_update_event', f"„{event.name}“")

    if tool_name == 'booking_delete_event':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        return _make_pending(
            user.id,
            tool_name,
            {'event_id': event.id},
            'booking_delete_event',
            f"„{event.name}“",
            risk_level='warning',
            risk_text=translate('ai_assistant.risk.booking_delete_event', name=event.name),
        )

    if tool_name == 'booking_create_entry':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        name = (args.get('name') or '').strip()[:200]
        if not name:
            return {'error': 'Act/Entry name is required'}, None
        stage_id = args.get('stage_id')
        stage_name = (args.get('stage_name') or '').strip()
        if stage_id:
            st = BookingPersonalStage.query.filter_by(id=int(stage_id), event_id=event.id).first()
            if not st:
                return {'error': 'Stage not found in this event'}, None
            stage_name = st.name
        custom_data = args.get('custom_data') if isinstance(args.get('custom_data'), dict) else {}
        clean = {
            'event_id': event.id,
            'name': name,
            'status': (args.get('status') or 'Angefragt').strip()[:50] or 'Angefragt',
            'email': (args.get('email') or '').strip()[:255],
            'gage': str(args.get('gage')) if args.get('gage') not in (None, '') else '',
            'steuersatz': (args.get('steuersatz') or '').strip()[:50],
            'stage_name': stage_name,
            'custom_data': custom_data,
        }
        return _make_pending(user.id, tool_name, clean, 'booking_create_entry', f"„{name}“ ({event.name})")

    if tool_name == 'booking_update_entry':
        entry = db.session.get(BookingPersonalEntry, args.get('entry_id'))
        if not entry:
            return {'error': 'Booking entry not found'}, None
        clean: dict[str, Any] = {'entry_id': entry.id}
        if 'name' in args and (args.get('name') or '').strip():
            clean['name'] = str(args['name']).strip()[:200]
        if 'status' in args and (args.get('status') or '').strip():
            clean['status'] = str(args['status']).strip()[:50]
        if isinstance(args.get('custom_data'), dict):
            clean['custom_data'] = args['custom_data']
        return _make_pending(user.id, tool_name, clean, 'booking_update_entry', f"„{entry.name or entry.id}“ ({entry.event.name})")

    if tool_name == 'booking_delete_entry':
        entry = db.session.get(BookingPersonalEntry, args.get('entry_id'))
        if not entry:
            return {'error': 'Booking entry not found'}, None
        return _make_pending(
            user.id,
            tool_name,
            {'entry_id': entry.id},
            'booking_delete_entry',
            f"„{entry.name or entry.id}“ ({entry.event.name})",
            risk_level='warning',
            risk_text=translate('ai_assistant.risk.booking_delete_entry', name=entry.name or str(entry.id)),
        )

    if tool_name == 'booking_create_stage':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        name = (args.get('name') or '').strip()[:120]
        if not name:
            return {'error': 'Stage name is required'}, None
        if any(s.name.strip().lower() == name.lower() for s in event.stages):
            return {'error': 'Stage with this name already exists'}, None
        try:
            budget = _parse_budget_opt(args.get('budget'))
        except ValueError as exc:
            return {'error': str(exc)}, None
        clean = {
            'event_id': event.id,
            'name': name,
            'color': (args.get('color') or 'primary').strip()[:30] or 'primary',
            'budget': budget,
            'notes': (args.get('notes') or '').strip()[:1000],
        }
        return _make_pending(user.id, tool_name, clean, 'booking_create_stage', f"„{name}“ ({event.name})")

    if tool_name == 'booking_update_stage':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        stage = BookingPersonalStage.query.filter_by(id=args.get('stage_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not stage:
            return {'error': 'Stage not found'}, None
        clean: dict[str, Any] = {'event_id': event.id, 'stage_id': stage.id}
        if 'name' in args and (args.get('name') or '').strip():
            new_name = str(args['name']).strip()[:120]
            if any(s.id != stage.id and s.name.strip().lower() == new_name.lower() for s in event.stages):
                return {'error': 'Another stage already uses this name'}, None
            clean['name'] = new_name
        if 'color' in args:
            clean['color'] = (args.get('color') or 'primary').strip()[:30] or 'primary'
        if 'budget' in args:
            try:
                clean['budget'] = _parse_budget_opt(args.get('budget'))
            except ValueError as exc:
                return {'error': str(exc)}, None
        if 'notes' in args:
            clean['notes'] = (args.get('notes') or '').strip()[:1000]
        return _make_pending(user.id, tool_name, clean, 'booking_update_stage', f"„{stage.name}“ ({event.name})")

    if tool_name == 'booking_delete_stage':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        stage = BookingPersonalStage.query.filter_by(id=args.get('stage_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not stage:
            return {'error': 'Stage not found'}, None
        return _make_pending(
            user.id,
            tool_name,
            {'event_id': event.id, 'stage_id': stage.id},
            'booking_delete_stage',
            f"„{stage.name}“ ({event.name})",
            risk_level='warning',
            risk_text=translate('ai_assistant.risk.booking_delete_stage', name=stage.name),
        )

    if tool_name == 'booking_add_field':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        label = (args.get('label') or '').strip()[:120]
        if not label:
            return {'error': 'Field label is required'}, None
        clean = {
            'event_id': event.id,
            'label': label,
            'field_type': (args.get('field_type') or 'text').strip()[:40],
            'options': args.get('options') if isinstance(args.get('options'), list) else None,
            'is_required': bool(args.get('is_required', False)),
            'is_external': bool(args.get('is_external', False)),
            'is_internal': bool(args.get('is_internal', True)),
            'visible_in_overview': bool(args.get('visible_in_overview', True)),
            'help_text': (args.get('help_text') or '').strip()[:500],
        }
        return _make_pending(user.id, tool_name, clean, 'booking_add_field', f"„{label}“ ({event.name})")

    if tool_name == 'booking_update_field':
        field = db.session.get(BookingPersonalField, args.get('field_id'))
        if not field:
            return {'error': 'Field not found'}, None
        clean: dict[str, Any] = {'field_id': field.id}
        for key in ('label', 'field_type', 'is_required', 'is_external', 'is_internal', 'visible_in_overview', 'help_text', 'options'):
            if key in args:
                clean[key] = args[key]
        return _make_pending(user.id, tool_name, clean, 'booking_update_field', f"„{field.label}“ ({field.event.name})")

    if tool_name == 'booking_delete_field':
        field = db.session.get(BookingPersonalField, args.get('field_id'))
        if not field:
            return {'error': 'Field not found'}, None
        return _make_pending(
            user.id,
            tool_name,
            {'field_id': field.id},
            'booking_delete_field',
            f"„{field.label}“ ({field.event.name})",
            risk_level='warning',
            risk_text=translate('ai_assistant.risk.booking_delete_field', name=field.label),
        )

    if tool_name == 'booking_create_timetable_day':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        label = (args.get('label') or '').strip()[:120]
        if not label:
            return {'error': 'Day label is required'}, None
        try:
            d = _parse_date_opt(args.get('day_date'))
        except ValueError:
            return {'error': 'Invalid day_date (expected YYYY-MM-DD)'}, None
        start_hour = max(0, min(23, int(args.get('start_hour') if args.get('start_hour') is not None else 0)))
        end_hour = max(start_hour + 1, min(24, int(args.get('end_hour') if args.get('end_hour') is not None else 24)))
        clean = {
            'event_id': event.id,
            'label': label,
            'day_date': d.isoformat() if d else None,
            'start_hour': start_hour,
            'end_hour': end_hour,
        }
        return _make_pending(user.id, tool_name, clean, 'booking_create_timetable_day', f"„{label}“ ({event.name})")

    if tool_name == 'booking_update_timetable_day':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        day = BookingPersonalTimetableDay.query.filter_by(id=args.get('day_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not day:
            return {'error': 'Timetable day not found'}, None
        clean: dict[str, Any] = {'event_id': event.id, 'day_id': day.id}
        if 'label' in args and (args.get('label') or '').strip():
            clean['label'] = str(args['label']).strip()[:120]
        if 'day_date' in args:
            try:
                d = _parse_date_opt(args.get('day_date'))
                clean['day_date'] = d.isoformat() if d else None
            except ValueError:
                return {'error': 'Invalid day_date (expected YYYY-MM-DD)'}, None
        if 'start_hour' in args or 'end_hour' in args:
            sh = max(0, min(23, int(args.get('start_hour') if args.get('start_hour') is not None else day.start_hour)))
            eh = max(sh + 1, min(24, int(args.get('end_hour') if args.get('end_hour') is not None else day.end_hour)))
            clean['start_hour'] = sh
            clean['end_hour'] = eh
        return _make_pending(user.id, tool_name, clean, 'booking_update_timetable_day', f"„{day.label}“ ({event.name})")

    if tool_name == 'booking_delete_timetable_day':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        day = BookingPersonalTimetableDay.query.filter_by(id=args.get('day_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not day:
            return {'error': 'Timetable day not found'}, None
        if len(event.timetable_days) <= 1:
            return {'error': 'At least one timetable day must remain'}, None
        return _make_pending(
            user.id,
            tool_name,
            {'event_id': event.id, 'day_id': day.id},
            'booking_delete_timetable_day',
            f"„{day.label}“ ({event.name})",
            risk_level='warning',
            risk_text=translate('ai_assistant.risk.booking_delete_timetable_day', name=day.label),
        )

    if tool_name == 'booking_create_timetable_slot':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        day = BookingPersonalTimetableDay.query.filter_by(id=args.get('day_id'), event_id=event.id).first()
        stage = BookingPersonalStage.query.filter_by(id=args.get('stage_id'), event_id=event.id).first()
        if not day or not stage:
            return {'error': 'Invalid day_id or stage_id for this event'}, None
        try:
            start_min = _parse_hhmm_to_minutes(args.get('start_time'), day.start_hour)
            end_min = _parse_hhmm_to_minutes(args.get('end_time'), day.start_hour)
        except (ValueError, TypeError):
            return {'error': 'Invalid start_time or end_time (expected HH:MM)'}, None
        if end_min <= start_min:
            return {'error': 'end_time must be after start_time'}, None

        entry_id = args.get('entry_id')
        entry_label = ''
        if entry_id:
            entry = BookingPersonalEntry.query.filter_by(id=int(entry_id), event_id=event.id).first()
            if not entry:
                return {'error': 'Act/Entry not found in this event'}, None
            entry_id = entry.id
            entry_label = entry.name or f'#{entry.id}'
        else:
            entry_id = None

        slot_type = (args.get('slot_type') or 'artist').strip()
        if slot_type not in ('artist', 'changeover', 'soundcheck', 'break', 'custom'):
            slot_type = 'artist'
        title = (args.get('title') or '').strip()[:200]
        clean = {
            'event_id': event.id,
            'day_id': day.id,
            'stage_id': stage.id,
            'entry_id': entry_id,
            'slot_type': slot_type,
            'title': title,
            'start_minute': start_min,
            'end_minute': end_min,
            'is_public': bool(args['is_public']) if 'is_public' in args else (slot_type in ('artist', 'custom')),
            'public_notes': (args.get('public_notes') or '').strip()[:1000],
            'internal_notes': (args.get('internal_notes') or '').strip()[:1000],
            'color': (args.get('color') or '').strip()[:30],
            'custom_values': args.get('custom_values') if isinstance(args.get('custom_values'), dict) else {},
        }
        slot_label = title or entry_label or slot_type
        detail = f"„{slot_label}“ ({stage.name}, {args.get('start_time')}–{args.get('end_time')})"
        return _make_pending(user.id, tool_name, clean, 'booking_create_timetable_slot', detail)

    if tool_name == 'booking_update_timetable_slot':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        slot = BookingPersonalTimetableSlot.query.filter_by(id=args.get('slot_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not slot:
            return {'error': 'Timetable slot not found'}, None
        day = slot.day
        clean: dict[str, Any] = {'event_id': event.id, 'slot_id': slot.id}
        if 'day_id' in args and args.get('day_id'):
            d = BookingPersonalTimetableDay.query.filter_by(id=int(args['day_id']), event_id=event.id).first()
            if not d:
                return {'error': 'Day not found'}, None
            day = d
            clean['day_id'] = d.id
        if 'stage_id' in args and args.get('stage_id'):
            st = BookingPersonalStage.query.filter_by(id=int(args['stage_id']), event_id=event.id).first()
            if not st:
                return {'error': 'Stage not found'}, None
            clean['stage_id'] = st.id
        if 'entry_id' in args:
            raw_e = args.get('entry_id')
            if raw_e in (None, '', 0):
                clean['entry_id'] = None
            else:
                e = BookingPersonalEntry.query.filter_by(id=int(raw_e), event_id=event.id).first()
                if not e:
                    return {'error': 'Act/Entry not found'}, None
                clean['entry_id'] = e.id
        for key in ('slot_type', 'title', 'is_public', 'public_notes', 'internal_notes', 'color', 'custom_values'):
            if key in args:
                clean[key] = args[key]
        try:
            new_start = _parse_hhmm_to_minutes(args['start_time'], day.start_hour) if 'start_time' in args else slot.start_minute
            new_end = _parse_hhmm_to_minutes(args['end_time'], day.start_hour) if 'end_time' in args else slot.end_minute
        except (ValueError, TypeError):
            return {'error': 'Invalid start_time or end_time'}, None
        if new_end <= new_start:
            return {'error': 'end_time must be after start_time'}, None
        clean['start_minute'] = new_start
        clean['end_minute'] = new_end
        return _make_pending(user.id, tool_name, clean, 'booking_update_timetable_slot', f"Slot #{slot.id} ({event.name})")

    if tool_name == 'booking_delete_timetable_slot':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        slot = BookingPersonalTimetableSlot.query.filter_by(id=args.get('slot_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not slot:
            return {'error': 'Timetable slot not found'}, None
        return _make_pending(
            user.id,
            tool_name,
            {'event_id': event.id, 'slot_id': slot.id},
            'booking_delete_timetable_slot',
            f"„{slot.title or (slot.entry.name if slot.entry else slot.slot_type)}“ ({event.name})",
            risk_level='warning',
            risk_text=translate('ai_assistant.risk.booking_delete_timetable_slot'),
        )

    if tool_name == 'booking_manage_timetable_custom_field':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'error': 'Booking event not found'}, None
        action = (args.get('action') or '').strip().lower()
        if action == 'create':
            label = (args.get('label') or '').strip()[:120]
            if not label:
                return {'error': 'label is required'}, None
            clean = {
                'event_id': event.id,
                'action': 'create',
                'label': label,
                'field_type': (args.get('field_type') or 'text').strip()[:30] or 'text',
                'is_internal': bool(args.get('is_internal', True)),
            }
            return _make_pending(user.id, tool_name, clean, 'booking_manage_timetable_custom_field', f"+ „{label}“ ({event.name})")
        if action == 'delete':
            cf = BookingPersonalTimetableCustomField.query.filter_by(id=args.get('cf_id'), event_id=event.id).first()
            if not cf:
                return {'error': 'Timetable custom field not found'}, None
            return _make_pending(
                user.id,
                tool_name,
                {'event_id': event.id, 'action': 'delete', 'cf_id': cf.id},
                'booking_manage_timetable_custom_field',
                f"− „{cf.label}“ ({event.name})",
                risk_level='warning',
                risk_text=translate('ai_assistant.risk.booking_delete_field', name=cf.label),
            )
        return {'error': 'Invalid action (expected create or delete)'}, None

    if tool_name == 'booking_apply_template':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        tmpl = db.session.get(BookingPersonalTemplate, args.get('template_id'))
        if not event or not tmpl:
            return {'error': 'Event or template not found'}, None
        return _make_pending(
            user.id,
            tool_name,
            {'event_id': event.id, 'template_id': tmpl.id},
            'booking_apply_template',
            f"„{tmpl.name}“ → „{event.name}“",
        )

    if tool_name == 'booking_send_entry_mail':
        from app.blueprints.booking_personal.mail import get_available_placeholders, render_template_string

        entry = db.session.get(BookingPersonalEntry, args.get('entry_id'))
        if not entry:
            return {'error': 'Booking entry not found'}, None
        event = entry.event
        mail_type = (args.get('mail_type') or 'accept').strip().lower()
        if mail_type not in ('accept', 'reject', 'invite'):
            return {'error': 'Invalid mail_type (expected accept, reject, or invite)'}, None
        mail_lang = (args.get('lang') or 'de').strip().lower()
        recipient = (args.get('recipient') or entry.email or entry.get_value('mail') or '').strip()
        if not recipient or '@' not in recipient:
            return {'error': 'Valid recipient email address is required'}, None

        placeholders = get_available_placeholders(event, entry)
        if mail_type == 'reject':
            subj_t = (event.reject_template_subject_en or event.reject_template_subject) if mail_lang == 'en' else event.reject_template_subject
            body_t = (event.reject_template_body_en or event.reject_template_body) if mail_lang == 'en' else event.reject_template_body
        elif mail_type == 'invite':
            subj_t = (event.invite_template_subject_en or event.invite_template_subject) if mail_lang == 'en' else event.invite_template_subject
            body_t = (event.invite_template_body_en or event.invite_template_body) if mail_lang == 'en' else event.invite_template_body
        else:
            subj_t = (event.accept_template_subject_en or event.accept_template_subject) if mail_lang == 'en' else event.accept_template_subject
            body_t = (event.accept_template_body_en or event.accept_template_body) if mail_lang == 'en' else event.accept_template_body

        subject = (args.get('subject') or render_template_string(subj_t, placeholders) or '').strip()[:255]
        body = (args.get('body') or render_template_string(body_t, placeholders) or '')[:15000]
        if not subject:
            return {'error': 'Email subject must not be empty'}, None
        clean = {
            'entry_id': entry.id,
            'mail_type': mail_type,
            'recipient': recipient,
            'subject': subject,
            'body': body,
        }
        return _make_pending(
            user.id,
            tool_name,
            clean,
            'booking_send_entry_mail',
            f"„{entry.name or entry.id}“ ({recipient})",
            risk_level='warning',
            risk_text=translate('ai_assistant.risk.booking_send_mail', email=recipient),
        )

    return {'error': 'Unknown booking write tool'}, None


def execute_booking_pending_action(tool_name: str, args: dict[str, Any], user, jti: str) -> dict[str, Any]:
    from app.models.booking_personal import (
        BookingPersonalEntry,
        BookingPersonalEvent,
        BookingPersonalField,
        BookingPersonalStage,
        BookingPersonalTemplate,
        BookingPersonalTimetableCustomField,
        BookingPersonalTimetableDay,
        BookingPersonalTimetableSlot,
    )
    from app.blueprints.booking_personal.views import (
        _ensure_stages_for_event,
        _find_area_field,
        _sort_timetable_days_by_date,
        _sync_stages_to_area_field,
        auto_column_width,
    )
    from app.utils.ai_tools import _consume_action_jti
    from app.utils.booking_personal_presets import (
        FESTIVAL_STANDARD_FIELDS,
        apply_template_to_event,
        infer_category,
    )

    if tool_name == 'booking_create_event':
        _consume_action_jti(jti)
        event = BookingPersonalEvent(
            name=args['name'],
            description=args.get('description') or None,
            start_date=_parse_date_opt(args.get('start_date')),
            end_date=_parse_date_opt(args.get('end_date')),
            total_budget=args.get('total_budget'),
            created_by=user.id,
        )
        db.session.add(event)
        db.session.flush()
        fields_def = FESTIVAL_STANDARD_FIELDS
        if args.get('template_id'):
            tmpl = db.session.get(BookingPersonalTemplate, int(args['template_id']))
            if tmpl and tmpl.get_fields():
                fields_def = tmpl.get_fields()
        apply_template_to_event(event, fields_def, db.session)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_event_created', name=event.name),
            'url': url_for('booking_personal.index', event_id=event.id),
        }

    if tool_name == 'booking_update_event':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        if 'name' in args:
            event.name = args['name']
        if 'description' in args:
            event.description = args['description'] or None
        if 'start_date' in args:
            event.start_date = _parse_date_opt(args.get('start_date'))
        if 'end_date' in args:
            event.end_date = _parse_date_opt(args.get('end_date'))
        if 'total_budget' in args:
            event.total_budget = args['total_budget']
        if 'is_active' in args:
            event.is_active = bool(args['is_active'])
        if 'apply_enabled' in args:
            event.apply_enabled = bool(args['apply_enabled'])
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_event_updated', name=event.name),
            'url': url_for('booking_personal.index', event_id=event.id),
        }

    if tool_name == 'booking_delete_event':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        name = event.name
        db.session.delete(event)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_event_deleted', name=name),
            'url': url_for('booking_personal.index'),
        }

    if tool_name == 'booking_create_entry':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        max_order = db.session.query(db.func.max(BookingPersonalEntry.order_index)).filter_by(event_id=event.id).scalar() or 0
        status_val = args.get('status') or 'Angefragt'
        entry = BookingPersonalEntry(
            event_id=event.id,
            name=args['name'],
            email=args.get('email') or None,
            order_index=max_order + 1,
            status=status_val,
        )
        entry.set_value('project_name', args['name'])
        entry.set_value('status_booking', status_val)
        if args.get('email'):
            entry.set_value('mail', args['email'])
        if args.get('gage') not in (None, ''):
            entry.set_value('gage', BookingPersonalEntry.format_currency_value(args['gage']))
        else:
            entry.set_value('gage', '€0.00')
        if args.get('steuersatz'):
            entry.set_value('steuersatz', args['steuersatz'])
        if args.get('stage_name'):
            area_field = _find_area_field(event.fields)
            if area_field:
                if area_field.field_type == 'multi_select':
                    entry.set_value(area_field.field_key, [args['stage_name']])
                else:
                    entry.set_value(area_field.field_key, args['stage_name'])
        fields_by_key = {f.field_key: f for f in event.fields}
        for k, v in (args.get('custom_data') or {}).items():
            f_obj = fields_by_key.get(k)
            if f_obj and f_obj.field_type == 'currency':
                v = BookingPersonalEntry.format_currency_value(v)
            entry.set_value(k, v)
        entry.compute_formula_values(event.fields)
        db.session.add(entry)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_entry_created', name=entry.name),
            'url': url_for('booking_personal.act_detail', event_id=event.id, entry_id=entry.id),
        }

    if tool_name == 'booking_update_entry':
        entry = db.session.get(BookingPersonalEntry, args.get('entry_id'))
        if not entry:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        if 'name' in args:
            entry.name = args['name']
            entry.set_value('project_name', args['name'])
        if 'status' in args:
            entry.status = args['status']
            entry.set_value('status_booking', args['status'])
        fields_by_key = {f.field_key: f for f in entry.event.fields}
        for k, v in (args.get('custom_data') or {}).items():
            f_obj = fields_by_key.get(k)
            if f_obj and f_obj.field_type == 'currency':
                v = BookingPersonalEntry.format_currency_value(v)
            entry.set_value(k, v)
        entry.compute_formula_values(entry.event.fields)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_entry_updated', name=entry.name or str(entry.id)),
            'url': url_for('booking_personal.act_detail', event_id=entry.event_id, entry_id=entry.id),
        }

    if tool_name == 'booking_delete_entry':
        entry = db.session.get(BookingPersonalEntry, args.get('entry_id'))
        if not entry:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        event_id = entry.event_id
        name = entry.name or str(entry.id)
        db.session.delete(entry)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_entry_deleted', name=name),
            'url': url_for('booking_personal.index', event_id=event_id),
        }

    if tool_name == 'booking_create_stage':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        _ensure_stages_for_event(event)
        max_order = db.session.query(db.func.max(BookingPersonalStage.order_index)).filter_by(event_id=event.id).scalar()
        stage = BookingPersonalStage(
            event_id=event.id,
            name=args['name'],
            color=args.get('color') or 'primary',
            budget=args.get('budget'),
            notes=args.get('notes') or None,
            order_index=(max_order + 1) if max_order is not None else 0,
        )
        db.session.add(stage)
        db.session.flush()
        _sync_stages_to_area_field(event)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_stage_created', name=stage.name),
            'url': url_for('booking_personal.stages_view', event_id=event.id),
        }

    if tool_name == 'booking_update_stage':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        stage = BookingPersonalStage.query.filter_by(id=args.get('stage_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not stage:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        old_name = stage.name
        if 'name' in args:
            stage.name = args['name']
        if 'color' in args:
            stage.color = args['color']
        if 'budget' in args:
            stage.budget = args['budget']
        if 'notes' in args:
            stage.notes = args['notes'] or None
        if stage.name != old_name:
            area_field = _find_area_field(event.fields)
            if area_field:
                for entry in event.entries:
                    raw_val = entry.get_custom_data().get(area_field.field_key)
                    if isinstance(raw_val, list):
                        updated = [stage.name if str(v).strip() == old_name else v for v in raw_val]
                        if updated != raw_val:
                            entry.set_value(area_field.field_key, updated)
                    elif raw_val and str(raw_val).strip() == old_name:
                        entry.set_value(area_field.field_key, stage.name)
        _sync_stages_to_area_field(event)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_stage_updated', name=stage.name),
            'url': url_for('booking_personal.stages_view', event_id=event.id),
        }

    if tool_name == 'booking_delete_stage':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        stage = BookingPersonalStage.query.filter_by(id=args.get('stage_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not stage:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        name = stage.name
        db.session.delete(stage)
        db.session.flush()
        _sync_stages_to_area_field(event)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_stage_deleted', name=name),
            'url': url_for('booking_personal.stages_view', event_id=event.id),
        }

    if tool_name == 'booking_add_field':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        label = args['label']
        base_key = re.sub(
            r'[^a-z0-9_]',
            '',
            label.lower().replace(' ', '_').replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss'),
        ) or 'custom_col'
        existing_keys = {f.field_key for f in event.fields}
        field_key = base_key
        counter = 1
        while field_key in existing_keys:
            field_key = f'{base_key}_{counter}'
            counter += 1
        max_order = db.session.query(db.func.max(BookingPersonalField.field_order)).filter_by(event_id=event.id).scalar() or 0
        field_type = args.get('field_type') or 'text'
        field = BookingPersonalField(
            event_id=event.id,
            field_key=field_key,
            label=label,
            label_en=label,
            field_type=field_type,
            category=infer_category(field_key),
            field_order=max_order + 1,
            width=auto_column_width(field_type, label),
            is_required=bool(args.get('is_required', False)),
            is_external=bool(args.get('is_external', False)),
            is_internal=bool(args.get('is_internal', True)),
            visible_in_overview=bool(args.get('visible_in_overview', True)),
            help_text=args.get('help_text') or '',
        )
        if args.get('options'):
            field.set_options(args['options'])
        db.session.add(field)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_field_created', name=field.label),
            'url': url_for('booking_personal.index', event_id=event.id),
        }

    if tool_name == 'booking_update_field':
        field = db.session.get(BookingPersonalField, args.get('field_id'))
        if not field:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        if 'label' in args and str(args['label']).strip():
            field.label = str(args['label']).strip()
        if 'field_type' in args:
            field.field_type = args['field_type']
        for attr in ('is_required', 'is_external', 'is_internal', 'visible_in_overview'):
            if attr in args:
                setattr(field, attr, bool(args[attr]))
        if 'help_text' in args:
            field.help_text = args['help_text'] or ''
        if 'options' in args and isinstance(args['options'], list):
            field.set_options(args['options'])
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_field_updated', name=field.label),
            'url': url_for('booking_personal.index', event_id=field.event_id),
        }

    if tool_name == 'booking_delete_field':
        field = db.session.get(BookingPersonalField, args.get('field_id'))
        if not field:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        event_id = field.event_id
        label = field.label
        db.session.delete(field)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_field_deleted', name=label),
            'url': url_for('booking_personal.index', event_id=event_id),
        }

    if tool_name == 'booking_create_timetable_day':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        day_date = _parse_date_opt(args.get('day_date'))
        max_order = db.session.query(db.func.max(BookingPersonalTimetableDay.order_index)).filter_by(event_id=event.id).scalar()
        day = BookingPersonalTimetableDay(
            event_id=event.id,
            label=args['label'],
            day_date=day_date,
            start_hour=args['start_hour'],
            end_hour=args['end_hour'],
            order_index=(max_order + 1) if max_order is not None else 0,
        )
        db.session.add(day)
        db.session.flush()
        if day_date is not None:
            _sort_timetable_days_by_date(event)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_timetable_day_created', name=day.label),
            'url': url_for('booking_personal.timetable_view', event_id=event.id, day_id=day.id),
        }

    if tool_name == 'booking_update_timetable_day':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        day = BookingPersonalTimetableDay.query.filter_by(id=args.get('day_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not day:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        if 'label' in args:
            day.label = args['label']
        if 'day_date' in args:
            day.day_date = _parse_date_opt(args.get('day_date'))
            if day.day_date is not None:
                _sort_timetable_days_by_date(event)
        if 'start_hour' in args:
            day.start_hour = args['start_hour']
        if 'end_hour' in args:
            day.end_hour = args['end_hour']
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_timetable_day_updated', name=day.label),
            'url': url_for('booking_personal.timetable_view', event_id=event.id, day_id=day.id),
        }

    if tool_name == 'booking_delete_timetable_day':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        day = BookingPersonalTimetableDay.query.filter_by(id=args.get('day_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not day or len(event.timetable_days) <= 1:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        label = day.label
        db.session.delete(day)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_timetable_day_deleted', name=label),
            'url': url_for('booking_personal.timetable_view', event_id=event.id),
        }

    if tool_name == 'booking_create_timetable_slot':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        slot = BookingPersonalTimetableSlot(
            event_id=event.id,
            day_id=args['day_id'],
            stage_id=args['stage_id'],
            entry_id=args.get('entry_id'),
            slot_type=args.get('slot_type') or 'artist',
            title=args.get('title') or None,
            start_minute=args['start_minute'],
            end_minute=args['end_minute'],
            is_public=bool(args.get('is_public', True)),
            public_notes=args.get('public_notes') or None,
            internal_notes=args.get('internal_notes') or None,
            color=args.get('color') or None,
        )
        if isinstance(args.get('custom_values'), dict):
            slot.set_custom_values(args['custom_values'])
        db.session.add(slot)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_timetable_slot_created'),
            'url': url_for('booking_personal.timetable_view', event_id=event.id, day_id=slot.day_id),
        }

    if tool_name == 'booking_update_timetable_slot':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        slot = BookingPersonalTimetableSlot.query.filter_by(id=args.get('slot_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not slot:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        for attr in ('day_id', 'stage_id', 'entry_id', 'slot_type', 'start_minute', 'end_minute'):
            if attr in args:
                setattr(slot, attr, args[attr])
        for attr in ('title', 'public_notes', 'internal_notes', 'color'):
            if attr in args:
                setattr(slot, attr, (args[attr] or '').strip() or None)
        if 'is_public' in args:
            slot.is_public = bool(args['is_public'])
        if isinstance(args.get('custom_values'), dict):
            slot.set_custom_values(args['custom_values'])
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_timetable_slot_updated'),
            'url': url_for('booking_personal.timetable_view', event_id=event.id, day_id=slot.day_id),
        }

    if tool_name == 'booking_delete_timetable_slot':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        slot = BookingPersonalTimetableSlot.query.filter_by(id=args.get('slot_id'), event_id=args.get('event_id')).first() if event else None
        if not event or not slot:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        day_id = slot.day_id
        db.session.delete(slot)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_timetable_slot_deleted'),
            'url': url_for('booking_personal.timetable_view', event_id=event.id, day_id=day_id),
        }

    if tool_name == 'booking_manage_timetable_custom_field':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        if not event:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        action = args.get('action')
        if action == 'create':
            _consume_action_jti(jti)
            label = args['label']
            base_key = re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_') or 'freifeld'
            existing_keys = {cf.field_key for cf in event.timetable_custom_fields}
            field_key = base_key
            counter = 2
            while field_key in existing_keys:
                field_key = f'{base_key}_{counter}'
                counter += 1
            max_order = db.session.query(db.func.max(BookingPersonalTimetableCustomField.order_index)).filter_by(event_id=event.id).scalar()
            cf = BookingPersonalTimetableCustomField(
                event_id=event.id,
                field_key=field_key,
                label=label,
                field_type=args.get('field_type') or 'text',
                is_internal=bool(args.get('is_internal', True)),
                order_index=(max_order + 1) if max_order is not None else 0,
            )
            db.session.add(cf)
            db.session.commit()
            return {
                'ok': True,
                'message': translate('ai_assistant.executed.booking_field_created', name=cf.label),
                'url': url_for('booking_personal.timetable_view', event_id=event.id),
            }
        if action == 'delete':
            cf = BookingPersonalTimetableCustomField.query.filter_by(id=args.get('cf_id'), event_id=event.id).first()
            if not cf:
                return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
            _consume_action_jti(jti)
            label = cf.label
            db.session.delete(cf)
            db.session.commit()
            return {
                'ok': True,
                'message': translate('ai_assistant.executed.booking_field_deleted', name=label),
                'url': url_for('booking_personal.timetable_view', event_id=event.id),
            }

    if tool_name == 'booking_apply_template':
        event = db.session.get(BookingPersonalEvent, args.get('event_id'))
        tmpl = db.session.get(BookingPersonalTemplate, args.get('template_id'))
        if not event or not tmpl:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        apply_template_to_event(event, tmpl.get_fields() or [], db.session)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_template_applied', name=tmpl.name),
            'url': url_for('booking_personal.index', event_id=event.id),
        }

    if tool_name == 'booking_send_entry_mail':
        from app.blueprints.booking_personal.mail import send_booking_personal_mail

        entry = db.session.get(BookingPersonalEntry, args.get('entry_id'))
        if not entry:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
        _consume_action_jti(jti)
        event = entry.event
        mail_type = args['mail_type']
        send_booking_personal_mail(event, entry, args['recipient'], args['subject'], args['body'])
        now = datetime.utcnow()
        if mail_type == 'accept':
            entry.acceptance_sent_at = now
            entry.set_value('status_booking', 'Zusage gesendet')
            entry.status = 'Zusage gesendet'
        elif mail_type == 'reject':
            entry.rejection_sent_at = now
            entry.set_value('status_booking', 'Absage')
            entry.status = 'Absage'
        elif mail_type == 'invite':
            entry.invite_sent_at = now
            entry.set_value('status_booking', 'Formular gesendet')
            entry.status = 'Formular gesendet'
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.booking_mail_sent', email=args['recipient']),
            'url': url_for('booking_personal.act_detail', event_id=event.id, entry_id=entry.id),
        }

    return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
