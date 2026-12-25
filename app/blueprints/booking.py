from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, send_from_directory, current_app, session, abort
from flask_login import login_required, current_user
from app import db, limiter
from app.models.booking import (
    BookingRoom,
    BookingForm, BookingFormField, BookingFormImage,
    BookingRequest, BookingRequestField, BookingRequestFile,
    BookingFormRole, BookingFormRoleUser, BookingRequestApproval,
    BookingRequestMessage,
)
from app.models.calendar import CalendarEvent, EventParticipant
from app.models.file import Folder
from app.models.user import User
from app.utils.email_sender import send_booking_confirmation_email, send_booking_accepted_email, send_booking_rejected_email
from app.utils.access_control import check_module_access, has_module_access
from app.utils.i18n import translate
from app.utils.common import is_module_enabled
from app.tasks.booking_archiver import archive_old_booking_requests
from datetime import datetime, timedelta, date, time
from werkzeug.utils import secure_filename
from sqlalchemy import func
from sqlalchemy.orm import joinedload
import os
import secrets
import json

booking_bp = Blueprint('booking', __name__)

BOOKING_VIEWS = ('overview', 'rooms', 'neu', 'accepted', 'rejected', 'archived', 'conflicts', 'internal')
VIEW_TO_STATUS = {
    'neu': 'pending',
    'accepted': 'accepted',
    'rejected': 'rejected',
    'archived': 'archived',
    'conflicts': 'conflicts',
    'internal': 'internal',
}
STATUS_TO_VIEW = {
    'pending': 'neu',
    'accepted': 'accepted',
    'rejected': 'rejected',
    'archived': 'archived',
}


def _booking_sidebar_context(form_id=None, room_id=None, view='overview'):
    """Gemeinsamer Sidebar-Kontext für Team-Buchungsseiten."""
    forms = BookingForm.query.order_by(
        BookingForm.is_active.desc(),
        BookingForm.created_at.desc()
    ).all()
    rooms = BookingRoom.query.order_by(
        BookingRoom.is_active.desc(),
        BookingRoom.name.asc()
    ).all()

    view = view if view in BOOKING_VIEWS else 'overview'
    current_form = None
    if form_id is not None:
        try:
            form_id = int(form_id)
        except (TypeError, ValueError):
            form_id = None
    if form_id:
        current_form = next((f for f in forms if f.id == form_id), None)
    if current_form is None and forms:
        current_form = next((f for f in forms if f.is_active), None) or forms[0]
        form_id = current_form.id
    elif current_form is None:
        form_id = None

    if room_id is not None:
        try:
            room_id = int(room_id)
        except (TypeError, ValueError):
            room_id = None

    current_room = None
    if room_id:
        current_room = next((r for r in rooms if r.id == room_id), None)

    # Gesamt-Zähler für "Neu" (ausstehend)
    total_pending = BookingRequest.query.filter_by(status='pending').count()

    # Raumbezogene Zähler für Unterteilung: Kollision, Angenommen, Abgelehnt, Archiviert
    room_counts = {
        r.id: {'conflicts': 0, 'accepted': 0, 'rejected': 0, 'archived': 0, 'pending': 0}
        for r in rooms
    }
    if rooms:
        status_rows = (
            db.session.query(BookingRequest.room_id, BookingRequest.status, func.count(BookingRequest.id))
            .filter(BookingRequest.room_id.isnot(None))
            .group_by(BookingRequest.room_id, BookingRequest.status)
            .all()
        )
        for rid, st, count in status_rows:
            if rid in room_counts and st in room_counts[rid]:
                room_counts[rid][st] = count

        conflict_rows = (
            db.session.query(BookingRequest.room_id, func.count(BookingRequest.id))
            .filter(BookingRequest.room_id.isnot(None), BookingRequest.has_conflict.is_(True))
            .group_by(BookingRequest.room_id)
            .all()
        )
        for rid, count in conflict_rows:
            if rid in room_counts:
                room_counts[rid]['conflicts'] = count

    conflict_count = BookingRequest.query.filter_by(has_conflict=True).count()
    internal_count = BookingRequest.query.filter_by(booking_type='internal').count()

    return {
        'booking_forms': forms,
        'booking_rooms': rooms,
        'current_form_id': form_id,
        'current_form': current_form,
        'current_room_id': room_id,
        'current_room': current_room,
        'current_view': view,
        'pending_counts': {r.id: room_counts[r.id]['pending'] for r in rooms},
        'conflict_count': conflict_count,
        'internal_count': internal_count,
        'total_pending_count': total_pending,
        'room_counts': room_counts,
    }


def _form_dashboard_stats(form_id=None, room_id=None):
    """Kennzahlen für die Übersicht (global, formular- oder raumspezifisch)."""
    today = date.today()
    window_end = today + timedelta(days=30)
    month_start = today.replace(day=1)

    base = BookingRequest.query
    if room_id:
        base = base.filter_by(room_id=room_id)
    elif form_id:
        base = base.filter_by(form_id=form_id)

    count_pending = base.filter_by(status='pending').count()
    count_accepted = base.filter_by(status='accepted').count()
    count_rejected = base.filter_by(status='rejected').count()
    count_archived = base.filter_by(status='archived').count()
    total = count_pending + count_accepted + count_rejected + count_archived

    decided = count_accepted + count_rejected
    acceptance_rate = round((count_accepted / decided) * 100) if decided else None

    upcoming_q = (
        BookingRequest.query
        .filter_by(status='accepted')
        .filter(BookingRequest.event_date.isnot(None))
        .filter(BookingRequest.event_date >= today)
        .filter(BookingRequest.event_date <= window_end)
    )
    if room_id:
        upcoming_q = upcoming_q.filter_by(room_id=room_id)
    elif form_id:
        upcoming_q = upcoming_q.filter_by(form_id=form_id)

    upcoming_count = upcoming_q.count()

    busy_q = db.session.query(func.count(func.distinct(BookingRequest.event_date))).filter(
        BookingRequest.status == 'accepted',
        BookingRequest.event_date.isnot(None),
        BookingRequest.event_date >= today,
        BookingRequest.event_date <= window_end,
    )
    if room_id:
        busy_q = busy_q.filter(BookingRequest.room_id == room_id)
    elif form_id:
        busy_q = busy_q.filter(BookingRequest.form_id == form_id)
    busy_days = busy_q.scalar() or 0

    month_q = BookingRequest.query.filter(BookingRequest.created_at >= datetime.combine(month_start, time.min))
    if room_id:
        month_q = month_q.filter_by(room_id=room_id)
    elif form_id:
        month_q = month_q.filter_by(form_id=form_id)
    this_month = month_q.count()

    upcoming_events = (
        upcoming_q
        .order_by(BookingRequest.event_date.asc(), BookingRequest.event_start_time.asc())
        .limit(8)
        .all()
    )

    recent_q = BookingRequest.query
    if room_id:
        recent_q = recent_q.filter_by(room_id=room_id)
    elif form_id:
        recent_q = recent_q.filter_by(form_id=form_id)
    recent_requests = (
        recent_q
        .order_by(BookingRequest.created_at.desc())
        .limit(10)
        .all()
    )

    return {
        'pending': count_pending,
        'accepted': count_accepted,
        'rejected': count_rejected,
        'archived': count_archived,
        'total': total,
        'acceptance_rate': acceptance_rate,
        'upcoming_count': upcoming_count,
        'busy_days': busy_days,
        'busy_window_days': 30,
        'this_month': this_month,
        'upcoming_events': upcoming_events,
        'recent_requests': recent_requests,
    }


def allowed_image_file(filename):
    """Prüft ob die Datei ein erlaubtes Bildformat hat."""
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def generate_booking_token():
    """Generiert einen eindeutigen Token für eine Buchung."""
    token = secrets.token_urlsafe(32)
    # Stelle sicher, dass Token eindeutig ist
    while BookingRequest.query.filter_by(token=token).first():
        token = secrets.token_urlsafe(32)
    return token


# Öffentliche Routen (kein Login erforderlich)

@booking_bp.route('/')
def public_booking():
    """Öffentliche Buchungsseite - zeigt Formular oder Auswahl."""
    # Hole alle aktiven Formulare
    active_forms = BookingForm.query.filter_by(is_active=True).order_by(BookingForm.created_at.desc()).all()
    
    if not active_forms:
        return render_template('booking/no_forms.html')
    
    # Wenn nur ein Formular aktiv ist, zeige es direkt
    if len(active_forms) == 1:
        return redirect(url_for('booking.public_form', form_id=active_forms[0].id))
    
    # Wenn mehrere Formulare aktiv sind, zeige Auswahl
    return render_template('booking/public_form_select.html', forms=active_forms)


@booking_bp.route('/form/<int:form_id>', methods=['GET', 'POST'])
@limiter.limit('15 per 15 minutes', methods=['POST'])
def public_form(form_id):
    """Öffentliches Buchungsformular anzeigen und verarbeiten."""
    form = BookingForm.query.get_or_404(form_id)
    
    if not form.is_active:
        flash(translate('booking.flash.form_not_active'), 'warning')
        return redirect(url_for('booking.public_booking'))
    
    # GET: Formular-Kontext
    allowed_rooms = form.get_allowed_rooms()
    fields = sorted(form.fields, key=lambda f: f.field_order)

    # Lade Portalslogo
    from app.models.settings import SystemSettings
    portal_logo_setting = SystemSettings.query.filter_by(key='portal_logo').first()
    portal_logo_filename = portal_logo_setting.value if portal_logo_setting and portal_logo_setting.value else None

    if request.method == 'POST':
        # Validiere Pflichtfelder
        applicant_name = request.form.get('applicant_name', '').strip()
        event_name = request.form.get('event_name', '').strip()
        email = request.form.get('email', '').strip()

        def _form_error():
            return render_template(
                'booking/public_form.html',
                form=form,
                fields=fields,
                allowed_rooms=allowed_rooms,
                portal_logo_filename=portal_logo_filename,
            )

        if not applicant_name:
            flash(translate('booking.flash.enter_name'), 'danger')
            return _form_error()

        if not event_name:
            flash(translate('booking.flash.enter_event_name'), 'danger')
            return _form_error()

        if not email or '@' not in email:
            flash(translate('booking.flash.enter_valid_email'), 'danger')
            return _form_error()

        # Validiere zusätzliche Pflichtfelder
        errors = []
        for field in form.fields:
            if field.is_required:
                value = request.form.get(f'field_{field.id}', '').strip()
                if not value:
                    errors.append(translate('booking.flash.field_required', field_label=field.field_label))
        
        if errors:
            for error in errors:
                flash(error, 'danger')
            return _form_error()

        # Validiere & scanne hochgeladene Dateien vor dem Anlegen der Buchung
        from app.utils.upload_policy import is_allowed_booking_filename, upload_extension
        from app.utils.upload_scanner import scan_uploaded_file
        import uuid

        max_upload_size = 50 * 1024 * 1024  # 50 MB
        validated_uploads = []
        for field in form.fields:
            if field.field_type in ['file', 'image'] and f'field_{field.id}' in request.files:
                file = request.files[f'field_{field.id}']
                if file and file.filename:
                    image_only = field.field_type == 'image'
                    if not is_allowed_booking_filename(file.filename, image_only=image_only):
                        flash(
                            f'Dateityp für „{file.filename}“ ist nicht erlaubt. '
                            f'Zulässig sind {"nur Bilddateien (PNG, JPG, GIF, WEBP)" if image_only else "nur Office-, PDF-, Bild-, Musik- und Videodateien"}.',
                            'danger',
                        )
                        return _form_error()
                    file.seek(0, 2)
                    file_size = file.tell()
                    file.seek(0)
                    if file_size > max_upload_size:
                        flash(translate('booking.flash.file_too_large', filename=file.filename), 'danger')
                        return _form_error()
                    scan_res = scan_uploaded_file(
                        file,
                        file.filename,
                        strict_content_match=True,
                        require_image=image_only,
                    )
                    if not scan_res.clean:
                        flash(scan_res.reason or 'Die Datei wurde aus Sicherheitsgründen abgelehnt.', 'danger')
                        return _form_error()
                    validated_uploads.append((field, file))
        
        # Parse Event-Datum und Zeiten
        event_date = None
        event_start_time = None
        event_end_time = None
        
        event_date_str = request.form.get('event_date', '').strip()
        if event_date_str:
            try:
                event_date = datetime.strptime(event_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass
        
        event_start_time_str = request.form.get('event_start_time', '').strip()
        if event_start_time_str:
            try:
                event_start_time = datetime.strptime(event_start_time_str, '%H:%M').time()
            except ValueError:
                pass
        
        event_end_time_str = request.form.get('event_end_time', '').strip()
        if event_end_time_str:
            try:
                event_end_time = datetime.strptime(event_end_time_str, '%H:%M').time()
            except ValueError:
                pass
        
        # Raum ermitteln (nur erlaubte und aktive Räume zulassen)
        chosen_room_id = None
        if form.allow_room_selection:
            raw_r = request.form.get('room_id')
            if raw_r and raw_r.isdigit():
                candidate_room_id = int(raw_r)
                allowed_room_ids = {r.id for r in allowed_rooms}
                if (not allowed_room_ids or candidate_room_id in allowed_room_ids) and BookingRoom.query.filter_by(id=candidate_room_id, is_active=True).first():
                    chosen_room_id = candidate_room_id
        if not chosen_room_id:
            chosen_room_id = form.room_id

        has_conflict = False
        conflict_notes = None
        if chosen_room_id and event_date:
            from app.utils.booking_rooms import check_room_availability
            is_avail, conflicts = check_room_availability(chosen_room_id, event_date, event_start_time, event_end_time)
            if not is_avail:
                has_conflict = True
                c_lines = [f"{x['title']} ({x['start'].strftime('%H:%M')}-{x['end'].strftime('%H:%M')})" for x in conflicts]
                conflict_notes = "Kollision mit: " + ", ".join(c_lines)

        # Erstelle Buchungsanfrage
        token = generate_booking_token()
        booking_request = BookingRequest(
            form_id=form.id,
            room_id=chosen_room_id,
            event_name=event_name,
            applicant_name=applicant_name,
            email=email,
            token=token,
            status='pending',
            booking_type='external',
            event_date=event_date,
            event_start_time=event_start_time,
            event_end_time=event_end_time,
            has_conflict=has_conflict,
            conflict_notes=conflict_notes,
        )
        db.session.add(booking_request)
        db.session.flush()
        
        # Erstelle Zustimmungs-Einträge für alle Rollen
        for role in form.roles:
            approval = BookingRequestApproval(
                request_id=booking_request.id,
                role_id=role.id,
                status='pending'
            )
            db.session.add(approval)
        
        # Speichere zusätzliche Feldwerte
        for field in form.fields:
            value = request.form.get(f'field_{field.id}', '').strip()
            if value or field.field_type == 'checkbox':
                # Für Checkboxen: prüfe ob angehakt
                if field.field_type == 'checkbox':
                    value = '1' if request.form.get(f'field_{field.id}') == 'on' else '0'
                
                request_field = BookingRequestField(
                    request_id=booking_request.id,
                    field_id=field.id,
                    field_value=value
                )
                db.session.add(request_field)
        
        # Verarbeite vorab validierte & gescannte Datei-Uploads
        upload_field_ids = [f.id for f, _ in validated_uploads]
        existing_upload_fields = (
            {
                rf.field_id: rf
                for rf in BookingRequestField.query.filter(
                    BookingRequestField.request_id == booking_request.id,
                    BookingRequestField.field_id.in_(upload_field_ids),
                ).all()
            }
            if upload_field_ids else {}
        )
        for field, file in validated_uploads:
            ext = upload_extension(file.filename)
            safe_name = secure_filename(file.filename) or f"upload.{ext}"
            timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
            filename = f"{timestamp}_{uuid.uuid4().hex[:8]}_{safe_name}"

            # Erstelle Upload-Ordner
            upload_dir = os.path.join(
                current_app.config['UPLOAD_FOLDER'],
                'bookings',
                str(booking_request.id)
            )
            os.makedirs(upload_dir, exist_ok=True)

            file_path = os.path.join(upload_dir, filename)
            file.save(file_path)
            try:
                os.chmod(file_path, 0o644)
            except OSError:
                pass

            # Speichere Datei-Referenz
            request_field = existing_upload_fields.get(field.id)

            if request_field:
                request_field.file_path = file_path
            else:
                request_field = BookingRequestField(
                    request_id=booking_request.id,
                    field_id=field.id,
                    file_path=file_path
                )
                db.session.add(request_field)
                existing_upload_fields[field.id] = request_field
        
        db.session.commit()
        
        # Push an Rollen-User der Formular-Zustimmungen
        try:
            from app.utils.notifications import send_booking_request_notification
            send_booking_request_notification(booking_request)
        except Exception as e:
            current_app.logger.error(f"Fehler beim Senden der Buchungs-Push: {e}")

        # Sende Bestätigungs-E-Mail
        try:
            send_booking_confirmation_email(booking_request)
        except Exception as e:
            current_app.logger.error(f"Fehler beim Senden der Bestätigungs-E-Mail: {e}")
        
        # Weiterleitung zur Übersicht mit Token
        return redirect(url_for('booking.public_view', token=token))

    return render_template(
        'booking/public_form.html',
        form=form,
        fields=fields,
        portal_logo_filename=portal_logo_filename,
    )


@booking_bp.route('/view/<token>')
def public_view(token):
    """Zeigt Buchungsübersicht mit Token."""
    booking_request = BookingRequest.query.filter_by(token=token).first_or_404()
    form = booking_request.form
    
    # Lade Feldwerte
    field_values = {}
    for field_value in booking_request.field_values:
        field_values[field_value.field_id] = field_value
    
    # Lade Portalslogo
    from app.models.settings import SystemSettings
    portal_logo_setting = SystemSettings.query.filter_by(key='portal_logo').first()
    portal_logo_filename = portal_logo_setting.value if portal_logo_setting and portal_logo_setting.value else None
    
    thread_messages = (
        BookingRequestMessage.query
        .options(joinedload(BookingRequestMessage.creator))
        .filter_by(request_id=booking_request.id)
        .order_by(BookingRequestMessage.created_at.asc())
        .all()
    )

    return render_template('booking/public_view.html',
                         booking_request=booking_request,
                         form=form,
                         field_values=field_values,
                         token=token,
                         portal_logo_filename=portal_logo_filename,
                         messages=thread_messages)


@booking_bp.route('/request/<int:request_id>/file/<int:field_id>')
def download_file(request_id, field_id):
    """Lädt eine hochgeladene Buchungsdatei zugriffsgeschützt herunter (Token oder Team-Login)."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    token = (request.args.get('token') or '').strip()
    token_valid = bool(
        token
        and booking_request.token
        and secrets.compare_digest(token, booking_request.token)
    )
    team_valid = bool(
        getattr(current_user, 'is_authenticated', False)
        and has_module_access(current_user, 'module_booking')
    )
    if not token_valid and not team_valid:
        abort(403)

    req_field = BookingRequestField.query.filter_by(
        request_id=booking_request.id,
        field_id=field_id,
    ).first_or_404()
    if not req_field.file_path:
        abort(404)

    upload_root = current_app.config.get('UPLOAD_FOLDER') or 'uploads'
    if not os.path.isabs(upload_root):
        project_root = os.path.dirname(current_app.root_path)
        upload_root = os.path.join(project_root, upload_root)

    expected_dir = os.path.abspath(os.path.join(upload_root, 'bookings', str(booking_request.id)))
    raw_path = req_field.file_path
    full_path = os.path.abspath(
        raw_path if os.path.isabs(raw_path) else os.path.join(expected_dir, os.path.basename(raw_path))
    )
    if os.path.commonpath([expected_dir, full_path]) != expected_dir or not os.path.isfile(full_path):
        abort(404)

    from flask import send_file
    resp = send_file(full_path, as_attachment=True, download_name=os.path.basename(full_path))
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@booking_bp.route('/mailbox/<token>', methods=['GET', 'POST'])
@limiter.limit('30 per 15 minutes', methods=['POST'])
def mailbox_upload(token):
    """Briefkasten-Upload für Buchungskunden."""
    booking_request = BookingRequest.query.filter_by(token=token).first_or_404()
    
    # Prüfe ob Briefkasten aktiviert ist
    if not booking_request.form.enable_mailbox:
        flash('Briefkasten ist für diese Buchung nicht verfügbar.', 'danger')
        return redirect(url_for('booking.public_view', token=token))
    
    # Prüfe ob Ordner existiert
    if not booking_request.folder_id:
        flash(translate('booking.flash.mailbox_not_created'), 'warning')
        return redirect(url_for('booking.public_view', token=token))
    
    folder = booking_request.folder
    
    if request.method == 'POST':
        from app.utils.bot_protection import is_enabled_for, validate_bot_protection

        mailbox_bot_key = f'mailbox_bot_verified_{token}'
        if is_enabled_for('mailbox'):
            if not session.get(mailbox_bot_key):
                bot_ok, _ = validate_bot_protection(request, 'mailbox')
                if not bot_ok:
                    flash(translate('auth.flash.bot_protection_failed'), 'danger')
                    return redirect(url_for('booking.mailbox_upload', token=token))
                session[mailbox_bot_key] = True

        if 'file' not in request.files:
            flash(translate('booking.flash.no_file_selected'), 'danger')
            return redirect(url_for('booking.mailbox_upload', token=token))
        
        from app.utils.upload_policy import is_allowed_booking_filename, upload_extension
        from app.utils.upload_scanner import scan_uploaded_file
        from app.utils.file_storage_limits import check_upload_allowed
        import uuid

        files = request.files.getlist('file')
        uploaded_count = 0
        uploader_id = booking_request.form.created_by if booking_request.form.created_by else 1

        for file in files:
            if not file.filename:
                continue

            # Nur typische Office-, PDF-, Bild-, Musik- & Videodateien zulassen
            if not is_allowed_booking_filename(file.filename):
                flash(
                    f'Dateityp für „{file.filename}“ ist nicht erlaubt. '
                    'Zulässig sind nur Office-, PDF-, Bild-, Musik- und Videodateien.',
                    'danger',
                )
                continue

            # Dateigröße prüfen (max 50MB)
            file.seek(0, 2)  # Seek to end
            file_size = file.tell()
            file.seek(0)  # Reset to beginning

            max_size = 50 * 1024 * 1024  # 50MB
            if file_size > max_size:
                flash(translate('booking.flash.file_too_large', filename=file.filename), 'danger')
                continue

            # Speicherkontingent prüfen
            ok_quota, _code, quota_msg = check_upload_allowed(uploader_id, file_size)
            if not ok_quota:
                flash(quota_msg or 'Speicherkontingent überschritten.', 'danger')
                continue

            # Viren- & Inhaltsprüfung beim Upload
            scan_res = scan_uploaded_file(file, file.filename, strict_content_match=True)
            if not scan_res.clean:
                flash(scan_res.reason or f'Datei „{file.filename}“ wurde aus Sicherheitsgründen abgelehnt.', 'danger')
                continue

            # Datei speichern
            ext = upload_extension(file.filename)
            original_name = secure_filename(file.filename) or f"upload.{ext}"
            timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
            filename = f"{timestamp}_{uuid.uuid4().hex[:8]}_{original_name}"

            # Speichere im Veranstaltungen-Ordner (Fallback auf Buchungs-ID falls event_name leer nach sanitize)
            safe_event_dir = secure_filename(booking_request.event_name) or f"booking_{booking_request.id}"
            upload_dir = os.path.join(
                current_app.config['UPLOAD_FOLDER'],
                'veranstaltungen',
                safe_event_dir
            )
            os.makedirs(upload_dir, exist_ok=True)

            file_path = os.path.join(upload_dir, filename)
            file.save(file_path)
            try:
                os.chmod(file_path, 0o644)
            except OSError:
                pass

            # Erstelle File-Eintrag in der Datenbank
            from app.models.file import File
            new_file = File(
                name=original_name,
                original_name=original_name,
                folder_id=folder.id,
                file_path=file_path,
                uploaded_by=uploader_id,
                file_size=file_size,
                is_current=True
            )
            db.session.add(new_file)
            uploaded_count += 1
        
        if uploaded_count > 0:
            db.session.commit()
            flash(translate('booking.flash.files_uploaded', count=uploaded_count), 'success')
        else:
            flash(translate('booking.flash.no_files_uploaded'), 'warning')
        
        return redirect(url_for('booking.mailbox_upload', token=token))
    
    # GET: Zeige Upload-Formular
    # Lade bereits hochgeladene Dateien
    from app.models.file import File
    from app.utils.bot_protection import get_template_context as get_bot_template_context

    uploaded_files = File.query.filter_by(folder_id=folder.id, is_current=True).order_by(File.created_at.desc()).all()
    bot_ctx = get_bot_template_context()
    bot_ctx['bot_context'] = 'mailbox'
    bot_ctx['show_bot'] = bot_ctx.get('bot_enabled_mailbox', False) and not session.get(f'mailbox_bot_verified_{token}')

    return render_template('booking/mailbox_upload.html',
                         booking_request=booking_request,
                         token=token,
                         folder=folder,
                         uploaded_files=uploaded_files,
                         **bot_ctx)


# Admin-Routen wurden nach settings.py verschoben


# Team-Routen

@booking_bp.route('/requests')
@login_required
@check_module_access('module_booking')
def requests():
    """Übersicht aller Buchungsanfragen (Shell: Sidebar + Dashboard/Liste)."""
    try:
        archive_old_booking_requests()
    except Exception as e:
        current_app.logger.error(f"Fehler bei automatischer Archivierung: {e}")

    # Legacy ?status= → neue view-Namen
    legacy_status = request.args.get('status')
    view = request.args.get('view')
    if not view and legacy_status:
        view = STATUS_TO_VIEW.get(legacy_status, 'overview')
    if not view:
        view = 'overview'

    form_id = request.args.get('form_id', type=int)
    room_id = request.args.get('room_id', type=int)
    ctx = _booking_sidebar_context(form_id=form_id, room_id=room_id, view=view)
    view = ctx['current_view']
    current_form = ctx['current_form']
    current_room = ctx['current_room']

    stats = None
    requests_list = []
    unread_by_request = {}

    if view == 'overview':
        stats = _form_dashboard_stats(
            form_id=form_id if not room_id else None,
            room_id=room_id
        )
    else:
        query = BookingRequest.query
        if room_id:
            query = query.filter_by(room_id=room_id)
        elif form_id:
            query = query.filter_by(form_id=form_id)

        if view == 'conflicts':
            query = query.filter_by(has_conflict=True)
        elif view == 'internal':
            query = query.filter_by(booking_type='internal')
        elif view == 'neu':
            query = query.filter_by(status='pending')
        else:
            status = VIEW_TO_STATUS.get(view)
            if status:
                query = query.filter_by(status=status)

        requests_list = query.options(joinedload(BookingRequest.room)).order_by(BookingRequest.created_at.desc()).all()

    if requests_list:
                try:
                    ids = [r.id for r in requests_list]
                    rows = (
                        db.session.query(
                            BookingRequestMessage.request_id,
                            func.count(BookingRequestMessage.id),
                        )
                        .filter(
                            BookingRequestMessage.request_id.in_(ids),
                            BookingRequestMessage.direction == 'inbound',
                            BookingRequestMessage.is_read.is_(False),
                        )
                        .group_by(BookingRequestMessage.request_id)
                        .all()
                    )
                    unread_by_request = {rid: cnt for rid, cnt in rows}
                except Exception as e:
                    current_app.logger.error(f"Unread booking message counts failed: {e}")

    return render_template(
        'booking/requests.html',
        requests=requests_list,
        stats=stats,
        status_filter=VIEW_TO_STATUS.get(view, 'pending'),
        unread_by_request=unread_by_request,
        **ctx,
    )


@booking_bp.route('/request/<int:request_id>')
@login_required
@check_module_access('module_booking')
def request_detail(request_id):
    """Details einer Buchung anzeigen."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    form = booking_request.form or (booking_request.room.default_form if booking_request.room else None)

    field_values = {}
    for field_value in booking_request.field_values:
        field_values[field_value.field_id] = field_value

    roles = list(form.roles) if form else []
    role_ids = [role.id for role in roles]
    approvals = {role.id: None for role in roles}
    user_role_assignments = {role.id: False for role in roles}
    if role_ids:
        for approval in BookingRequestApproval.query.options(
            joinedload(BookingRequestApproval.approver)
        ).filter(
            BookingRequestApproval.request_id == booking_request.id,
            BookingRequestApproval.role_id.in_(role_ids),
        ).all():
            approvals[approval.role_id] = approval
        assigned_role_ids = {
            row.role_id
            for row in BookingFormRoleUser.query.filter(
                BookingFormRoleUser.user_id == current_user.id,
                BookingFormRoleUser.role_id.in_(role_ids),
            ).all()
        }
        for role_id in assigned_role_ids:
            if role_id in user_role_assignments:
                user_role_assignments[role_id] = True

    detail_view = STATUS_TO_VIEW.get(booking_request.status, 'overview')
    ctx = _booking_sidebar_context(form_id=form.id if form else None, room_id=booking_request.room_id, view=detail_view)

    try:
        from app.utils.booking_messages import mark_messages_read
        mark_messages_read(booking_request.id)
    except Exception as e:
        current_app.logger.error(f"Could not mark booking messages read: {e}")

    try:
        from app.utils.notifications import mark_in_app_notifications_read
        mark_in_app_notifications_read(
            current_user.id,
            notification_type='booking',
            source_id=booking_request.id,
            commit=True,
        )
    except Exception:
        pass

    thread_messages = (
        BookingRequestMessage.query
        .options(joinedload(BookingRequestMessage.creator))
        .filter_by(request_id=booking_request.id)
        .order_by(BookingRequestMessage.created_at.asc())
        .all()
    )

    return render_template(
        'booking/request_detail.html',
        booking_request=booking_request,
        form=form,
        field_values=field_values,
        approvals=approvals,
        user_role_assignments=user_role_assignments,
        messages=thread_messages,
        **ctx,
    )


@booking_bp.route('/request/<int:request_id>/accept', methods=['POST'])
@login_required
@check_module_access('module_booking')
def request_accept(request_id):
    """Buchung annehmen."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    
    if booking_request.status != 'pending':
        flash('Diese Buchung kann nicht mehr angenommen werden.', 'warning')
        return redirect(url_for('booking.request_detail', request_id=request_id))
    
    # Parse Datum und Zeiten für Kalendereintrag
    if not booking_request.event_date:
        flash(translate('booking.flash.enter_event_date'), 'danger')
        return redirect(url_for('booking.request_detail', request_id=request_id))
    
    # Kombiniere Datum und Zeit
    start_datetime = None
    end_datetime = None
    
    if booking_request.event_start_time:
        start_datetime = datetime.combine(booking_request.event_date, booking_request.event_start_time)
    else:
        start_datetime = datetime.combine(booking_request.event_date, time(9, 0))  # Default: 9:00
    
    if booking_request.event_end_time:
        end_datetime = datetime.combine(booking_request.event_date, booking_request.event_end_time)
    else:
        # Default: 1 Stunde später
        end_datetime = start_datetime + timedelta(hours=1)
    
    # Raumkalender verwenden, wenn vorhanden; sonst Fallback auf Modul-Veranstaltungskalender
    calendar_id = None
    event_color = '#4f46e5'
    loc_str = None
    if booking_request.room:
        from app.utils.booking_rooms import ensure_room_calendar, check_room_availability
        room_cal = ensure_room_calendar(booking_request.room)
        calendar_id = room_cal.id if room_cal else None
        event_color = booking_request.room.color or '#4f46e5'
        loc_str = f"{booking_request.room.name} ({booking_request.room.location})" if booking_request.room.location else booking_request.room.name

        # Kollision prüfen
        is_avail, conflicts = check_room_availability(
            booking_request.room_id,
            booking_request.event_date,
            booking_request.event_start_time,
            booking_request.event_end_time,
            exclude_request_id=booking_request.id,
        )
        if not is_avail:
            booking_request.has_conflict = True
            c_lines = [f"{x['title']} ({x['start'].strftime('%H:%M')}-{x['end'].strftime('%H:%M')})" for x in conflicts]
            booking_request.conflict_notes = "Kollision mit: " + ", ".join(c_lines)

    if not calendar_id:
        try:
            from app.utils.multi_calendars import target_calendar_id_for_module_events
            calendar_id = target_calendar_id_for_module_events()
        except Exception as e:
            current_app.logger.error(f"Modul-Kalender-Lookup fehlgeschlagen: {e}")

    calendar_event = CalendarEvent(
        title=booking_request.event_name,
        description=f"Buchungsanfrage von {booking_request.email}\n\nLink zur Buchung: {url_for('booking.request_detail', request_id=booking_request.id, _external=True)}",
        start_time=start_datetime,
        end_time=end_datetime,
        location=loc_str,
        event_color=event_color,
        created_by=current_user.id,
        booking_request_id=booking_request.id,
        calendar_id=calendar_id,
    )
    db.session.add(calendar_event)
    db.session.flush()
    
    # Füge alle aktiven Benutzer als Teilnehmer hinzu
    active_users = User.query.filter_by(is_active=True).all()
    for user in active_users:
        participant = EventParticipant(
            event_id=calendar_event.id,
            user_id=user.id,
            status='pending'
        )
        db.session.add(participant)
    
    # Erstelle Ordner/Briefkasten falls aktiviert
    folder = None
    if booking_request.form.enable_mailbox or booking_request.form.enable_shared_folder:
        # Finde oder erstelle Veranstaltungen-Ordner (öffentlich)
        veranstaltungen_folder = Folder.query.filter_by(name='veranstaltungen', parent_id=None).first()
        if not veranstaltungen_folder:
            veranstaltungen_folder = Folder(
                name='veranstaltungen',
                parent_id=None,
                created_by=current_user.id,
                space='public',
            )
            db.session.add(veranstaltungen_folder)
            db.session.flush()
        elif getattr(veranstaltungen_folder, 'space', None) != 'public':
            veranstaltungen_folder.space = 'public'
        
        # Erstelle Ordner für diese Veranstaltung
        event_folder = Folder(
            name=booking_request.event_name,
            parent_id=veranstaltungen_folder.id,
            created_by=current_user.id,
            space='public',
        )
        db.session.add(event_folder)
        db.session.flush()
        
        # Erstelle physischen Ordner
        upload_dir = os.path.join(
            current_app.config['UPLOAD_FOLDER'],
            'veranstaltungen',
            secure_filename(booking_request.event_name)
        )
        os.makedirs(upload_dir, exist_ok=True)
        
        folder = event_folder

    # Veranstaltungsmodul: Event + Appointment an denselben Kalendereintrag knüpfen (kein Doppel-Termin)
    if is_module_enabled('module_events'):
        try:
            from app.models.event import Event, EventAppointment
            event_obj = Event(
                name=booking_request.event_name,
                description=(
                    f"Aus Buchungsanfrage von {booking_request.email}\n"
                    f"Link: {url_for('booking.request_detail', request_id=booking_request.id, _external=True)}"
                ),
                folder_id=folder.id if folder else None,
                owner_id=current_user.id,
                created_by=current_user.id,
            )
            db.session.add(event_obj)
            db.session.flush()

            appointment = EventAppointment(
                event_id=event_obj.id,
                label='Termin',
                description=event_obj.description,
                start_time=start_datetime,
                end_time=end_datetime,
                calendar_event_id=calendar_event.id,
            )
            db.session.add(appointment)
        except Exception as e:
            current_app.logger.error(f"Veranstaltung aus Buchung konnte nicht erstellt werden: {e}")
    
    # Aktualisiere Buchungsanfrage
    booking_request.status = 'accepted'
    booking_request.calendar_event_id = calendar_event.id
    booking_request.folder_id = folder.id if folder else None
    booking_request.accepted_by = current_user.id
    booking_request.accepted_at = datetime.utcnow()
    
    db.session.commit()
    
    # Sende E-Mail an Buchungskunden
    try:
        send_booking_accepted_email(booking_request, calendar_event)
    except Exception as e:
        current_app.logger.error(f"Fehler beim Senden der Annahme-E-Mail: {e}")
    
    flash(translate('booking.flash.accepted'), 'success')
    return redirect(url_for('booking.request_detail', request_id=request_id))


@booking_bp.route('/request/<int:request_id>/reject', methods=['POST'])
@login_required
@check_module_access('module_booking')
def request_reject(request_id):
    """Buchung ablehnen."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    
    if booking_request.status != 'pending':
        flash(translate('booking.flash.cannot_reject'), 'warning')
        return redirect(url_for('booking.request_detail', request_id=request_id))
    
    rejection_reason = request.form.get('rejection_reason', '').strip()
    
    if not rejection_reason:
        flash(translate('booking.flash.enter_rejection_reason'), 'danger')
        return redirect(url_for('booking.request_detail', request_id=request_id))
    
    # Aktualisiere Buchungsanfrage
    booking_request.status = 'rejected'
    booking_request.rejection_reason = rejection_reason
    booking_request.rejected_by = current_user.id
    booking_request.rejected_at = datetime.utcnow()
    
    db.session.commit()
    
    # Sende E-Mail an Buchungskunden
    try:
        send_booking_rejected_email(booking_request)
    except Exception as e:
        current_app.logger.error(f"Fehler beim Senden der Ablehnungs-E-Mail: {e}")
    
    flash(translate('booking.flash.rejected'), 'success')
    return redirect(url_for('booking.request_detail', request_id=request_id))


@booking_bp.route('/request/<int:request_id>/send-email', methods=['POST'])
@login_required
@check_module_access('module_booking')
def request_send_email(request_id):
    """E-Mail-Rückfrage an Buchungskunden senden (Thread)."""
    booking_request = BookingRequest.query.get_or_404(request_id)

    email_subject = request.form.get('email_subject', '').strip()
    email_body = request.form.get('email_body', '').strip()

    if not email_subject or not email_body:
        flash(translate('booking.flash.fill_subject_message'), 'danger')
        return redirect(url_for('booking.request_detail', request_id=request_id))

    try:
        from app.utils.email_sender import send_booking_staff_message
        ok = send_booking_staff_message(
            booking_request,
            email_subject,
            email_body,
            created_by=current_user.id,
        )
        if ok:
            flash(translate('booking.flash.email_sent'), 'success')
        else:
            flash(translate('booking.flash.email_error'), 'danger')
    except Exception as e:
        current_app.logger.error(f"Fehler beim Senden der E-Mail: {e}")
        flash(translate('booking.flash.email_error'), 'danger')

    return redirect(url_for('booking.request_detail', request_id=request_id))


def _authorize_booking_role_action(booking_request, role, *, allow_admin=False):
    """Prüft ob die Rolle zum Formular der Buchung gehört und der Benutzer ihr zugewiesen ist."""
    target_form = booking_request.form or (booking_request.room.default_form if booking_request.room else None)
    if not target_form or role.form_id != target_form.id:
        abort(404)

    role_user = BookingFormRoleUser.query.filter_by(role_id=role.id, user_id=current_user.id).first()
    if not role_user and not (allow_admin and current_user.is_admin):
        flash(translate('booking.flash.not_assigned_to_role'), 'danger')
        return False
    return True


@booking_bp.route('/request/<int:request_id>/approve/<int:role_id>', methods=['POST'])
@login_required
@check_module_access('module_booking')
def request_approve(request_id, role_id):
    """Zustimmung für eine Rolle geben."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    role = BookingFormRole.query.get_or_404(role_id)

    if not _authorize_booking_role_action(booking_request, role):
        return redirect(url_for('booking.request_detail', request_id=request_id))
    
    # Finde oder erstelle Approval
    approval = BookingRequestApproval.query.filter_by(request_id=request_id, role_id=role_id).first()
    if not approval:
        approval = BookingRequestApproval(
            request_id=request_id,
            role_id=role_id,
            status='pending'
        )
        db.session.add(approval)
    
    # Setze Zustimmung
    approval.status = 'approved'
    approval.user_id = current_user.id
    approval.approved_at = datetime.utcnow()
    approval.comment = request.form.get('comment', '').strip() or None
    
    db.session.commit()
    
    # Prüfe ob alle erforderlichen Rollen zugestimmt haben
    target_form = booking_request.form or (booking_request.room.default_form if booking_request.room else None)
    all_approvals = BookingRequestApproval.query.filter_by(request_id=request_id).all()
    approvals_by_role = {a.role_id: a for a in all_approvals}
    all_required_approved = all(
        (approvals_by_role.get(r.id) is not None and approvals_by_role[r.id].status == 'approved')
        for r in (target_form.roles if target_form else [])
        if r.is_required
    )

    # Prüfe ob jemand abgelehnt hat
    any_rejected = any(a.status == 'rejected' for a in all_approvals)
    
    # Aktualisiere Status der Buchung
    if any_rejected:
        booking_request.status = 'rejected'
    elif all_required_approved:
        booking_request.status = 'accepted'
    
    db.session.commit()
    
    flash(translate('booking.flash.approval_saved', role_name=role.role_name), 'success')
    return redirect(url_for('booking.request_detail', request_id=request_id))


@booking_bp.route('/request/<int:request_id>/reject-role/<int:role_id>', methods=['POST'])
@login_required
@check_module_access('module_booking')
def request_reject_role(request_id, role_id):
    """Ablehnung für eine Rolle geben."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    role = BookingFormRole.query.get_or_404(role_id)

    if not _authorize_booking_role_action(booking_request, role):
        return redirect(url_for('booking.request_detail', request_id=request_id))
    
    # Finde oder erstelle Approval
    approval = BookingRequestApproval.query.filter_by(request_id=request_id, role_id=role_id).first()
    if not approval:
        approval = BookingRequestApproval(
            request_id=request_id,
            role_id=role_id,
            status='pending'
        )
        db.session.add(approval)
    
    # Setze Ablehnung
    approval.status = 'rejected'
    approval.user_id = current_user.id
    approval.rejected_at = datetime.utcnow()
    approval.comment = request.form.get('rejection_reason', '').strip() or None
    
    # Wenn eine Rolle ablehnt, ist die gesamte Buchung abgelehnt
    booking_request.status = 'rejected'
    
    db.session.commit()
    
    flash(translate('booking.flash.rejection_saved', role_name=role.role_name), 'warning')
    return redirect(url_for('booking.request_detail', request_id=request_id))


@booking_bp.route('/request/<int:request_id>/pdf')
@login_required
@check_module_access('module_booking')
def request_pdf(request_id):
    """PDF für Buchungsanfrage generieren und herunterladen."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    
    from app.utils.booking_pdf_generator import generate_booking_request_pdf
    from flask import send_file
    from io import BytesIO
    
    # Generiere PDF
    pdf_buffer = generate_booking_request_pdf(booking_request)
    
    # Sende PDF als Download
    filename = f"Buchung_{booking_request.event_name}_{booking_request.id}.pdf"
    return send_file(
        pdf_buffer,
        mimetype='application/pdf',
        as_attachment=True,
        download_name=filename
    )


@booking_bp.route('/rooms')
@login_required
@check_module_access('module_booking')
def rooms():
    """Übersicht aller Räume (Kacheln / Tabelle)."""
    ctx = _booking_sidebar_context(view='rooms')
    all_rooms = ctx['booking_rooms']
    return render_template('booking/rooms.html', rooms=all_rooms, **ctx)


@booking_bp.route('/room/<int:room_id>')
@login_required
@check_module_access('module_booking')
def room_detail(room_id):
    """Detailseite eines Raums mit Raumkalender / Belegungsplan und anstehenden Events."""
    room = BookingRoom.query.get_or_404(room_id)
    ctx = _booking_sidebar_context(room_id=room.id, view='rooms')

    today = date.today()
    upcoming_bookings = (
        BookingRequest.query.filter_by(room_id=room.id)
        .filter(BookingRequest.status.in_(['accepted', 'pending']))
        .filter(BookingRequest.event_date >= today)
        .order_by(BookingRequest.event_date.asc(), BookingRequest.event_start_time.asc())
        .limit(25)
        .all()
    )

    events_list = []
    if is_module_enabled('module_events'):
        from app.models.event import Event
        events_list = (
            Event.query.filter_by(room_id=room.id, is_archived=False)
            .order_by(Event.start_date.desc())
            .limit(10)
            .all()
        )

    return render_template(
        'booking/room_detail.html',
        room=room,
        upcoming_bookings=upcoming_bookings,
        events_list=events_list,
        **ctx,
    )


@booking_bp.route('/internal/create', methods=['GET', 'POST'])
@login_required
@check_module_access('module_booking')
def internal_create():
    """Interne Raumbuchung anlegen."""
    from app.utils.booking_rooms import create_or_update_room_booking

    rooms_list = BookingRoom.query.filter_by(is_active=True).order_by(BookingRoom.name.asc()).all()
    events_list = []
    if is_module_enabled('module_events'):
        from app.models.event import Event
        events_list = Event.query.filter_by(is_archived=False).order_by(Event.start_date.desc()).all()

    if request.method == 'POST':
        room_id_raw = request.form.get('room_id')
        if not room_id_raw or not room_id_raw.isdigit():
            flash('Bitte wählen Sie einen Raum aus.', 'danger')
            return redirect(url_for('booking.internal_create'))

        room_id = int(room_id_raw)
        event_name = request.form.get('event_name', '').strip()
        if not event_name:
            flash('Bitte geben Sie einen Anlass / Namen an.', 'danger')
            return redirect(url_for('booking.internal_create', room_id=room_id))

        event_date_raw = request.form.get('event_date', '').strip()
        try:
            event_date = datetime.strptime(event_date_raw, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            flash('Bitte geben Sie ein gültiges Datum an.', 'danger')
            return redirect(url_for('booking.internal_create', room_id=room_id))

        start_time_raw = request.form.get('event_start_time', '').strip() or '10:00'
        end_time_raw = request.form.get('event_end_time', '').strip() or '12:00'
        try:
            st_time = datetime.strptime(start_time_raw, '%H:%M').time()
        except ValueError:
            st_time = time(10, 0)
        try:
            et_time = datetime.strptime(end_time_raw, '%H:%M').time()
        except ValueError:
            et_time = time(12, 0)

        event_id_raw = request.form.get('event_id')
        event_id = int(event_id_raw) if event_id_raw and event_id_raw.isdigit() else None

        # Option: Neues Event im Veranstaltungsmodul erzeugen
        create_event = request.form.get('create_event') == 'on'
        if create_event and not event_id and is_module_enabled('module_events'):
            try:
                from app.models.event import Event, EventDay, EventAppointment
                new_ev = Event(
                    name=event_name,
                    description=f"Intern gebuchter Raum {room_id}",
                    default_location=None,
                    start_date=event_date,
                    end_date=event_date,
                    owner_id=current_user.id,
                    created_by=current_user.id,
                    room_id=room_id,
                )
                db.session.add(new_ev)
                db.session.flush()

                ev_day = EventDay(
                    event_id=new_ev.id,
                    day_number=1,
                    date=event_date,
                    start_time=st_time,
                    end_time=et_time,
                    label="Haupttermin",
                )
                db.session.add(ev_day)
                db.session.flush()

                appt = EventAppointment(
                    event=new_ev,
                    day=ev_day,
                    label=event_name,
                    start_time=datetime.combine(event_date, st_time),
                    end_time=datetime.combine(event_date, et_time),
                    room_id=room_id,
                )
                db.session.add(appt)
                db.session.flush()
                event_id = new_ev.id
            except Exception as ev_err:
                current_app.logger.warning(f"Event-Erstellung bei interner Buchung fehlgeschlagen: {ev_err}")

        # Raumbuchung & Kalender synchronisieren
        req, has_conflict, _ = create_or_update_room_booking(
            room_id=room_id,
            event_name=event_name,
            event_date=event_date,
            start_time=st_time,
            end_time=et_time,
            user=current_user,
            event_id=event_id,
            booking_type='internal',
        )

        if has_conflict:
            flash('Achtung: Kollision mit bestehender Belegung. Der Raum wurde belegt, aber dauerhaft als Kollision markiert.', 'warning')
        else:
            flash(f'Raum wurde erfolgreich für "{event_name}" belegt.', 'success')

        return redirect(url_for('booking.request_detail', request_id=req.id))

    preselect_room_id = request.args.get('room_id', type=int)
    preselect_event_id = request.args.get('event_id', type=int)
    ctx = _booking_sidebar_context(room_id=preselect_room_id, view='internal')

    return render_template(
        'booking/internal_create.html',
        rooms=rooms_list,
        events=events_list,
        preselect_room_id=preselect_room_id,
        preselect_event_id=preselect_event_id,
        **ctx,
    )


@booking_bp.route('/request/<int:request_id>/acknowledge/<int:role_id>', methods=['POST'])
@login_required
@check_module_access('module_booking')
def request_acknowledge(request_id, role_id):
    """Interne Raumbuchung als Rolle zur Kenntnis nehmen."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    role = BookingFormRole.query.get_or_404(role_id)

    if not _authorize_booking_role_action(booking_request, role, allow_admin=True):
        return redirect(url_for('booking.request_detail', request_id=request_id))

    approval = BookingRequestApproval.query.filter_by(request_id=request_id, role_id=role_id).first()
    if not approval:
        approval = BookingRequestApproval(
            request_id=request_id,
            role_id=role_id,
            status='pending',
        )
        db.session.add(approval)

    approval.status = 'acknowledged'
    approval.user_id = current_user.id
    approval.acknowledged_at = datetime.utcnow()
    db.session.commit()

    flash(f'Buchung für Rolle "{role.role_name}" zur Kenntnis genommen.', 'success')
    return redirect(url_for('booking.request_detail', request_id=request_id))


@booking_bp.route('/request/<int:request_id>/report-issue/<int:role_id>', methods=['POST'])
@login_required
@check_module_access('module_booking')
def request_report_issue(request_id, role_id):
    """Problem zu einer internen Raumbuchung melden."""
    booking_request = BookingRequest.query.get_or_404(request_id)
    role = BookingFormRole.query.get_or_404(role_id)

    if not _authorize_booking_role_action(booking_request, role, allow_admin=True):
        return redirect(url_for('booking.request_detail', request_id=request_id))

    issue_comment = request.form.get('issue_comment', '').strip()
    if not issue_comment:
        flash('Bitte geben Sie eine Problembeschreibung an.', 'danger')
        return redirect(url_for('booking.request_detail', request_id=request_id))

    approval = BookingRequestApproval.query.filter_by(request_id=request_id, role_id=role_id).first()
    if not approval:
        approval = BookingRequestApproval(
            request_id=request_id,
            role_id=role_id,
            status='pending',
        )
        db.session.add(approval)

    approval.status = 'issue_reported'
    approval.user_id = current_user.id
    approval.reported_at = datetime.utcnow()
    approval.comment = issue_comment

    booking_request.issue_reported = True
    booking_request.issue_comment = f"[{role.role_name}] {issue_comment}"
    booking_request.issue_reported_by = current_user.id
    booking_request.issue_reported_at = datetime.utcnow()

    db.session.commit()

    # In-App / Push Notification an den Buchenden
    if booking_request.booked_by_user_id:
        try:
            from app.models.notification import NotificationLog
            notif = NotificationLog(
                user_id=booking_request.booked_by_user_id,
                notification_type='booking_issue',
                title=f'Problem gemeldet: {booking_request.event_name}',
                message=f'{current_user.full_name} ({role.role_name}) hat ein Problem gemeldet: {issue_comment}',
                source_id=booking_request.id,
            )
            db.session.add(notif)
            db.session.commit()
        except Exception as e:
            current_app.logger.warning(f"Problem-Benachrichtigung fehlgeschlagen: {e}")

    flash(f'Problem für Rolle "{role.role_name}" gemeldet. Der Buchende wurde benachrichtigt.', 'warning')
    return redirect(url_for('booking.request_detail', request_id=request_id))
