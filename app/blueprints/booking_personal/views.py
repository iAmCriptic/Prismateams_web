import io
import csv
import os
import re
import secrets
from datetime import datetime, timedelta
from flask import (
    render_template, request, jsonify, flash, redirect, url_for,
    current_app, abort, send_file, Response
)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from app import db
from app.models.email import Mailbox
from app.models.booking_personal import (
    BookingPersonalEvent,
    BookingPersonalField,
    BookingPersonalEntry,
    BookingPersonalFile,
    BookingPersonalTemplate,
    BookingPersonalStage,
    BookingPersonalTimetableDay,
    BookingPersonalTimetableCustomField,
    BookingPersonalTimetableSlot,
    is_booking_formula_field,
    minutes_to_hhmm,
)
from app.utils.access_control import has_module_access
from app.utils.common import is_module_enabled
from app.utils.booking_personal_presets import (
    FESTIVAL_STANDARD_FIELDS,
    ensure_default_template,
    apply_template_to_event,
)
from .mail import (
    get_available_placeholders,
    render_template_string,
    send_booking_personal_mail,
)
from . import booking_personal_bp


@booking_personal_bp.app_template_global('is_bp_formula_field')
def _template_is_bp_formula_field(field, include_formula=False):
    return is_booking_formula_field(field, include_formula=include_formula)


@booking_personal_bp.app_template_global('bp_stage_entry_count')
def _template_bp_stage_entry_count(event, stage):
    """Zählt die Acts/Einträge eines Events, die dieser Stage zugeordnet sind."""
    if not event or not stage:
        return 0
    area_field = _find_area_field(getattr(event, 'fields', None) or [])
    if not area_field:
        return 0
    target = (stage.name or '').strip().lower()
    if not target:
        return 0
    count = 0
    for entry in (getattr(event, 'entries', None) or []):
        raw_val = entry.get_custom_data().get(area_field.field_key)
        vals = _normalize_area_values(raw_val, area_field)
        if any(v.strip().lower() == target for v in vals):
            count += 1
    return count


ALLOWED_IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'gif'}


def auto_column_width(field_type, label=""):
    """Ermittelt eine sinnvolle Standard-Spaltenbreite automatisch."""
    ft = (field_type or '').lower()
    if ft == 'textarea':
        return 260
    elif ft in ('image_upload', 'promo_pictures'):
        return 220
    elif ft in ('file_upload', 'techrider'):
        return 200
    elif ft in ('multi_select', 'badge_select'):
        return 190
    elif ft in ('form_link', 'action_accept'):
        return 150
    elif ft in ('currency', 'counter', 'number'):
        return 140
    return max(len(label or '') * 11 + 60, 160)


def _check_access():
    if not has_module_access(current_user, 'module_booking_personal'):
        abort(403)


@booking_personal_bp.before_request
def before_request():
    # Öffentliche Routen für Formular, Bewerbung und Zusage-Übersicht sind ohne Login zugänglich
    if request.endpoint and (
        request.endpoint.endswith('.public_form') or
        request.endpoint.endswith('.public_form_submit') or
        request.endpoint.endswith('.public_overview') or
        request.endpoint.endswith('.public_apply') or
        request.endpoint.endswith('.public_apply_submit') or
        request.endpoint.endswith('.onlyoffice_document') or
        request.endpoint.endswith('.onlyoffice_callback')
    ):
        return
    if not current_user.is_authenticated:
        return current_app.login_manager.unauthorized()
    _check_access()


def _cleanup_legacy_netto_field(event):
    """Entfernt eventuell zuvor angelegte 'gage_netto'/'booking_fee_netto'-Felder, da Gage immer netto ist."""
    removed = False
    for f in list(event.fields):
        if f.field_key in ('gage_netto', 'booking_fee_netto'):
            db.session.delete(f)
            removed = True
    if removed:
        db.session.commit()


def _extract_option_values(field):
    """Extrahiert definierte Option-Werte aus einem BookingPersonalField."""
    values = []
    if not field:
        return values
    for opt in field.get_options():
        val = opt.get('value') if isinstance(opt, dict) else opt
        if val is not None:
            s = str(val).strip()
            if s and s not in values:
                values.append(s)
    return values


def _build_option_color_map(field):
    """Erstellt ein Mapping von Optionswert zu Farbname oder Hexcode."""
    color_map = {}
    if not field:
        return color_map
    for opt in field.get_options():
        if isinstance(opt, dict):
            val = opt.get('value')
            col = opt.get('color')
            if val is not None and col:
                key = str(val).strip()
                if key:
                    color_map[key] = str(col).strip()
    return color_map


def _normalize_area_values(raw_val, area_field=None):
    """Normalisiert Bereich/Stage-Werte (Einzelwert oder Multi-Select-Liste) zu einer String-Liste."""
    if not raw_val:
        return []
    if area_field is not None:
        return [v.strip() for v in area_field.parse_multi_value(raw_val) if str(v).strip()]
    if isinstance(raw_val, list):
        return [str(v).strip() for v in raw_val if str(v).strip()]
    s = str(raw_val).strip()
    if not s or s == '-':
        return []
    if s.startswith('[') and s.endswith(']'):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(v).strip() for v in parsed if str(v).strip()]
        except Exception:
            pass
    return [s]


def _find_area_field(fields):
    """Findet das Bereichs-/Stage-Feld eines Events."""
    return next(
        (
            f for f in (fields or [])
            if f.field_key in ('bereich', 'stage', 'area', 'buehne')
            or 'bereich' in (f.label or '').lower()
            or 'stage' in (f.label or '').lower()
            or 'stage' in (f.label_en or '').lower()
        ),
        None
    )


def _ensure_stages_for_event(event):
    """Stellt sicher, dass Stages für ein Event existieren (aus Bereichs-Feld vorbelegt)."""
    if not event:
        return []
    if event.stages:
        return list(event.stages)

    area_field = _find_area_field(event.fields)
    seeded = []
    seen_lower = set()
    if area_field:
        for idx, opt in enumerate(area_field.get_options()):
            val = (opt.get('value') if isinstance(opt, dict) else opt) or ''
            name = str(val).strip()
            if not name or name == '-' or name.lower() in seen_lower:
                continue
            color = (opt.get('color') if isinstance(opt, dict) else None) or 'primary'
            seen_lower.add(name.lower())
            seeded.append(BookingPersonalStage(
                event_id=event.id,
                name=name,
                color=str(color).strip() or 'primary',
                order_index=idx,
            ))

    if area_field:
        for entry in event.entries:
            raw_area = entry.get_custom_data().get(area_field.field_key)
            for area_val in _normalize_area_values(raw_area, area_field):
                if area_val != '-' and area_val.lower() not in seen_lower:
                    seen_lower.add(area_val.lower())
                    seeded.append(BookingPersonalStage(
                        event_id=event.id,
                        name=area_val,
                        color='primary',
                        order_index=len(seeded),
                    ))

    if seeded:
        for st in seeded:
            db.session.add(st)
        db.session.commit()
    return list(event.stages)


def _sync_stages_to_area_field(event):
    """Synchronisiert die Stage-Liste zurück in das Bereichs-/Stage-Feld des Events."""
    area_field = _find_area_field(event.fields)
    if not area_field:
        return
    options = [{'value': s.name, 'color': s.color or 'primary'} for s in event.stages]
    area_field.set_options(options)


def _compute_budget_summary(event):
    """Berechnet Stage-Budget-Summe und effektives Gesamtbudget eines Events."""
    stages = list(event.stages) if event else []
    stage_budgets = [float(s.budget) for s in stages if s.budget is not None]
    has_stage_budgets = len(stage_budgets) > 0
    stage_budget_sum = round(sum(stage_budgets), 2) if has_stage_budgets else None

    if event and event.total_budget is not None:
        effective = round(float(event.total_budget), 2)
        source = 'event'
    elif has_stage_budgets:
        effective = stage_budget_sum
        source = 'stages_sum'
    else:
        effective = None
        source = 'none'

    return {
        'event_total_budget': event.total_budget if event else None,
        'stage_budget_sum': stage_budget_sum,
        'has_stage_budgets': has_stage_budgets,
        'effective_total_budget': effective,
        'budget_source': source,
    }


def _extract_first_image_url(val):
    """Extrahiert den ersten gültigen Bildpfad aus einem Feldwert."""
    if not val or val == '-':
        return ''
    if isinstance(val, list):
        for item in val:
            s = str(item or '').strip()
            if s and s != '-':
                return s
        return ''
    s = str(val).strip()
    if s.startswith('[') and s.endswith(']'):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                for item in parsed:
                    p = str(item or '').strip()
                    if p and p != '-':
                        return p
        except Exception:
            pass
    return s if s != '-' else ''


def _extract_soundcloud_url(fields, custom):
    """Sucht nach einer gültigen SoundCloud-URL in den Feldern eines Acts."""
    if not custom:
        return ''
    # Priorität: explizites SoundCloud-Feld
    candidate_keys = [
        f.field_key for f in (fields or [])
        if 'soundcloud' in (f.field_key or '').lower() or 'soundcloud' in (f.label or '').lower()
    ]
    for k in candidate_keys + list(custom.keys()):
        raw = custom.get(k)
        if not raw or not isinstance(raw, str):
            continue
        val = raw.strip()
        if not val or val == '-':
            continue
        match = re.search(r'(https?://(?:www\.|m\.|on\.)?(?:soundcloud\.com|snd\.sc)/[^\s<>"\']+)', val, re.IGNORECASE)
        if match:
            return match.group(1)
        if k in candidate_keys and ('soundcloud.com/' in val.lower() or 'snd.sc/' in val.lower()):
            return val if val.startswith('http') else f'https://{val}'
    return ''


def _build_index_filter_metadata(fields, entries):
    """Bereitet Status-/Bereichs-Optionen und normalisierte Zeilen-Metadaten für Filter & Sortierung auf."""
    status_field = next(
        (f for f in fields if f.field_key in ('status_booking', 'status')),
        None
    )
    area_field = _find_area_field(fields)
    image_fields = [f for f in fields if f.field_type == 'image_upload']
    artist_image_field = next(
        (f for f in image_fields if f.field_key in ('artist_image', 'kuenstlerbild') or 'künstlerbild' in (f.label or '').lower()),
        None
    )

    status_field_key = status_field.field_key if status_field else 'status_booking'
    area_field_key = area_field.field_key if area_field else 'bereich'

    status_options = _extract_option_values(status_field)
    area_options = _extract_option_values(area_field)
    status_color_map = _build_option_color_map(status_field)
    area_color_map = _build_option_color_map(area_field)
    status_default_color = 'secondary'
    area_default_color = 'primary' if (area_field and area_field.field_type == 'multi_select') else 'secondary'
    entry_filter_meta = {}

    for entry in entries:
        custom = entry.get_custom_data()
        row_status = str(custom.get(status_field_key) or entry.status or '').strip()
        if row_status and row_status != '-' and row_status not in status_options:
            status_options.append(row_status)

        raw_area = custom.get(area_field_key)
        row_areas = _normalize_area_values(raw_area, area_field)
        for area_val in row_areas:
            if area_val != '-' and area_val not in area_options:
                area_options.append(area_val)

        row_name = str(
            custom.get('project_name')
            or custom.get('auftrittsname_projektname')
            or custom.get('artist_name')
            or custom.get('name')
            or entry.name
            or ''
        ).strip()

        artist_img = ''
        if artist_image_field:
            artist_img = _extract_first_image_url(custom.get(artist_image_field.field_key))
        if not artist_img:
            for img_f in image_fields:
                artist_img = _extract_first_image_url(custom.get(img_f.field_key))
                if artist_img:
                    break

        soundcloud_url = _extract_soundcloud_url(fields, custom)

        status_color = (
            status_color_map.get(row_status, status_default_color)
            if row_status and row_status != '-'
            else status_default_color
        )
        area_badges = [
            {'name': area_val, 'color': area_color_map.get(area_val, area_default_color)}
            for area_val in row_areas
        ]

        entry_filter_meta[entry.id] = {
            'status': row_status,
            'status_color': status_color,
            'areas': row_areas,
            'area_badges': area_badges,
            'name': row_name,
            'artist_image': artist_img,
            'soundcloud_url': soundcloud_url,
        }

    return status_field_key, area_field_key, status_options, area_options, entry_filter_meta


def _build_dynamic_filters_and_sorts(fields, entries):
    """Erstellt dynamische Filter (alle badge_select/multi_select-Felder) und Sortier-Optionen für beliebige Listen."""
    dynamic_filters = []
    dynamic_sorts = []
    non_sortable_types = ('action_accept', 'form_link', 'image_upload', 'file_upload')

    entry_custom_list = [e.get_custom_data() for e in entries]

    for f in fields:
        if f.field_type == 'action_accept':
            continue

        if f.field_type in ('badge_select', 'multi_select'):
            opts = _extract_option_values(f)
            for custom in entry_custom_list:
                raw_val = custom.get(f.field_key)
                for val in _normalize_area_values(raw_val, f):
                    if val and val != '-' and val not in opts:
                        opts.append(val)
            if opts:
                dynamic_filters.append({
                    'field_key': f.field_key,
                    'label': f.label,
                    'options': opts,
                })

        if f.field_type not in non_sortable_types:
            dynamic_sorts.append({
                'field_key': f.field_key,
                'label': f.label,
                'is_numeric': f.field_type in ('currency', 'counter', 'number', 'formula'),
            })

    return dynamic_filters, dynamic_sorts


@booking_personal_bp.route('/')
@booking_personal_bp.route('/event/<int:event_id>')
@booking_personal_bp.route('/event/<int:event_id>/stage/<int:stage_id>')
def index(event_id=None, stage_id=None):
    """Hauptansicht mit Event-Reitern, optionaler Stage-Ansicht und interaktiver Datentabelle."""
    ensure_default_template(db.session, current_user.id)

    events = BookingPersonalEvent.query.filter_by(is_active=True).order_by(
        BookingPersonalEvent.created_at.desc()
    ).all()

    current_event = None
    if event_id:
        current_event = BookingPersonalEvent.query.get(event_id)
    if not current_event and events:
        current_event = events[0]

    templates = BookingPersonalTemplate.query.order_by(
        BookingPersonalTemplate.is_system_default.desc(),
        BookingPersonalTemplate.name.asc()
    ).all()

    mailboxes = Mailbox.query.filter_by(is_active=True).order_by(Mailbox.name.asc()).all()

    # Felder, Stages und Einträge des aktuellen Events
    fields = []
    entries = []
    stages = []
    current_stage = None
    if current_event:
        _cleanup_legacy_netto_field(current_event)
        fields = current_event.fields
        all_entries = current_event.entries
        for entry in all_entries:
            entry.compute_formula_values(fields)
        stages = _ensure_stages_for_event(current_event)
        area_field = _find_area_field(fields)
        if stages and area_field:
            expected_opts = [{'value': s.name, 'color': s.color or 'primary'} for s in stages]
            if area_field.get_options() != expected_opts:
                area_field.set_options(expected_opts)
                db.session.commit()

        req_stage_id = stage_id or request.args.get('stage', type=int)
        if req_stage_id:
            current_stage = next((s for s in stages if s.id == req_stage_id), None)
            if current_stage is None:
                abort(404)
    else:
        all_entries = []

    status_field_key, area_field_key, status_options, area_options, entry_filter_meta = (
        _build_index_filter_metadata(fields, all_entries)
    )

    if current_stage:
        target_name = current_stage.name.strip().lower()
        entries = [
            e for e in all_entries
            if any(a.strip().lower() == target_name for a in entry_filter_meta.get(e.id, {}).get('areas', []))
        ]
    else:
        entries = all_entries

    budget_summary = _compute_budget_summary(current_event)
    dynamic_filters, dynamic_sorts = _build_dynamic_filters_and_sorts(fields, entries)

    return render_template(
        'booking_personal/index.html',
        events=events,
        current_event=current_event,
        stages=stages,
        current_stage=current_stage,
        budget_summary=budget_summary,
        fields=fields,
        entries=entries,
        templates=templates,
        mailboxes=mailboxes,
        status_field_key=status_field_key,
        area_field_key=area_field_key,
        status_options=status_options,
        area_options=area_options,
        entry_filter_meta=entry_filter_meta,
        dynamic_filters=dynamic_filters,
        dynamic_sorts=dynamic_sorts,
    )


@booking_personal_bp.route('/event/<int:event_id>/act/<int:entry_id>')
def act_detail(event_id, entry_id):
    """Detailansicht eines Acts / Künstlers als strukturierte Profilseite."""
    current_event = BookingPersonalEvent.query.get_or_404(event_id)
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    if entry.event_id != current_event.id:
        abort(404)

    events = BookingPersonalEvent.query.filter_by(is_active=True).order_by(
        BookingPersonalEvent.created_at.desc()
    ).all()

    entry.compute_formula_values(current_event.fields)
    custom_data = entry.get_custom_data()
    templates = BookingPersonalTemplate.query.order_by(
        BookingPersonalTemplate.is_system_default.desc(),
        BookingPersonalTemplate.name.asc()
    ).all()
    mailboxes = Mailbox.query.filter_by(is_active=True).order_by(Mailbox.name.asc()).all()

    # Felder dynamisch nach Kategorie gruppieren (für Standard- und Custom-Vorlagen)
    from app.utils.booking_personal_presets import infer_category
    categories = {}
    for f in current_event.fields:
        cat = f.category or infer_category(f.field_key)
        if cat not in categories:
            categories[cat] = []
        categories[cat].append(f)

    file_names = {
        bf.file_path: bf.file_name
        for bf in BookingPersonalFile.query.filter_by(entry_id=entry.id).all()
        if bf.file_path and bf.file_name
    }

    soundcloud_url = _extract_soundcloud_url(current_event.fields, custom_data)
    artist_image_url = ''
    image_fields = [f for f in current_event.fields if f.field_type == 'image_upload']
    artist_img_f = next(
        (f for f in image_fields if f.field_key in ('artist_image', 'kuenstlerbild') or 'künstlerbild' in (f.label or '').lower()),
        None
    )
    if artist_img_f:
        artist_image_url = _extract_first_image_url(custom_data.get(artist_img_f.field_key))
    if not artist_image_url:
        for img_f in image_fields:
            artist_image_url = _extract_first_image_url(custom_data.get(img_f.field_key))
            if artist_image_url:
                break

    artist_mail_addresses = []
    for candidate in (
        entry.email,
        custom_data.get('mail'),
        custom_data.get('email'),
    ):
        if candidate and isinstance(candidate, str):
            val_c = candidate.strip().lower()
            if '@' in val_c and val_c not in artist_mail_addresses:
                artist_mail_addresses.append(val_c)
    for f in current_event.fields:
        if 'mail' in (f.field_key or '').lower() or 'mail' in (f.label or '').lower():
            raw_m = custom_data.get(f.field_key)
            if raw_m and isinstance(raw_m, str):
                val_m = raw_m.strip().lower()
                if '@' in val_m and val_m not in artist_mail_addresses:
                    artist_mail_addresses.append(val_m)

    artist_mails = []
    if artist_mail_addresses:
        from sqlalchemy import or_
        from app.models.email import EmailMessage
        q = EmailMessage.query.filter(
            EmailMessage.is_deleted_imap.is_(False),
            EmailMessage.folder != 'Trash',
        )
        if current_event.mailbox_id:
            q = q.filter(EmailMessage.mailbox_id == current_event.mailbox_id)
        else:
            q = q.filter(EmailMessage.mailbox_id.is_(None))
        addr_filters = []
        for addr in artist_mail_addresses:
            pat = f'%{addr}%'
            addr_filters.append(EmailMessage.sender.ilike(pat))
            addr_filters.append(EmailMessage.recipients.ilike(pat))
            addr_filters.append(EmailMessage.cc.ilike(pat))
        q = q.filter(or_(*addr_filters)).order_by(
            db.func.coalesce(EmailMessage.received_at, EmailMessage.sent_at, EmailMessage.created_at).desc()
        ).limit(50)
        artist_mails = q.all()

    _, file_meta = _build_bp_file_meta_map(entry)
    file_eurooffice_urls = {
        path: meta['eurooffice_url']
        for path, meta in file_meta.items()
        if meta.get('eurooffice_url')
    }

    return render_template(
        'booking_personal/act_detail.html',
        events=events,
        current_event=current_event,
        entry=entry,
        fields=current_event.fields,
        custom_data=custom_data,
        templates=templates,
        mailboxes=mailboxes,
        categories=categories,
        file_names=file_names,
        file_eurooffice_urls=file_eurooffice_urls,
        soundcloud_url=soundcloud_url,
        artist_image_url=artist_image_url,
        artist_mails=artist_mails,
        artist_mail_addresses=artist_mail_addresses,
    )


@booking_personal_bp.route('/events/create', methods=['POST'])
def create_event():
    """Erstellt eine neue Veranstaltung mit optionalem Template."""
    name = request.form.get('name', '').strip()
    if not name:
        flash('Bitte einen Namen für die Veranstaltung eingeben.', 'warning')
        return redirect(url_for('booking_personal.index'))

    template_id = request.form.get('template_id')
    raw_budget = request.form.get('total_budget', '').strip()
    total_budget = None
    if raw_budget:
        try:
            parsed_budget = float(raw_budget.replace('€', '').replace(',', '.').strip())
            if parsed_budget >= 0:
                total_budget = round(parsed_budget, 2)
        except (ValueError, TypeError):
            total_budget = None

    event = BookingPersonalEvent(
        name=name,
        total_budget=total_budget,
        created_by=current_user.id
    )
    db.session.add(event)
    db.session.flush()

    # Template anwenden
    fields_def = FESTIVAL_STANDARD_FIELDS
    if template_id:
        try:
            tmpl = BookingPersonalTemplate.query.get(int(template_id))
            if tmpl:
                fields_def = tmpl.get_fields() or FESTIVAL_STANDARD_FIELDS
        except Exception:
            pass

    apply_template_to_event(event, fields_def, db.session)
    db.session.commit()

    flash(f'Veranstaltung „{event.name}“ erfolgreich angelegt.', 'success')
    return redirect(url_for('booking_personal.index', event_id=event.id))


@booking_personal_bp.route('/event/<int:event_id>/settings')
def event_settings(event_id):
    """Dedizierte Einstellungsseite für ein Event im modernen Pill-Style."""
    events = BookingPersonalEvent.query.filter_by(is_active=True).order_by(
        BookingPersonalEvent.created_at.desc()
    ).all()
    current_event = BookingPersonalEvent.query.get_or_404(event_id)
    fields = current_event.fields
    mailboxes = Mailbox.query.filter_by(is_active=True).order_by(Mailbox.name.asc()).all()
    templates = BookingPersonalTemplate.query.order_by(
        BookingPersonalTemplate.is_system_default.desc(),
        BookingPersonalTemplate.name.asc()
    ).all()

    active_tab = request.args.get('tab', 'columns')

    return render_template(
        'booking_personal/settings.html',
        events=events,
        current_event=current_event,
        fields=fields,
        mailboxes=mailboxes,
        templates=templates,
        active_tab=active_tab,
    )


@booking_personal_bp.route('/events/<int:event_id>/settings', methods=['POST'])
def update_event_settings(event_id):
    """Aktualisiert allgemeine Einstellungen und E-Mail-Vorlagen eines Events (DE und EN)."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    active_tab = request.form.get('active_tab', 'emails')

    name = (request.form.get('event_name') or request.form.get('name') or '').strip()
    if name:
        event.name = name

    if 'total_budget' in request.form:
        raw_budget = request.form.get('total_budget', '').strip()
        if not raw_budget:
            event.total_budget = None
        else:
            try:
                parsed_budget = float(raw_budget.replace('€', '').replace(',', '.').strip())
                if parsed_budget >= 0:
                    event.total_budget = round(parsed_budget, 2)
            except (ValueError, TypeError):
                pass

    mailbox_id = request.form.get('mailbox_id')
    if mailbox_id and mailbox_id.isdigit():
        event.mailbox_id = int(mailbox_id)
    else:
        event.mailbox_id = None

    # E-Mail-Vorlagen (Deutsch)
    event.accept_template_subject = request.form.get('accept_template_subject', event.accept_template_subject)
    event.accept_template_body = request.form.get('accept_template_body', event.accept_template_body)
    event.reject_template_subject = request.form.get('reject_template_subject', event.reject_template_subject)
    event.reject_template_body = request.form.get('reject_template_body', event.reject_template_body)
    event.invite_template_subject = request.form.get('invite_template_subject', event.invite_template_subject)
    event.invite_template_body = request.form.get('invite_template_body', event.invite_template_body)

    # E-Mail-Vorlagen (Englisch)
    event.accept_template_subject_en = request.form.get('accept_template_subject_en', event.accept_template_subject_en)
    event.accept_template_body_en = request.form.get('accept_template_body_en', event.accept_template_body_en)
    event.reject_template_subject_en = request.form.get('reject_template_subject_en', event.reject_template_subject_en)
    event.reject_template_body_en = request.form.get('reject_template_body_en', event.reject_template_body_en)
    event.invite_template_subject_en = request.form.get('invite_template_subject_en', event.invite_template_subject_en)
    event.invite_template_body_en = request.form.get('invite_template_body_en', event.invite_template_body_en)

    db.session.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify({'success': True, 'message': 'Einstellungen gespeichert'})
    flash('Einstellungen erfolgreich gespeichert.', 'success')
    return redirect(url_for('booking_personal.event_settings', event_id=event.id, tab=active_tab))


@booking_personal_bp.route('/events/<int:event_id>/design', methods=['POST'])
def update_event_design(event_id):
    """Speichert Veranstaltungs-Banner und anpassbare Texte für öffentliche Seiten."""
    event = BookingPersonalEvent.query.get_or_404(event_id)

    # Banner-Upload
    if 'header_image' in request.files:
        file_item = request.files['header_image']
        if file_item and file_item.filename and ('.' in file_item.filename and file_item.filename.rsplit('.', 1)[1].lower() in ALLOWED_IMAGE_EXTENSIONS):
            from app.utils.upload_scanner import scan_uploaded_file
            scan_res = scan_uploaded_file(file_item, file_item.filename, strict_content_match=True, require_image=True)
            if not scan_res.clean:
                flash(scan_res.reason or 'Das hochgeladene Bild wurde aus Sicherheitsgründen abgelehnt.', 'danger')
                return redirect(url_for('booking_personal.event_settings', event_id=event.id, tab='design'))
            old_rel = event.header_image_path
            upload_dir = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'uploads'), 'booking_personal', str(event.id))
            os.makedirs(upload_dir, exist_ok=True)
            filename = secure_filename(f"header_{event.id}_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{file_item.filename}")
            save_path = os.path.join(upload_dir, filename)
            file_item.save(save_path)
            event.header_image_path = f"/uploads/booking_personal/{event.id}/{filename}"
            if old_rel and old_rel.startswith('/uploads/'):
                try:
                    old_disk = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'uploads'), old_rel.replace('/uploads/', '', 1).lstrip('/'))
                    if os.path.isfile(old_disk) and os.path.abspath(old_disk) != os.path.abspath(save_path):
                        os.remove(old_disk)
                except Exception:
                    pass

    if request.form.get('delete_header_image') == '1':
        if event.header_image_path and event.header_image_path.startswith('/uploads/'):
            try:
                old_disk = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'uploads'), event.header_image_path.replace('/uploads/', '', 1).lstrip('/'))
                if os.path.isfile(old_disk):
                    os.remove(old_disk)
            except Exception:
                pass
        event.header_image_path = None

    event.apply_intro_text = (request.form.get('apply_intro_text') or '').strip() or None
    event.apply_intro_text_en = (request.form.get('apply_intro_text_en') or '').strip() or None
    event.form_intro_text = (request.form.get('form_intro_text') or '').strip() or None
    event.form_intro_text_en = (request.form.get('form_intro_text_en') or '').strip() or None
    event.overview_intro_text = (request.form.get('overview_intro_text') or '').strip() or None
    event.overview_intro_text_en = (request.form.get('overview_intro_text_en') or '').strip() or None

    db.session.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify({'success': True, 'message': 'Gespeichert'})
    flash('Formular-Texte und Veranstaltungs-Bild erfolgreich aktualisiert.', 'success')
    return redirect(url_for('booking_personal.event_settings', event_id=event.id, tab='design'))



@booking_personal_bp.route('/archive')
def archive_view():
    """Zeigt archivierte Veranstaltungen (is_active=False) zur Einsicht oder Wiederherstellung."""
    events = BookingPersonalEvent.query.filter_by(is_active=True).order_by(
        BookingPersonalEvent.created_at.desc()
    ).all()
    archived_events = BookingPersonalEvent.query.filter_by(is_active=False).order_by(
        BookingPersonalEvent.updated_at.desc(),
        BookingPersonalEvent.created_at.desc(),
    ).all()
    return render_template(
        'booking_personal/archive.html',
        events=events,
        archived_events=archived_events,
        current_event=None,
    )


@booking_personal_bp.route('/events/<int:event_id>/archive', methods=['POST'])
def archive_event(event_id):
    """Archiviert eine Veranstaltung (is_active=False), alle Daten bleiben erhalten."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    event.is_active = False
    db.session.commit()
    flash(f'Veranstaltung „{event.name}“ wurde ins Archiv verschoben.', 'info')
    return redirect(url_for('booking_personal.index'))


@booking_personal_bp.route('/events/<int:event_id>/unarchive', methods=['POST'])
def unarchive_event(event_id):
    """Stellt eine archivierte Veranstaltung wieder her (is_active=True)."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    event.is_active = True
    db.session.commit()
    flash(f'Veranstaltung „{event.name}“ wurde wiederhergestellt.', 'success')
    return redirect(url_for('booking_personal.index', event_id=event.id))


@booking_personal_bp.route('/events/<int:event_id>/delete', methods=['POST'])
def delete_event(event_id):
    """Löscht eine Veranstaltung samt aller Einträge."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    name = event.name
    db.session.delete(event)
    db.session.commit()
    flash(f'Veranstaltung „{name}“ wurde gelöscht.', 'info')
    return redirect(url_for('booking_personal.index'))


# -------------------------------------------------------------
# REST API für Datentabelle & Inline-Editing
# -------------------------------------------------------------

@booking_personal_bp.route('/api/entry/<int:entry_id>/cell', methods=['POST'])
def api_save_cell(entry_id):
    """Speichert den Wert einer einzelnen Zelle direkt (Inline-Editing)."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    data = request.get_json() or {}

    field_key = data.get('field_key')
    value = data.get('value')

    if not field_key:
        return jsonify({'success': False, 'error': 'field_key fehlt'}), 400

    field_obj = next((f for f in entry.event.fields if f.field_key == field_key), None)
    if field_obj and field_obj.field_type == 'currency':
        value = BookingPersonalEntry.format_currency_value(value)

    entry.set_value(field_key, value)
    entry.compute_formula_values(entry.event.fields)
    db.session.commit()

    return jsonify({
        'success': True,
        'entry': entry.to_dict(),
        'updated_custom_data': entry.get_custom_data()
    })


@booking_personal_bp.route('/api/event/<int:event_id>/entry', methods=['POST'])
def api_create_entry(event_id):
    """Fügt einen neuen Act/Eintrag zur Tabelle hinzu."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}

    name = data.get('name') or 'Neuer Act'
    max_order = db.session.query(db.func.max(BookingPersonalEntry.order_index)).filter_by(event_id=event_id).scalar() or 0

    entry = BookingPersonalEntry(
        event_id=event.id,
        name=name,
        order_index=max_order + 1,
        status='Angefragt'
    )
    # Initiale Standard-Werte setzen
    entry.set_value('project_name', name)
    entry.set_value('status_booking', 'Angefragt')
    entry.set_value('gage', '€0.00')

    if data.get('gage') not in (None, ''):
        try:
            gage_num = float(str(data.get('gage')).replace('€', '').replace(',', '.').strip() or 0)
            entry.set_value('gage', f'€{gage_num:.2f}')
        except (ValueError, TypeError):
            pass
    if data.get('steuersatz'):
        entry.set_value('steuersatz', str(data.get('steuersatz')).strip())

    # Optional: Stage/Bereich direkt vorbelegen (z. B. beim Anlegen aus einer Stage-Ansicht)
    req_stage_id = data.get('stage_id')
    req_stage_name = (data.get('stage_name') or '').strip()
    if req_stage_id or req_stage_name:
        area_field = _find_area_field(event.fields)
        if area_field:
            target_stage_name = req_stage_name
            if req_stage_id and not target_stage_name:
                st = BookingPersonalStage.query.filter_by(id=int(req_stage_id), event_id=event.id).first()
                if st:
                    target_stage_name = st.name
            if target_stage_name:
                if area_field.field_type == 'multi_select':
                    entry.set_value(area_field.field_key, [target_stage_name])
                else:
                    entry.set_value(area_field.field_key, target_stage_name)

    entry.compute_formula_values(event.fields)

    db.session.add(entry)
    db.session.commit()

    return jsonify({
        'success': True,
        'entry': entry.to_dict()
    })


@booking_personal_bp.route('/api/event/<int:event_id>/budget', methods=['POST'])
def api_update_event_budget(event_id):
    """Aktualisiert das Gesamtbudget eines Events."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    raw_val = data.get('total_budget')

    if raw_val in (None, ''):
        event.total_budget = None
    else:
        try:
            cleaned = str(raw_val).replace('€', '').replace(' ', '').replace(',', '.').strip()
            budget = float(cleaned)
            if budget < 0:
                return jsonify({'success': False, 'error': 'Das Gesamtbudget darf nicht negativ sein.'}), 400
            event.total_budget = round(budget, 2)
        except (ValueError, TypeError):
            return jsonify({'success': False, 'error': 'Ungültiger Budget-Betrag.'}), 400

    db.session.commit()
    return jsonify({
        'success': True,
        'total_budget': event.total_budget,
    })


@booking_personal_bp.route('/api/entry/<int:entry_id>/delete', methods=['POST'])
def api_delete_entry(entry_id):
    """Löscht einen Eintrag aus der Tabelle."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    db.session.delete(entry)
    db.session.commit()
    return jsonify({'success': True})


_BOOKING_IMAGE_EXTS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
_BOOKING_ALLOWED_EXTS = _BOOKING_IMAGE_EXTS | {'pdf', 'doc', 'docx', 'txt', 'zip', 'xlsx', 'xls', 'csv'}


@booking_personal_bp.route('/api/entry/<int:entry_id>/upload', methods=['POST'])
def api_upload_entry_file(entry_id):
    """Ermöglicht Admins den direkten Datei- oder Bild-Upload für ein Act-Feld."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    field_key = (request.form.get('field_key') or '').strip()
    if not field_key:
        return jsonify({'success': False, 'error': 'field_key fehlt'}), 400

    files = request.files.getlist('files') or request.files.getlist('file')
    if not files:
        return jsonify({'success': False, 'error': 'Keine Datei ausgewählt.'}), 400

    upload_dir = os.path.join(
        current_app.config.get('UPLOAD_FOLDER', 'uploads'),
        'booking_personal',
        str(entry.event_id),
    )
    os.makedirs(upload_dir, exist_ok=True)

    custom_data = entry.get_custom_data()
    uploaded_paths = custom_data.get(field_key, [])
    if not isinstance(uploaded_paths, list):
        uploaded_paths = [uploaded_paths] if uploaded_paths and uploaded_paths != '-' else []

    from app.utils.upload_scanner import scan_uploaded_file
    added_count = 0
    for file_item in files:
        if not file_item or not file_item.filename or '.' not in file_item.filename:
            continue
        ext = file_item.filename.rsplit('.', 1)[1].lower()
        if ext not in _BOOKING_ALLOWED_EXTS:
            continue
        scan_res = scan_uploaded_file(
            file_item,
            file_item.filename,
            strict_content_match=True,
            require_image=(ext in _BOOKING_IMAGE_EXTS),
        )
        if not scan_res.clean:
            return jsonify({'success': False, 'error': scan_res.reason or 'Datei wurde aus Sicherheitsgründen abgelehnt.'}), 400
        filename = secure_filename(
            f"{entry.id}_{field_key}_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{file_item.filename}"
        )
        save_path = os.path.join(upload_dir, filename)
        file_item.save(save_path)
        rel_url = f"/uploads/booking_personal/{entry.event_id}/{filename}"
        uploaded_paths.append(rel_url)

        db_file = BookingPersonalFile(
            entry_id=entry.id,
            field_key=field_key,
            file_path=rel_url,
            file_name=file_item.filename,
            is_image=(ext in _BOOKING_IMAGE_EXTS),
            mime_type=file_item.mimetype,
        )
        db.session.add(db_file)
        added_count += 1

    if added_count == 0:
        return jsonify({'success': False, 'error': 'Dateityp nicht erlaubt oder ungültige Datei.'}), 400

    custom_data[field_key] = uploaded_paths
    entry.set_custom_data(custom_data)
    db.session.commit()

    return jsonify({'success': True, 'paths': uploaded_paths})


@booking_personal_bp.route('/api/entry/<int:entry_id>/file-delete', methods=['POST'])
def api_delete_entry_file(entry_id):
    """Entfernt eine hochgeladene Datei / ein Bild aus einem Act-Feld."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    data = request.get_json() or {}
    field_key = (data.get('field_key') or '').strip()
    file_path = (data.get('file_path') or '').strip()
    if not field_key or not file_path:
        return jsonify({'success': False, 'error': 'Parameter fehlen.'}), 400

    custom_data = entry.get_custom_data()
    cur_vals = custom_data.get(field_key, [])
    if not isinstance(cur_vals, list):
        cur_vals = [cur_vals] if cur_vals else []

    new_vals = [p for p in cur_vals if p != file_path]
    custom_data[field_key] = new_vals
    entry.set_custom_data(custom_data)

    BookingPersonalFile.query.filter_by(
        entry_id=entry.id, field_key=field_key, file_path=file_path
    ).delete()
    db.session.commit()

    return jsonify({'success': True, 'paths': new_vals})


@booking_personal_bp.route('/api/entry/<int:entry_id>', methods=['GET'])
def api_get_entry(entry_id):
    """Liefert die kompletten Details eines Eintrags für das Detail-Modal."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    entry.compute_formula_values(entry.event.fields)
    file_names, file_meta = _build_bp_file_meta_map(entry)
    return jsonify({
        'success': True,
        'entry': entry.to_dict(),
        'fields': [f.to_dict() for f in entry.event.fields],
        'file_names': file_names,
        'file_meta': file_meta,
    })


@booking_personal_bp.route('/api/entry/<int:entry_id>/update-all', methods=['POST'])
def api_update_entry_all(entry_id):
    """Aktualisiert alle Felder eines Eintrags aus dem Detail-Modal."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    data = request.get_json() or {}

    fields_by_key = {f.field_key: f for f in entry.event.fields}
    for k, v in data.items():
        field_obj = fields_by_key.get(k)
        if field_obj and field_obj.field_type == 'currency':
            v = BookingPersonalEntry.format_currency_value(v)
        entry.set_value(k, v)

    entry.compute_formula_values(entry.event.fields)
    db.session.commit()

    return jsonify({
        'success': True,
        'entry': entry.to_dict()
    })


# -------------------------------------------------------------
# Custom Fields & Templates
# -------------------------------------------------------------

@booking_personal_bp.route('/api/event/<int:event_id>/field/add', methods=['POST'])
def api_add_field(event_id):
    """Fügt einer Veranstaltung eine neue Spalte / Custom Field hinzu."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}

    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'success': False, 'error': 'Bitte einen Spaltennamen angeben.'}), 400

    field_type = data.get('field_type') or 'text'
    # Generiere eindeutigen field_key
    import re
    base_key = re.sub(r'[^a-z0-9_]', '', label.lower().replace(' ', '_').replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss'))
    if not base_key:
        base_key = 'custom_col'

    existing_keys = {f.field_key for f in event.fields}
    field_key = base_key
    counter = 1
    while field_key in existing_keys:
        field_key = f"{base_key}_{counter}"
        counter += 1

    max_order = db.session.query(db.func.max(BookingPersonalField.field_order)).filter_by(event_id=event_id).scalar() or 0

    from app.utils.booking_personal_presets import infer_category
    category = data.get('category') or infer_category(field_key)

    raw_width = data.get('width')
    calc_width = int(raw_width) if raw_width and int(raw_width) > 0 else auto_column_width(field_type, label)

    field = BookingPersonalField(
        event_id=event.id,
        field_key=field_key,
        label=label,
        label_en=data.get('label_en') or label,
        field_type=field_type,
        category=category,
        field_order=max_order + 1,
        width=calc_width,
        is_required=bool(data.get('is_required', False)),
        is_external=bool(data.get('is_external', False)),
        is_internal=bool(data.get('is_internal', True)),
        visible_in_overview=bool(data.get('visible_in_overview', True)),
        formula_definition=data.get('formula_definition') or '',
        help_text=data.get('help_text') or '',
    )
    if data.get('options'):
        field.set_options(data.get('options'))

    db.session.add(field)
    db.session.commit()

    return jsonify({
        'success': True,
        'field': field.to_dict(),
        'fields': [f.to_dict() for f in event.fields]
    })


@booking_personal_bp.route('/api/field/<int:field_id>/update', methods=['POST'])
def api_update_field(field_id):
    """Aktualisiert die Einstellungen einer Spalte."""
    field = BookingPersonalField.query.get_or_404(field_id)
    data = request.get_json() or {}

    if 'label' in data and data['label'].strip():
        field.label = data['label'].strip()
    if 'label_en' in data:
        field.label_en = data['label_en'].strip() or field.label
    if 'category' in data and data['category'].strip():
        field.category = data['category'].strip()
    if 'field_type' in data:
        field.field_type = data['field_type']
    if 'width' in data:
        raw_width = data.get('width')
        if raw_width and int(raw_width) > 0:
            field.width = max(60, min(600, int(raw_width)))
        else:
            field.width = auto_column_width(field.field_type, field.label)
    if 'is_required' in data:
        field.is_required = bool(data['is_required'])
    if 'is_external' in data:
        field.is_external = bool(data['is_external'])
    if 'is_internal' in data:
        field.is_internal = bool(data['is_internal'])
    if 'visible_in_overview' in data:
        field.visible_in_overview = bool(data['visible_in_overview'])
    if 'formula_definition' in data:
        field.formula_definition = data['formula_definition'] or ''
    if 'help_text' in data:
        field.help_text = data['help_text'] or ''
    if 'options' in data:
        field.set_options(data['options'])
        area_field = _find_area_field(field.event.fields)
        if area_field and area_field.id == field.id and field.event.stages:
            opt_colors = {
                str(opt.get('value') or '').strip().lower(): (opt.get('color') or 'primary').strip() or 'primary'
                for opt in field.get_options()
                if isinstance(opt, dict) and str(opt.get('value') or '').strip()
            }
            for st in field.event.stages:
                key = st.name.strip().lower()
                if key in opt_colors:
                    st.color = opt_colors[key]

    db.session.commit()

    return jsonify({
        'success': True,
        'field': field.to_dict()
    })


@booking_personal_bp.route('/api/field/<int:field_id>/delete', methods=['POST'])
def api_delete_field(field_id):
    """Löscht eine Spalte aus einer Veranstaltung."""
    field = BookingPersonalField.query.get_or_404(field_id)
    event = field.event
    db.session.delete(field)
    db.session.commit()

    return jsonify({
        'success': True,
        'fields': [f.to_dict() for f in event.fields]
    })


@booking_personal_bp.route('/api/event/<int:event_id>/fields/reorder', methods=['POST'])
def api_reorder_fields(event_id):
    """Sortiert die Spalten einer Veranstaltung anhand einer übergebenen ID-Reihenfolge."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    order_ids = data.get('order', [])

    field_map = {f.id: f for f in event.fields}
    for idx, fid in enumerate(order_ids):
        if fid in field_map:
            field_map[fid].field_order = idx

    db.session.commit()

    return jsonify({
        'success': True,
        'fields': [f.to_dict() for f in event.fields]
    })


@booking_personal_bp.route('/api/templates', methods=['GET'])
def api_list_templates():
    """Gibt alle gespeicherten Vorlagen zurück."""
    templates = BookingPersonalTemplate.query.order_by(
        BookingPersonalTemplate.is_system_default.desc(),
        BookingPersonalTemplate.name.asc()
    ).all()
    return jsonify({
        'success': True,
        'templates': [t.to_dict() for t in templates]
    })


@booking_personal_bp.route('/api/template/<int:template_id>/delete', methods=['POST'])
def api_delete_template(template_id):
    """Löscht eine benutzerdefinierte Vorlage."""
    template = BookingPersonalTemplate.query.get_or_404(template_id)
    if template.is_system_default:
        return jsonify({'success': False, 'error': 'Standard-Systemvorlagen können nicht gelöscht werden.'}), 400

    db.session.delete(template)
    db.session.commit()

    return jsonify({'success': True})


@booking_personal_bp.route('/api/event/<int:event_id>/fields', methods=['POST'])
def api_save_fields(event_id):
    """Speichert Konfiguration, Sortierung und Eigenschaften der Spalten."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    fields_list = data.get('fields', [])

    # Aktualisiere oder erstelle Felder
    existing_by_key = {f.field_key: f for f in event.fields}
    keep_keys = set()

    for idx, f_data in enumerate(fields_list):
        f_key = f_data.get('field_key') or f'col_{idx}_{int(datetime.utcnow().timestamp())}'
        keep_keys.add(f_key)

        field = existing_by_key.get(f_key)
        if not field:
            field = BookingPersonalField(event_id=event.id, field_key=f_key)
            db.session.add(field)

        field.label = f_data.get('label') or 'Spalte'
        field.label_en = f_data.get('label_en') or field.label
        field.field_type = f_data.get('field_type') or 'text'
        field.field_order = idx
        field.width = int(f_data.get('width', 160))
        field.is_required = bool(f_data.get('is_required', False))
        field.is_external = bool(f_data.get('is_external', False))
        field.is_internal = bool(f_data.get('is_internal', True))
        field.visible_in_overview = bool(f_data.get('visible_in_overview', True))
        field.formula_definition = f_data.get('formula_definition') or ''
        field.help_text = f_data.get('help_text') or ''

        if f_data.get('options'):
            field.set_options(f_data.get('options'))
        else:
            field.options_json = None

    # Entferne nicht mehr vorhandene Spalten
    for f_key, existing_f in existing_by_key.items():
        if f_key not in keep_keys:
            db.session.delete(existing_f)

    db.session.commit()

    return jsonify({
        'success': True,
        'fields': [f.to_dict() for f in event.fields]
    })


@booking_personal_bp.route('/api/event/<int:event_id>/save-template', methods=['POST'])
def api_save_template(event_id):
    """Speichert das Spalten-Set des Events als neues Template ab."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    name = (data.get('name') or '').strip()

    if not name:
        return jsonify({'success': False, 'error': 'Bitte einen Namen für die Vorlage angeben.'}), 400

    existing = BookingPersonalTemplate.query.filter_by(name=name).first()
    if existing and existing.is_system_default:
        return jsonify({'success': False, 'error': 'Standard-Systemvorlagen können nicht überschrieben werden.'}), 400

    template = existing or BookingPersonalTemplate(name=name, created_by=current_user.id)
    template.description = data.get('description', '')
    template.set_fields([f.to_dict() for f in event.fields])

    db.session.add(template)
    db.session.commit()

    return jsonify({
        'success': True,
        'template': template.to_dict()
    })


@booking_personal_bp.route('/api/event/<int:event_id>/load-template', methods=['POST'])
def api_load_template(event_id):
    """Wendet ein gespeichertes Template auf das Event an."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    template_id = data.get('template_id')

    template = BookingPersonalTemplate.query.get_or_404(template_id)
    fields_def = template.get_fields()
    if not fields_def:
        return jsonify({'success': False, 'error': 'Vorlage enthält keine Felder.'}), 400

    apply_template_to_event(event, fields_def, db.session)
    db.session.commit()

    return jsonify({
        'success': True,
        'fields': [f.to_dict() for f in event.fields]
    })


# -------------------------------------------------------------
# E-Mail Workflows (Zusage, Absage, Einladung)
# -------------------------------------------------------------

@booking_personal_bp.route('/api/entry/<int:entry_id>/mail-preview', methods=['POST'])
def api_mail_preview(entry_id):
    """Erzeugt eine vorausgefüllte Vorschau für Zusage, Absage oder Einladung."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    event = entry.event
    data = request.get_json() or {}
    mail_type = data.get('type', 'accept')  # accept, reject, invite

    placeholders = get_available_placeholders(event, entry)

    mail_lang = (data.get('lang') or 'de').lower()
    if mail_type == 'reject':
        if mail_lang == 'en':
            subject_tmpl = event.reject_template_subject_en or event.reject_template_subject
            body_tmpl = event.reject_template_body_en or event.reject_template_body
        else:
            subject_tmpl = event.reject_template_subject
            body_tmpl = event.reject_template_body
    elif mail_type == 'invite':
        if mail_lang == 'en':
            subject_tmpl = event.invite_template_subject_en or event.invite_template_subject
            body_tmpl = event.invite_template_body_en or event.invite_template_body
        else:
            subject_tmpl = event.invite_template_subject
            body_tmpl = event.invite_template_body
    else:
        if mail_lang == 'en':
            subject_tmpl = event.accept_template_subject_en or event.accept_template_subject
            body_tmpl = event.accept_template_body_en or event.accept_template_body
        else:
            subject_tmpl = event.accept_template_subject
            body_tmpl = event.accept_template_body

    subject = render_template_string(subject_tmpl, placeholders)
    body = render_template_string(body_tmpl, placeholders)
    recipient = entry.email or entry.get_value('mail') or ''

    return jsonify({
        'success': True,
        'type': mail_type,
        'lang': mail_lang,
        'recipient': recipient,
        'subject': subject,
        'body': body,
        'placeholders': placeholders,
        'mailbox_name': event.mailbox.display_name if event.mailbox else 'Standard-Portalabsender'
    })


@booking_personal_bp.route('/api/entry/<int:entry_id>/mail-send', methods=['POST'])
def api_mail_send(entry_id):
    """Versendet die geprüfte E-Mail an den Act/Person."""
    entry = BookingPersonalEntry.query.get_or_404(entry_id)
    event = entry.event
    data = request.get_json() or {}

    recipient = (data.get('recipient') or '').strip()
    subject = (data.get('subject') or '').strip()
    body = data.get('body') or ''
    mail_type = data.get('type', 'accept')

    if not recipient or '@' not in recipient:
        return jsonify({'success': False, 'error': 'Ungültige Empfängeradresse.'}), 400
    if not subject:
        return jsonify({'success': False, 'error': 'Betreff darf nicht leer sein.'}), 400

    try:
        send_booking_personal_mail(event, entry, recipient, subject, body)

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

        return jsonify({
            'success': True,
            'message': 'E-Mail wurde erfolgreich versendet!',
            'entry': entry.to_dict()
        })
    except Exception as e:
        current_app.logger.exception('Fehler beim E-Mail-Versand (Booking):')
        return jsonify({'success': False, 'error': f'Fehler beim E-Mail-Versand: {str(e)}'}), 500


# -------------------------------------------------------------
# Vorlagenverwaltung (Dedizierte Seite & Vollständige Verwaltung)
# -------------------------------------------------------------

@booking_personal_bp.route('/templates')
def templates_view():
    """Dedizierte Seite zur vollständigen Vorlagenverwaltung."""
    ensure_default_template(db.session, current_user.id)

    templates = BookingPersonalTemplate.query.order_by(
        BookingPersonalTemplate.is_system_default.desc(),
        BookingPersonalTemplate.name.asc()
    ).all()

    events = BookingPersonalEvent.query.filter_by(is_active=True).order_by(
        BookingPersonalEvent.created_at.desc()
    ).all()

    template_id = request.args.get('template_id', type=int)
    selected_template = None
    if template_id:
        selected_template = BookingPersonalTemplate.query.get(template_id)
    if not selected_template and templates:
        selected_template = templates[0]

    return render_template(
        'booking_personal/templates.html',
        templates=templates,
        selected_template=selected_template,
        events=events,
        is_templates_view=True
    )


@booking_personal_bp.route('/templates/create', methods=['POST'])
def template_create():
    """Erstellt eine neue Vorlage (leer, aus Preset oder aus Event)."""
    name = request.form.get('name', '').strip()
    description = request.form.get('description', '').strip()
    source_type = request.form.get('source_type', 'standard')
    source_event_id = request.form.get('source_event_id', type=int)

    if not name:
        flash('Bitte einen Namen für die Vorlage angeben.', 'warning')
        return redirect(url_for('booking_personal.templates_view'))

    existing = BookingPersonalTemplate.query.filter_by(name=name).first()
    if existing:
        flash(f'Eine Vorlage mit dem Namen „{name}“ existiert bereits.', 'danger')
        return redirect(url_for('booking_personal.templates_view', template_id=existing.id))

    fields = []
    if source_type == 'event' and source_event_id:
        ev = BookingPersonalEvent.query.get(source_event_id)
        if ev:
            fields = [f.to_dict() for f in ev.fields]
    elif source_type == 'standard':
        default_tmpl = BookingPersonalTemplate.query.filter_by(is_system_default=True).first()
        if default_tmpl:
            fields = default_tmpl.get_fields()
        else:
            fields = FESTIVAL_STANDARD_FIELDS
    elif source_type == 'copy':
        copy_tmpl_id = request.form.get('copy_template_id', type=int)
        copy_tmpl = BookingPersonalTemplate.query.get(copy_tmpl_id)
        if copy_tmpl:
            fields = copy_tmpl.get_fields()

    new_tmpl = BookingPersonalTemplate(
        name=name,
        description=description,
        is_system_default=False,
        created_by=current_user.id
    )
    new_tmpl.set_fields(fields)
    db.session.add(new_tmpl)
    db.session.commit()

    flash(f'Vorlage „{name}“ erfolgreich mit {len(fields)} Spalten angelegt.', 'success')
    return redirect(url_for('booking_personal.templates_view', template_id=new_tmpl.id))


@booking_personal_bp.route('/templates/<int:template_id>/update', methods=['POST'])
def template_update(template_id):
    """Aktualisiert Name und Beschreibung der Vorlage."""
    template = BookingPersonalTemplate.query.get_or_404(template_id)
    if template.is_system_default:
        flash('System-Standardvorlagen können in den Grundeigenschaften nicht geändert werden.', 'warning')
        return redirect(url_for('booking_personal.templates_view', template_id=template.id))

    name = request.form.get('name', '').strip()
    description = request.form.get('description', '').strip()

    if name and name != template.name:
        existing = BookingPersonalTemplate.query.filter_by(name=name).first()
        if existing and existing.id != template.id:
            flash(f'Eine Vorlage mit dem Namen „{name}“ existiert bereits.', 'danger')
            return redirect(url_for('booking_personal.templates_view', template_id=template.id))
        template.name = name

    template.description = description
    db.session.commit()

    flash('Vorlagen-Eigenschaften erfolgreich aktualisiert.', 'success')
    return redirect(url_for('booking_personal.templates_view', template_id=template.id))


@booking_personal_bp.route('/templates/<int:template_id>/field/add', methods=['POST'])
def template_field_add(template_id):
    """Fügt ein neues Feld zur Vorlage hinzu."""
    template = BookingPersonalTemplate.query.get_or_404(template_id)
    if template.is_system_default:
        flash('System-Standardvorlagen können nicht direkt modifiziert werden. Bitte dupliziere die Vorlage.', 'warning')
        return redirect(url_for('booking_personal.templates_view', template_id=template.id))

    label = request.form.get('label', '').strip()
    label_en = request.form.get('label_en', '').strip() or label
    category = request.form.get('category', '').strip()
    field_type = request.form.get('field_type', 'text')
    field_key = request.form.get('field_key', '').strip()
    is_external = request.form.get('is_external') == '1'
    visible_in_overview = request.form.get('visible_in_overview') == '1'
    raw_width = request.form.get('width')
    width = int(raw_width) if raw_width and int(raw_width) > 0 else auto_column_width(field_type, label)
    options_raw = request.form.get('options', '').strip()
    formula_definition = request.form.get('formula_definition', '').strip() if field_type == 'formula' else ''

    if not label:
        flash('Bitte eine Feldbezeichnung angeben.', 'warning')
        return redirect(url_for('booking_personal.templates_view', template_id=template.id))

    if not field_key:
        field_key = re.sub(r'[^a-z0-9_]', '', label.lower().replace(' ', '_'))
        if not field_key:
            field_key = f'field_{secrets.token_hex(4)}'

    options = []
    if options_raw and field_type in ('badge_select', 'multi_select'):
        for line in options_raw.splitlines():
            line = line.strip()
            if line:
                parts = [p.strip() for p in line.split('|')]
                options.append({
                    'value': parts[0],
                    'color': parts[1] if len(parts) > 1 else 'secondary'
                })

    fields = template.get_fields()
    # Eindeutigen Key garantieren
    existing_keys = {f.get('field_key') for f in fields}
    base_key = field_key
    counter = 1
    while field_key in existing_keys:
        field_key = f"{base_key}_{counter}"
        counter += 1

    from app.utils.booking_personal_presets import infer_category
    cat_val = category or infer_category(field_key)

    new_field_def = {
        'field_key': field_key,
        'label': label,
        'label_en': label_en,
        'field_type': field_type,
        'category': cat_val,
        'is_external': is_external,
        'is_internal': not is_external,
        'visible_in_overview': visible_in_overview,
        'width': width,
        'options': options,
        'formula_definition': formula_definition,
        'help_text': '',
        'is_required': False,
    }
    fields.append(new_field_def)

    added_tax_field = False
    label_key_text = f"{label.lower()} {label_en.lower()} {field_key.lower()}"
    if any(w in label_key_text for w in ('fee', 'gage')) and 'steuersatz' not in existing_keys:
        steuer_preset = next((f for f in FESTIVAL_STANDARD_FIELDS if f.get('field_key') == 'steuersatz'), None)
        if steuer_preset:
            fields.append(dict(steuer_preset))
            added_tax_field = True

    template.set_fields(fields)
    db.session.commit()

    if added_tax_field:
        flash(f'Spalte „{label}“ sowie automatisch „Steuersatz“ zur Vorlage hinzugefügt.', 'success')
    else:
        flash(f'Spalte „{label}“ erfolgreich zur Vorlage hinzugefügt.', 'success')
    return redirect(url_for('booking_personal.templates_view', template_id=template.id))


@booking_personal_bp.route('/templates/<int:template_id>/field/<int:index>/delete', methods=['POST'])
def template_field_delete(template_id, index):
    """Entfernt ein Feld aus der Vorlage per Index."""
    template = BookingPersonalTemplate.query.get_or_404(template_id)
    if template.is_system_default:
        flash('System-Standardvorlagen können nicht verändert werden.', 'warning')
        return redirect(url_for('booking_personal.templates_view', template_id=template.id))

    fields = template.get_fields()
    if 0 <= index < len(fields):
        removed = fields.pop(index)
        template.set_fields(fields)
        db.session.commit()
        flash(f'Spalte „{removed.get("label", "Spalte")}“ aus Vorlage entfernt.', 'info')
    else:
        flash('Ungültiger Spalten-Index.', 'danger')

    return redirect(url_for('booking_personal.templates_view', template_id=template.id))


@booking_personal_bp.route('/templates/<int:template_id>/delete', methods=['POST'])
def template_delete(template_id):
    """Löscht eine benutzerdefinierte Vorlage."""
    template = BookingPersonalTemplate.query.get_or_404(template_id)
    if template.is_system_default:
        flash('System-Standardvorlagen können nicht gelöscht werden.', 'danger')
        return redirect(url_for('booking_personal.templates_view'))

    name = template.name
    db.session.delete(template)
    db.session.commit()

    flash(f'Vorlage „{name}“ erfolgreich gelöscht.', 'info')
    return redirect(url_for('booking_personal.templates_view'))


@booking_personal_bp.route('/templates/<int:template_id>/apply', methods=['POST'])
def template_apply(template_id):
    """Wendet die Vorlage auf eine ausgewählte Veranstaltung an."""
    template = BookingPersonalTemplate.query.get_or_404(template_id)
    event_id = request.form.get('event_id', type=int)
    if not event_id:
        flash('Bitte eine Veranstaltung auswählen.', 'warning')
        return redirect(url_for('booking_personal.templates_view', template_id=template.id))

    event = BookingPersonalEvent.query.get_or_404(event_id)
    fields_def = template.get_fields()
    if not fields_def:
        flash('Diese Vorlage enthält keine Felder.', 'warning')
        return redirect(url_for('booking_personal.templates_view', template_id=template.id))

    apply_template_to_event(event, fields_def, db.session)
    db.session.commit()

    flash(f'Vorlage „{template.name}“ erfolgreich auf „{event.name}“ angewendet!', 'success')
    return redirect(url_for('booking_personal.index', event_id=event.id))


# -------------------------------------------------------------
# CSV / Excel Export
# -------------------------------------------------------------

@booking_personal_bp.route('/event/<int:event_id>/export')
def export_csv(event_id):
    """Exportiert alle Einträge der Veranstaltung als CSV."""
    from app.utils.upload_policy import sanitize_spreadsheet_cell

    event = BookingPersonalEvent.query.get_or_404(event_id)
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';')

    # Header
    header = [sanitize_spreadsheet_cell(f.label) for f in event.fields]
    writer.writerow(header)

    # Rows
    for entry in event.entries:
        entry.compute_formula_values(event.fields)
        row = []
        for f in event.fields:
            val = entry.get_value(f.field_key, '')
            if isinstance(val, list):
                val = ', '.join([str(v) for v in val])
            row.append(sanitize_spreadsheet_cell(val) if val is not None else '')
        writer.writerow(row)

    output.seek(0)
    filename = f"{secure_filename(event.name)}_booking_export.csv"
    return Response(
        output.getvalue().encode('utf-8-sig'),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment;filename={filename}"}
    )


@booking_personal_bp.route('/event/<int:event_id>/export/xlsx')
def export_excel(event_id):
    """Exportiert alle Einträge der Veranstaltung als Excel-Datei (.xlsx)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from app.utils.upload_policy import sanitize_spreadsheet_cell

    event = BookingPersonalEvent.query.get_or_404(event_id)
    wb = Workbook()
    ws = wb.active
    ws.title = (re.sub(r'[\\/*?:\[\]]', '', event.name) or "Booking")[:31]

    # Header styling
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="0D6EFD", end_color="0D6EFD", fill_type="solid")

    headers = [sanitize_spreadsheet_cell(f.label) for f in event.fields]
    ws.append(headers)

    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")

    # Data rows
    for entry in event.entries:
        entry.compute_formula_values(event.fields)
        row = []
        for f in event.fields:
            val = entry.get_value(f.field_key, '')
            if isinstance(val, list):
                val = ', '.join([str(v) for v in val])
            row.append(sanitize_spreadsheet_cell(val) if val is not None else '')
        ws.append(row)

    # Auto-adjust column widths
    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val_str = str(cell.value or '')
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 50)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"{secure_filename(event.name)}_booking_export.xlsx"
    return Response(
        output.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment;filename={filename}"}
    )

@booking_personal_bp.route('/event/<int:event_id>/export/pdf')
def export_pdf(event_id):
    """Exportiert alle Einträge der Veranstaltung als PDF-Tabelle (A4 Querformat)."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    from app.utils.pdf_generator import generate_booking_personal_pdf

    pdf_buffer = generate_booking_personal_pdf(event, event.fields, event.entries)
    filename = f"{secure_filename(event.name)}_booking_export.pdf"
    return Response(
        pdf_buffer.getvalue(),
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment;filename={filename}"}
    )


# =========================================================================
# STAGES / BÜHNEN & EINZELBUDGETS
# =========================================================================

def _parse_budget_value(raw_val):
    """Parst einen optionalen Budget-Wert (None bei leerem String)."""
    if raw_val in (None, ''):
        return None
    cleaned = str(raw_val).replace('€', '').replace(' ', '').replace(',', '.').strip()
    if not cleaned:
        return None
    val = float(cleaned)
    if val < 0:
        raise ValueError('Das Budget darf nicht negativ sein.')
    return round(val, 2)


@booking_personal_bp.route('/event/<int:event_id>/stages')
def stages_view(event_id):
    """Dedizierte Inline-Tabellenansicht zum Verwalten von Stages/Bühnen und Einzelbudgets."""
    events = BookingPersonalEvent.query.filter_by(is_active=True).order_by(
        BookingPersonalEvent.created_at.desc()
    ).all()
    current_event = BookingPersonalEvent.query.get_or_404(event_id)
    stages = _ensure_stages_for_event(current_event)
    days = _ensure_timetable_days_for_event(current_event)
    budget_summary = _compute_budget_summary(current_event)

    area_field = _find_area_field(current_event.fields)
    stage_entry_counts = {s.id: 0 for s in stages}
    if area_field:
        stage_name_map = {s.name.strip().lower(): s.id for s in stages}
        for entry in current_event.entries:
            raw_area = entry.get_custom_data().get(area_field.field_key)
            for a in _normalize_area_values(raw_area, area_field):
                sid = stage_name_map.get(a.strip().lower())
                if sid is not None:
                    stage_entry_counts[sid] += 1

    return render_template(
        'booking_personal/stages.html',
        events=events,
        current_event=current_event,
        stages=stages,
        days=days,
        budget_summary=budget_summary,
        stage_entry_counts=stage_entry_counts,
    )


@booking_personal_bp.route('/api/event/<int:event_id>/stages', methods=['GET'])
def api_get_stages(event_id):
    """Liefert alle Stages inkl. Budget-Zusammenfassung eines Events."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    stages = _ensure_stages_for_event(event)
    return jsonify({
        'success': True,
        'stages': [s.to_dict() for s in stages],
        'budget_summary': _compute_budget_summary(event),
    })


@booking_personal_bp.route('/api/event/<int:event_id>/stages', methods=['POST'])
def api_create_stage(event_id):
    """Legt eine neue Stage/Bühne für ein Event an."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    _ensure_stages_for_event(event)
    data = request.get_json() or {}

    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'success': False, 'error': 'Bitte einen Stage-Namen angeben.'}), 400

    if any(s.name.strip().lower() == name.lower() for s in event.stages):
        return jsonify({'success': False, 'error': 'Eine Stage mit diesem Namen existiert bereits.'}), 400

    try:
        budget = _parse_budget_value(data.get('budget'))
    except (ValueError, TypeError) as exc:
        return jsonify({'success': False, 'error': str(exc) or 'Ungültiger Budget-Betrag.'}), 400

    max_order = db.session.query(db.func.max(BookingPersonalStage.order_index)).filter_by(event_id=event.id).scalar()
    stage = BookingPersonalStage(
        event_id=event.id,
        name=name,
        color=(data.get('color') or 'primary').strip() or 'primary',
        budget=budget,
        notes=(data.get('notes') or '').strip() or None,
        order_index=(max_order + 1) if max_order is not None else 0,
    )
    db.session.add(stage)
    db.session.flush()
    _sync_stages_to_area_field(event)
    db.session.commit()

    return jsonify({
        'success': True,
        'stage': stage.to_dict(),
        'budget_summary': _compute_budget_summary(event),
    })


@booking_personal_bp.route('/api/event/<int:event_id>/stage/<int:stage_id>/update', methods=['POST'])
def api_update_stage(event_id, stage_id):
    """Aktualisiert Name, Farbe, Budget oder Notizen einer Stage."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    stage = BookingPersonalStage.query.filter_by(id=stage_id, event_id=event.id).first_or_404()
    data = request.get_json() or {}

    old_name = stage.name
    if 'name' in data:
        new_name = (data.get('name') or '').strip()
        if not new_name:
            return jsonify({'success': False, 'error': 'Stage-Name darf nicht leer sein.'}), 400
        if any(s.id != stage.id and s.name.strip().lower() == new_name.lower() for s in event.stages):
            return jsonify({'success': False, 'error': 'Eine andere Stage trägt bereits diesen Namen.'}), 400
        stage.name = new_name

    if 'color' in data:
        stage.color = (data.get('color') or 'primary').strip() or 'primary'

    if 'budget' in data:
        try:
            stage.budget = _parse_budget_value(data.get('budget'))
        except (ValueError, TypeError) as exc:
            return jsonify({'success': False, 'error': str(exc) or 'Ungültiger Budget-Betrag.'}), 400

    if 'notes' in data:
        stage.notes = (data.get('notes') or '').strip() or None

    if 'order_index' in data and data.get('order_index') is not None:
        try:
            stage.order_index = int(data.get('order_index'))
        except (ValueError, TypeError):
            pass

    if 'schedule_hours' in data and isinstance(data.get('schedule_hours'), dict):
        stage.set_schedule_hours(data.get('schedule_hours'))

    # Bei Umbenennung auch vorhandene Einträge im Bereichs-Feld mitziehen
    if stage.name != old_name:
        area_field = _find_area_field(event.fields)
        if area_field:
            for entry in event.entries:
                custom = entry.get_custom_data()
                raw_val = custom.get(area_field.field_key)
                if not raw_val:
                    continue
                if isinstance(raw_val, list):
                    updated = [stage.name if str(v).strip() == old_name else v for v in raw_val]
                    if updated != raw_val:
                        entry.set_value(area_field.field_key, updated)
                elif str(raw_val).strip() == old_name:
                    entry.set_value(area_field.field_key, stage.name)

    _sync_stages_to_area_field(event)
    db.session.commit()

    return jsonify({
        'success': True,
        'stage': stage.to_dict(),
        'budget_summary': _compute_budget_summary(event),
    })


@booking_personal_bp.route('/api/event/<int:event_id>/stage/<int:stage_id>/budget', methods=['POST'])
def api_update_stage_budget(event_id, stage_id):
    """Aktualisiert gezielt das Einzelbudget einer Stage."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    stage = BookingPersonalStage.query.filter_by(id=stage_id, event_id=event.id).first_or_404()
    data = request.get_json() or {}

    try:
        stage.budget = _parse_budget_value(data.get('budget'))
    except (ValueError, TypeError) as exc:
        return jsonify({'success': False, 'error': str(exc) or 'Ungültiger Budget-Betrag.'}), 400

    db.session.commit()
    return jsonify({
        'success': True,
        'stage_id': stage.id,
        'budget': stage.budget,
        'budget_summary': _compute_budget_summary(event),
    })


@booking_personal_bp.route('/api/event/<int:event_id>/stage/<int:stage_id>/delete', methods=['POST'])
def api_delete_stage(event_id, stage_id):
    """Löscht eine Stage aus dem Event."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    stage = BookingPersonalStage.query.filter_by(id=stage_id, event_id=event.id).first_or_404()
    db.session.delete(stage)
    db.session.flush()
    _sync_stages_to_area_field(event)
    db.session.commit()
    return jsonify({
        'success': True,
        'budget_summary': _compute_budget_summary(event),
    })


@booking_personal_bp.route('/api/event/<int:event_id>/stages/reorder', methods=['POST'])
def api_reorder_stages(event_id):
    """Speichert die neue Reihenfolge der Stages eines Events."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    stage_ids = data.get('stage_ids') or []
    if not isinstance(stage_ids, list):
        return jsonify({'success': False, 'error': 'Ungültige Reihenfolge.'}), 400

    stage_map = {s.id: s for s in event.stages}
    order = 0
    seen = set()
    for raw_id in stage_ids:
        try:
            sid = int(raw_id)
        except (TypeError, ValueError):
            continue
        if sid in stage_map and sid not in seen:
            stage_map[sid].order_index = order
            seen.add(sid)
            order += 1

    for s in event.stages:
        if s.id not in seen:
            s.order_index = order
            order += 1

    db.session.flush()
    _sync_stages_to_area_field(event)
    db.session.commit()
    return jsonify({
        'success': True,
        'stages': [s.to_dict() for s in sorted(event.stages, key=lambda x: (x.order_index, x.id))],
    })


# =========================================================================
# TIMETABLE (ÖFFENTLICH & INTERN + DRAG & DROP + FREIFELDER + PDF)
# =========================================================================

_WEEKDAY_SHORT_DE = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So']


def _ensure_timetable_days_for_event(event):
    """Erstellt bei Bedarf Standard-Tage für das Event (aus start_date/end_date oder Tag 1)."""
    if not event:
        return []
    if event.timetable_days:
        return list(event.timetable_days)

    days = []
    if event.start_date and event.end_date and event.end_date >= event.start_date:
        delta_days = min((event.end_date - event.start_date).days + 1, 14)
        for i in range(delta_days):
            d = event.start_date + timedelta(days=i)
            wd = _WEEKDAY_SHORT_DE[d.weekday()]
            days.append(BookingPersonalTimetableDay(
                event_id=event.id,
                label=f"{wd} {d.strftime('%d.%m.')}",
                day_date=d,
                start_hour=0,
                end_hour=24,
                order_index=i,
            ))
    elif event.start_date:
        d = event.start_date
        wd = _WEEKDAY_SHORT_DE[d.weekday()]
        days.append(BookingPersonalTimetableDay(
            event_id=event.id,
            label=f"{wd} {d.strftime('%d.%m.')}",
            day_date=d,
            start_hour=0,
            end_hour=24,
            order_index=0,
        ))
    else:
        days.append(BookingPersonalTimetableDay(
            event_id=event.id,
            label='Tag 1',
            day_date=None,
            start_hour=0,
            end_hour=24,
            order_index=0,
        ))

    for d_obj in days:
        db.session.add(d_obj)
    db.session.commit()
    return list(event.timetable_days)


def _parse_hhmm_to_minutes(val, base_start_hour=0):
    """Parst 'HH:MM' oder Ganzzahl-Minuten in Minuten ab 00:00."""
    if isinstance(val, (int, float)):
        return int(val)
    s = str(val or '').strip()
    if ':' in s:
        parts = s.split(':', 1)
        hh = int(parts[0])
        mm = int(parts[1])
        total = hh * 60 + mm
        if hh < base_start_hour and base_start_hour >= 6:
            total += 24 * 60
        return total
    return int(s)


@booking_personal_bp.route('/event/<int:event_id>/timetable')
def timetable_view(event_id):
    """Interaktiver Timetable für alle Stages oder einzelne Stage (Öffentlich & Intern)."""
    events = BookingPersonalEvent.query.filter_by(is_active=True).order_by(
        BookingPersonalEvent.created_at.desc()
    ).all()
    current_event = BookingPersonalEvent.query.get_or_404(event_id)
    stages = _ensure_stages_for_event(current_event)
    days = _ensure_timetable_days_for_event(current_event)
    custom_fields = list(current_event.timetable_custom_fields)
    slots = list(current_event.timetable_slots)

    req_stage_id = request.args.get('stage_id', type=int) or request.args.get('stage', type=int)
    selected_stage = next((s for s in stages if s.id == req_stage_id), None) if req_stage_id else None
    mode = request.args.get('mode', 'internal')
    if mode not in ('public', 'internal'):
        mode = 'internal'

    req_day_id = request.args.get('day_id', type=int)
    active_day = next((d for d in days if d.id == req_day_id), None) if req_day_id else (days[0] if days else None)

    area_field = _find_area_field(current_event.fields)
    scheduled_entry_ids = {sl.entry_id for sl in slots if sl.entry_id is not None}

    pool_entries = []
    for entry in current_event.entries:
        custom = entry.get_custom_data()
        status = str(custom.get('status_booking') or entry.status or 'Angefragt').strip()
        if status.lower() == 'absage':
            continue
        name = str(
            custom.get('project_name')
            or custom.get('auftrittsname_projektname')
            or custom.get('artist_name')
            or entry.name
            or ''
        ).strip()
        areas = _normalize_area_values(custom.get(area_field.field_key), area_field) if area_field else []
        pool_entries.append({
            'id': entry.id,
            'name': name,
            'status': status,
            'areas': areas,
            'is_scheduled': entry.id in scheduled_entry_ids,
        })

    return render_template(
        'booking_personal/timetable.html',
        events=events,
        current_event=current_event,
        stages=stages,
        selected_stage=selected_stage,
        days=days,
        active_day=active_day,
        custom_fields=custom_fields,
        slots=[s.to_dict() for s in slots],
        pool_entries=pool_entries,
        initial_mode=mode,
    )


def _sort_timetable_days_by_date(event):
    """Sortiert Timetable-Tage chronologisch nach day_date (Tage ohne Datum bleiben am Ende)."""
    from datetime import date as _date_cls
    all_days = BookingPersonalTimetableDay.query.filter_by(event_id=event.id).order_by(
        BookingPersonalTimetableDay.order_index.asc(),
        BookingPersonalTimetableDay.id.asc(),
    ).all()
    all_days.sort(key=lambda d: (d.day_date is None, d.day_date or _date_cls.max, d.order_index, d.id))
    for idx, d_obj in enumerate(all_days):
        d_obj.order_index = idx


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/days', methods=['POST'])
def api_create_timetable_day(event_id):
    """Fügt einen neuen Timetable-Tag hinzu."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'success': False, 'error': 'Bitte eine Tagesbezeichnung eingeben.'}), 400

    day_date = None
    if data.get('day_date'):
        try:
            day_date = datetime.strptime(str(data.get('day_date')).strip(), '%Y-%m-%d').date()
        except ValueError:
            return jsonify({'success': False, 'error': 'Ungültiges Datum (YYYY-MM-DD).'}), 400

    start_hour = max(0, min(23, int(data.get('start_hour') if data.get('start_hour') is not None else 0)))
    end_hour = max(start_hour + 1, min(24, int(data.get('end_hour') if data.get('end_hour') is not None else 24)))
    max_order = db.session.query(db.func.max(BookingPersonalTimetableDay.order_index)).filter_by(event_id=event.id).scalar()

    day = BookingPersonalTimetableDay(
        event_id=event.id,
        label=label,
        day_date=day_date,
        start_hour=start_hour,
        end_hour=end_hour,
        order_index=(max_order + 1) if max_order is not None else 0,
    )
    db.session.add(day)
    db.session.flush()
    if day_date is not None:
        _sort_timetable_days_by_date(event)
    db.session.commit()
    return jsonify({'success': True, 'day': day.to_dict()})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/day/<int:day_id>/update', methods=['POST'])
def api_update_timetable_day(event_id, day_id):
    """Aktualisiert einen Timetable-Tag (Name, Datum, Zeitbereich)."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    day = BookingPersonalTimetableDay.query.filter_by(id=day_id, event_id=event.id).first_or_404()
    data = request.get_json() or {}

    if 'label' in data:
        label = (data.get('label') or '').strip()
        if not label:
            return jsonify({'success': False, 'error': 'Bitte eine Tagesbezeichnung eingeben.'}), 400
        day.label = label

    if 'day_date' in data:
        raw_date = (data.get('day_date') or '').strip() if data.get('day_date') else ''
        if raw_date:
            try:
                day.day_date = datetime.strptime(raw_date, '%Y-%m-%d').date()
            except ValueError:
                return jsonify({'success': False, 'error': 'Ungültiges Datum (YYYY-MM-DD).'}), 400
            _sort_timetable_days_by_date(event)
        else:
            day.day_date = None

    if 'start_hour' in data or 'end_hour' in data:
        raw_start = data.get('start_hour') if data.get('start_hour') is not None else day.start_hour
        raw_end = data.get('end_hour') if data.get('end_hour') is not None else day.end_hour
        start_hour = max(0, min(23, int(raw_start)))
        end_hour = max(start_hour + 1, min(24, int(raw_end)))
        day.start_hour = start_hour
        day.end_hour = end_hour

    db.session.commit()
    return jsonify({'success': True, 'day': day.to_dict()})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/days/reorder', methods=['POST'])
def api_reorder_timetable_days(event_id):
    """Sortiert Timetable-Tage manuell anhand einer ID-Liste."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    day_ids = data.get('day_ids') or []
    days_map = {
        d.id: d for d in BookingPersonalTimetableDay.query.filter_by(event_id=event.id).all()
    }
    order = 0
    seen = set()
    for raw_id in day_ids:
        try:
            did = int(raw_id)
        except (TypeError, ValueError):
            continue
        if did in days_map and did not in seen:
            days_map[did].order_index = order
            seen.add(did)
            order += 1
    for did, d_obj in sorted(days_map.items(), key=lambda kv: (kv[1].order_index, kv[0])):
        if did not in seen:
            d_obj.order_index = order
            order += 1
    db.session.commit()
    return jsonify({'success': True})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/day/<int:day_id>/delete', methods=['POST'])
def api_delete_timetable_day(event_id, day_id):
    """Löscht einen Timetable-Tag."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    day = BookingPersonalTimetableDay.query.filter_by(id=day_id, event_id=event.id).first_or_404()
    if len(event.timetable_days) <= 1:
        return jsonify({'success': False, 'error': 'Mindestens ein Tag muss bestehen bleiben.'}), 400
    db.session.delete(day)
    db.session.commit()
    return jsonify({'success': True})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/custom-fields', methods=['POST'])
def api_create_timetable_custom_field(event_id):
    """Erstellt ein benutzerdefiniertes Freifeld für Timetable-Slots."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}
    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'success': False, 'error': 'Bitte einen Feldnamen eingeben.'}), 400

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
        field_type=(data.get('field_type') or 'text').strip() or 'text',
        is_internal=bool(data.get('is_internal', True)),
        order_index=(max_order + 1) if max_order is not None else 0,
    )
    db.session.add(cf)
    db.session.commit()
    return jsonify({'success': True, 'custom_field': cf.to_dict()})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/custom-field/<int:cf_id>/delete', methods=['POST'])
def api_delete_timetable_custom_field(event_id, cf_id):
    """Löscht ein Timetable-Freifeld."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    cf = BookingPersonalTimetableCustomField.query.filter_by(id=cf_id, event_id=event.id).first_or_404()
    db.session.delete(cf)
    db.session.commit()
    return jsonify({'success': True})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/slots', methods=['POST'])
def api_create_timetable_slot(event_id):
    """Erstellt einen neuen Timetable-Slot (Künstler, Platzhalter, Umbauzeit oder Freifeld)."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    data = request.get_json() or {}

    day = BookingPersonalTimetableDay.query.filter_by(id=data.get('day_id'), event_id=event.id).first()
    stage = BookingPersonalStage.query.filter_by(id=data.get('stage_id'), event_id=event.id).first()
    if not day or not stage:
        return jsonify({'success': False, 'error': 'Ungültiger Tag oder Stage.'}), 400

    try:
        start_min = _parse_hhmm_to_minutes(data.get('start_minute') if data.get('start_minute') is not None else data.get('start_time'), day.start_hour)
        end_min = _parse_hhmm_to_minutes(data.get('end_minute') if data.get('end_minute') is not None else data.get('end_time'), day.start_hour)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Ungültige Start- oder Endzeit.'}), 400

    if end_min <= start_min:
        return jsonify({'success': False, 'error': 'Die Endzeit muss nach der Startzeit liegen.'}), 400

    entry_id = data.get('entry_id')
    if entry_id:
        entry = BookingPersonalEntry.query.filter_by(id=int(entry_id), event_id=event.id).first()
        if not entry:
            return jsonify({'success': False, 'error': 'Act nicht gefunden.'}), 404
        entry_id = entry.id
    else:
        entry_id = None

    slot_type = (data.get('slot_type') or 'artist').strip()
    if slot_type not in ('artist', 'changeover', 'soundcheck', 'break', 'custom'):
        slot_type = 'artist'

    default_public = slot_type in ('artist', 'custom')
    is_public = bool(data.get('is_public')) if 'is_public' in data else default_public

    slot = BookingPersonalTimetableSlot(
        event_id=event.id,
        day_id=day.id,
        stage_id=stage.id,
        entry_id=entry_id,
        slot_type=slot_type,
        title=(data.get('title') or '').strip() or None,
        start_minute=start_min,
        end_minute=end_min,
        is_public=is_public,
        public_notes=(data.get('public_notes') or '').strip() or None,
        internal_notes=(data.get('internal_notes') or '').strip() or None,
        color=(data.get('color') or '').strip() or None,
    )
    if isinstance(data.get('custom_values'), dict):
        slot.set_custom_values(data['custom_values'])

    db.session.add(slot)
    db.session.commit()
    return jsonify({'success': True, 'slot': slot.to_dict()})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/slot/<int:slot_id>/update', methods=['POST'])
def api_update_timetable_slot(event_id, slot_id):
    """Aktualisiert einen Timetable-Slot (inkl. Drag-and-Drop-Verschiebung oder Künstler-Zuordnung)."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    slot = BookingPersonalTimetableSlot.query.filter_by(id=slot_id, event_id=event.id).first_or_404()
    data = request.get_json() or {}

    if 'day_id' in data and data.get('day_id'):
        day = BookingPersonalTimetableDay.query.filter_by(id=int(data['day_id']), event_id=event.id).first()
        if not day:
            return jsonify({'success': False, 'error': 'Tag nicht gefunden.'}), 404
        slot.day_id = day.id
    else:
        day = slot.day

    if 'stage_id' in data and data.get('stage_id'):
        stage = BookingPersonalStage.query.filter_by(id=int(data['stage_id']), event_id=event.id).first()
        if not stage:
            return jsonify({'success': False, 'error': 'Stage nicht gefunden.'}), 404
        slot.stage_id = stage.id

    if 'entry_id' in data:
        raw_entry = data.get('entry_id')
        if raw_entry in (None, '', 0):
            slot.entry_id = None
        else:
            entry = BookingPersonalEntry.query.filter_by(id=int(raw_entry), event_id=event.id).first()
            if not entry:
                return jsonify({'success': False, 'error': 'Act nicht gefunden.'}), 404
            slot.entry_id = entry.id

    if 'slot_type' in data and data.get('slot_type') in ('artist', 'changeover', 'soundcheck', 'break', 'custom'):
        slot.slot_type = data['slot_type']
    if 'title' in data:
        slot.title = (data.get('title') or '').strip() or None
    if 'is_public' in data:
        slot.is_public = bool(data.get('is_public'))
    if 'public_notes' in data:
        slot.public_notes = (data.get('public_notes') or '').strip() or None
    if 'internal_notes' in data:
        slot.internal_notes = (data.get('internal_notes') or '').strip() or None
    if 'color' in data:
        slot.color = (data.get('color') or '').strip() or None
    if isinstance(data.get('custom_values'), dict):
        slot.set_custom_values(data['custom_values'])

    new_start = slot.start_minute
    new_end = slot.end_minute
    if 'start_minute' in data or 'start_time' in data:
        new_start = _parse_hhmm_to_minutes(data.get('start_minute') if data.get('start_minute') is not None else data.get('start_time'), day.start_hour)
    if 'end_minute' in data or 'end_time' in data:
        new_end = _parse_hhmm_to_minutes(data.get('end_minute') if data.get('end_minute') is not None else data.get('end_time'), day.start_hour)

    if new_end <= new_start:
        return jsonify({'success': False, 'error': 'Die Endzeit muss nach der Startzeit liegen.'}), 400
    slot.start_minute = new_start
    slot.end_minute = new_end

    db.session.commit()
    return jsonify({'success': True, 'slot': slot.to_dict()})


@booking_personal_bp.route('/api/event/<int:event_id>/timetable/slot/<int:slot_id>/delete', methods=['POST'])
def api_delete_timetable_slot(event_id, slot_id):
    """Löscht einen Timetable-Slot."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    slot = BookingPersonalTimetableSlot.query.filter_by(id=slot_id, event_id=event.id).first_or_404()
    db.session.delete(slot)
    db.session.commit()
    return jsonify({'success': True})


@booking_personal_bp.route('/event/<int:event_id>/timetable/export/pdf')
def export_timetable_pdf(event_id):
    """Exportiert den Timetable (alle Stages zusammen, jede Stage einzeln in 1 PDF, oder einzelne Stage; öffentlich oder intern)."""
    event = BookingPersonalEvent.query.get_or_404(event_id)
    stages = _ensure_stages_for_event(event)
    days = _ensure_timetable_days_for_event(event)

    mode = request.args.get('mode', 'public')
    if mode not in ('public', 'internal'):
        mode = 'public'

    scope = request.args.get('scope', '')
    stage_id = request.args.get('stage_id', type=int)
    selected_stage = next((s for s in stages if s.id == stage_id), None) if stage_id else None
    if stage_id and not selected_stage:
        abort(404)

    day_id = request.args.get('day_id', type=int)
    selected_days = [d for d in days if d.id == day_id] if day_id else days
    if day_id and not selected_days:
        abort(404)

    target_stages = [selected_stage] if selected_stage else stages
    per_stage_pages = (scope == 'per_stage' and selected_stage is None)
    slots = list(event.timetable_slots)
    custom_fields = list(event.timetable_custom_fields)

    from app.utils.pdf_generator import generate_booking_timetable_pdf
    pdf_buffer = generate_booking_timetable_pdf(
        event=event,
        stages=target_stages,
        days=selected_days,
        slots=slots,
        custom_fields=custom_fields,
        mode=mode,
        selected_stage=selected_stage,
        per_stage_pages=per_stage_pages,
    )
    if selected_stage:
        stage_slug = f"_{secure_filename(selected_stage.name)}"
    elif per_stage_pages:
        stage_slug = "_jede_stage_einzeln"
    else:
        stage_slug = "_alle_stages"
    filename = f"{secure_filename(event.name)}_timetable{stage_slug}_{mode}.pdf"
    return Response(
        pdf_buffer.getvalue(),
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment;filename={filename}"}
    )


# =============================================================================
# Euro-Office / ONLYOFFICE Integration für Booking-Anhänge (z. B. .docx)
# =============================================================================

def _resolve_bp_file_disk_path(bp_file):
    """Löst den sicheren lokalen Dateipfad eines BookingPersonalFile auf."""
    if not bp_file or not bp_file.file_path or not bp_file.entry:
        return None
    upload_dir = os.path.join(
        current_app.config.get('UPLOAD_FOLDER', 'uploads'),
        'booking_personal',
        str(bp_file.entry.event_id),
    )
    return os.path.join(upload_dir, os.path.basename(bp_file.file_path))


def _build_bp_file_meta_map(entry):
    """Erstellt file_names und file_meta (inkl. Euro-Office-URL falls aktiviert) für ein Entry."""
    from app.utils.onlyoffice import is_onlyoffice_enabled, is_onlyoffice_file_type

    oo_enabled = bool(is_onlyoffice_enabled())
    files = BookingPersonalFile.query.filter_by(entry_id=entry.id).all()
    file_names = {}
    file_meta = {}
    for bf in files:
        if not bf.file_path:
            continue
        display_name = bf.file_name or os.path.basename(bf.file_path)
        file_names[bf.file_path] = display_name
        ext = os.path.splitext(display_name)[1].lower()
        eurooffice_url = None
        if oo_enabled and ext and is_onlyoffice_file_type(ext):
            eurooffice_url = url_for('booking_personal.edit_onlyoffice', file_id=bf.id)
        file_meta[bf.file_path] = {
            'id': bf.id,
            'name': display_name,
            'eurooffice_url': eurooffice_url,
        }
    return file_names, file_meta


def _bp_oo_cors(payload, status=200):
    resp = jsonify(payload)
    resp.status_code = status
    resp.headers['Access-Control-Allow-Origin'] = '*'
    resp.headers['Access-Control-Allow-Methods'] = 'GET, HEAD, POST, OPTIONS'
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    return resp


@booking_personal_bp.route('/file/<int:file_id>/edit-onlyoffice')
@booking_personal_bp.route('/file/<int:file_id>/edit-eurooffice')
def edit_onlyoffice(file_id):
    """Öffnet einen Booking-Dateianhang (z. B. .docx) in Euro-Office / ONLYOFFICE."""
    from types import SimpleNamespace
    from urllib.parse import quote
    import logging

    from app.utils.onlyoffice import (
        is_onlyoffice_enabled,
        is_onlyoffice_file_type,
        get_onlyoffice_document_server_url,
        get_onlyoffice_document_type,
        get_onlyoffice_file_type,
        generate_onlyoffice_access_token,
        generate_onlyoffice_token,
        build_onlyoffice_document_key,
    )

    bp_file = BookingPersonalFile.query.get_or_404(file_id)
    entry = bp_file.entry
    return_url = url_for('booking_personal.act_detail', event_id=entry.event_id, entry_id=entry.id)

    if not is_onlyoffice_enabled():
        flash('Euro-Office ist nicht aktiviert.', 'warning')
        return redirect(return_url)

    disk_path = _resolve_bp_file_disk_path(bp_file)
    if not disk_path or not os.path.isfile(disk_path):
        flash('Datei nicht gefunden.', 'danger')
        return redirect(return_url)

    name = bp_file.file_name or os.path.basename(bp_file.file_path) or 'Dokument'
    file_ext = os.path.splitext(name)[1].lower()
    if not is_onlyoffice_file_type(file_ext):
        flash('Dieser Dateityp wird von Euro-Office nicht unterstützt.', 'warning')
        return redirect(return_url)

    document_type = get_onlyoffice_document_type(file_ext)
    file_type = get_onlyoffice_file_type(file_ext)
    file_size = os.path.getsize(disk_path)
    document_key = build_onlyoffice_document_key('bp_file', bp_file.id, file_size, disk_path)
    access_token = generate_onlyoffice_access_token(bp_file.id, current_user.id)

    public_url = (current_app.config.get('ONLYOFFICE_PUBLIC_URL') or '').strip()
    if public_url:
        public_url = public_url.rstrip('/')
        base_url = url_for('booking_personal.onlyoffice_document', file_id=bp_file.id)
        document_url = f"{public_url}{base_url}?token={quote(access_token, safe='')}"
        callback_url = f"{public_url}{url_for('booking_personal.onlyoffice_callback', file_id=bp_file.id)}"
    else:
        base_url = url_for('booking_personal.onlyoffice_document', file_id=bp_file.id, _external=True)
        document_url = f"{base_url}?token={quote(access_token, safe='')}"
        callback_url = url_for('booking_personal.onlyoffice_callback', file_id=bp_file.id, _external=True)

    onlyoffice_url = get_onlyoffice_document_server_url()
    if onlyoffice_url.startswith('http'):
        api_url = f"{onlyoffice_url.rstrip('/')}/web-apps/apps/api/documents/api.js"
    else:
        if not onlyoffice_url.startswith('/'):
            onlyoffice_url = '/' + onlyoffice_url
        onlyoffice_url = onlyoffice_url.rstrip('/')
        api_url = f"{request.scheme}://{request.host}{onlyoffice_url}/web-apps/apps/api/documents/api.js"

    editor_config = {
        "document": {
            "fileType": file_type,
            "key": document_key,
            "title": name,
            "url": document_url,
        },
        "documentType": document_type,
        "editorConfig": {
            "callbackUrl": callback_url,
            "mode": "edit",
            "user": {
                "id": str(current_user.id),
                "name": current_user.full_name or current_user.email,
            },
            "customization": {
                "uiTheme": (
                    "theme-contrast-dark"
                    if getattr(current_user, "oled_mode", False)
                    else ("theme-dark" if getattr(current_user, "dark_mode", False) else "theme-classic-light")
                )
            },
        },
    }

    token = generate_onlyoffice_token(editor_config)
    file_proxy = SimpleNamespace(
        id=bp_file.id,
        name=name,
        created_at=bp_file.uploaded_at,
        updated_at=bp_file.uploaded_at,
        folder_id=None,
        uploader=None,
    )
    logging.info("BookingPersonal OnlyOffice document_url=%s callback=%s", document_url, callback_url)

    return render_template(
        'files/edit_onlyoffice.html',
        file=file_proxy,
        document_key=document_key,
        document_type=document_type,
        file_type=file_type,
        document_url=document_url,
        callback_url=callback_url,
        onlyoffice_api_url=api_url,
        onlyoffice_url=onlyoffice_url,
        token=token or '',
        guest_mode=False,
        return_url=return_url,
        download_url=bp_file.file_path,
        accent_color=getattr(current_user, 'accent_color', None) or '#0d6efd',
        accent_style=getattr(current_user, 'accent_style', None) or 'linear-gradient(45deg, #0d6efd, #0d6efd)',
        onlyoffice_ui_theme=editor_config["editorConfig"]["customization"]["uiTheme"],
    )


@booking_personal_bp.route('/api/onlyoffice-document/<int:file_id>', methods=['GET', 'HEAD', 'OPTIONS'])
@booking_personal_bp.route('/api/eurooffice-document/<int:file_id>', methods=['GET', 'HEAD', 'OPTIONS'])
def onlyoffice_document(file_id):
    from flask import send_file
    from app.utils.onlyoffice import is_onlyoffice_enabled, validate_onlyoffice_access_token

    if request.method == 'OPTIONS':
        return _bp_oo_cors({})

    if not is_onlyoffice_enabled():
        return jsonify({'error': 'ONLYOFFICE not enabled'}), 404

    access_token = request.args.get('token')
    if not access_token or not validate_onlyoffice_access_token(access_token, file_id):
        return jsonify({'error': 'Invalid access token'}), 403

    bp_file = BookingPersonalFile.query.get_or_404(file_id)
    disk_path = _resolve_bp_file_disk_path(bp_file)
    if not disk_path or not os.path.isfile(disk_path):
        return jsonify({'error': 'File not found'}), 404

    name = bp_file.file_name or os.path.basename(bp_file.file_path) or 'document'
    mime = bp_file.mime_type or 'application/octet-stream'
    return send_file(disk_path, mimetype=mime, download_name=name, as_attachment=False)


@booking_personal_bp.route('/onlyoffice-callback/<int:file_id>', methods=['POST', 'OPTIONS'])
@booking_personal_bp.route('/eurooffice-callback/<int:file_id>', methods=['POST', 'OPTIONS'])
def onlyoffice_callback(file_id):
    import logging
    from app.utils.onlyoffice import (
        is_onlyoffice_enabled,
        is_onlyoffice_callback_download_url_allowed,
        onlyoffice_document_key_matches_resource,
        verify_onlyoffice_callback_token,
    )

    if request.method == 'OPTIONS':
        return _bp_oo_cors({})

    if not is_onlyoffice_enabled():
        return jsonify({'error': 'ONLYOFFICE not enabled'}), 404

    data = request.get_json(silent=True)
    if not data:
        return _bp_oo_cors({'error': 'No data'}, 400)

    ok, signed_payload, reason = verify_onlyoffice_callback_token(
        data, request.headers.get('Authorization', '')
    )
    if not ok:
        logging.warning('BookingPersonal OnlyOffice callback rejected: %s', reason)
        return _bp_oo_cors({'error': 'Unauthorized callback'}, 403)

    payload = signed_payload if isinstance(signed_payload, dict) else data
    key = payload.get('key')
    if not onlyoffice_document_key_matches_resource(key, 'bp_file', file_id):
        return _bp_oo_cors({'error': 'key mismatch'}, 403)

    status = payload.get('status')
    if status in (2, 6):
        saved_url = payload.get('url')
        if saved_url:
            allowed, why = is_onlyoffice_callback_download_url_allowed(saved_url)
            if not allowed:
                logging.warning('BookingPersonal OnlyOffice download blocked: %s', why)
                return _bp_oo_cors({'error': 0})
            try:
                import requests as http_requests
                from app.utils.file_storage_limits import get_global_max_file_size

                max_size = get_global_max_file_size() or (100 * 1024 * 1024)
                with http_requests.get(
                    saved_url, timeout=60, allow_redirects=False, stream=True
                ) as resp:
                    resp.raise_for_status()
                    content_len = resp.headers.get('Content-Length')
                    if content_len and content_len.isdigit() and int(content_len) > max_size:
                        raise ValueError('OnlyOffice saved file exceeds max size')
                    chunks = []
                    total = 0
                    for chunk in resp.iter_content(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_size:
                            raise ValueError('OnlyOffice saved file exceeds max size')
                        chunks.append(chunk)
                    content = b''.join(chunks)
            except Exception as exc:
                logging.error('BookingPersonal OnlyOffice download failed: %s', exc)
                return _bp_oo_cors({'error': 0})

            bp_file = BookingPersonalFile.query.get(file_id)
            disk_path = _resolve_bp_file_disk_path(bp_file)
            if disk_path:
                try:
                    os.makedirs(os.path.dirname(disk_path) or '.', exist_ok=True)
                    with open(disk_path, 'wb') as fh:
                        fh.write(content)
                    logging.info('BookingPersonal OnlyOffice saved file %s (%s bytes)', file_id, len(content))
                except Exception as exc:
                    logging.error('BookingPersonal OnlyOffice write failed: %s', exc)

    return _bp_oo_cors({'error': 0})
