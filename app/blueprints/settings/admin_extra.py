from flask import Blueprint, render_template, request, redirect, url_for, flash, send_from_directory, abort, current_app, send_file, g, after_this_request, jsonify
from flask_login import login_required, current_user
from app import db
from app.models.user import User
from app.models.email import EmailPermission
from app.models.settings import SystemSettings
from app.models.notification import NotificationSettings, ChatNotificationSettings, PushSubscription, NotificationLog
from app.models.chat import Chat, ChatMember
from app.models.whitelist import WhitelistEntry
from app.utils.notifications import get_or_create_notification_settings, sync_user_notification_flags
from app.utils.backup import export_backup, import_backup, SUPPORTED_CATEGORIES, CATEGORY_DEFINITIONS
from werkzeug.utils import secure_filename
from datetime import datetime
from collections import defaultdict
import json
import os
import secrets
import tempfile
from app.utils.admin_cards import ALL_ADMIN_CARD_KEYS, has_admin_card_access
from app.utils.i18n import available_languages, translate
from app.utils.totp import (
    generate_totp_secret,
    get_totp_uri,
    get_totp_issuer_name,
    generate_qr_code,
    encrypt_secret,
    verify_totp,
)
from app.utils.webauthn_helper import passkeys_supported_for_request, localhost_passkey_url
from app.utils.session_manager import get_user_sessions, revoke_session, revoke_all_sessions
from app.utils.password_policy import validate_password
from app.utils.common import get_timezone_choices, DEFAULT_TIMEZONE, now_in_portal_timezone, portal_now_naive
from datetime import datetime, timedelta
from sqlalchemy import func, or_

from app.blueprints.settings._bp import (
    LANGUAGE_COMPLETENESS,
    LANGUAGE_FALLBACK_NAMES,
    _guest_account_form_options,
    _language_badge_grade,
    _settings_redirect,
    _settings_save_response,
    _wants_json_response,
    settings_bp,
)

@settings_bp.route('/admin/music', methods=['GET', 'POST'])
@login_required
def admin_music():
    """Musikmodul-Einstellungen (admin only)."""
    if not has_admin_card_access(current_user, 'admin_music'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.music import MusicSettings
    
    if request.method == 'POST':
        enabled_providers = []
        available_providers = ['spotify', 'youtube', 'deezer', 'musicbrainz']
        for provider in available_providers:
            if request.form.get(f'provider_enabled_{provider}') == 'on':
                enabled_providers.append(provider)
        MusicSettings.set_enabled_providers(enabled_providers)
        
        provider_order_json = request.form.get('provider_order', '')
        if provider_order_json:
            import json as _json
            try:
                provider_order = _json.loads(provider_order_json)
                provider_order = [p for p in provider_order if p in enabled_providers]
                MusicSettings.set_provider_order(provider_order)
            except Exception:
                pass

        show_provider_badges = request.form.get('show_provider_badges') == 'on'
        MusicSettings.set_show_provider_badges(show_provider_badges)
        
        db.session.commit()
        flash(translate('settings.admin.music.flash_saved'), 'success')
        return _settings_redirect('settings.admin_music')
    
    # GET: Zeige Einstellungsseite
    enabled_providers = MusicSettings.get_enabled_providers()
    provider_order = MusicSettings.get_provider_order()
    show_provider_badges = MusicSettings.get_show_provider_badges()
    
    return render_template('settings/admin_music.html',
                         enabled_providers=enabled_providers,
                         provider_order=provider_order,
                         show_provider_badges=show_provider_badges)


@settings_bp.route('/admin/roles')
@login_required
def admin_roles():
    """Rollenverwaltung - Umleitung zur Benutzerverwaltung (admin only)."""
    # Leite zur kombinierten Benutzerverwaltung um
    return redirect(url_for('settings.admin_users'))


@settings_bp.route('/admin/roles/user/<int:user_id>')
@login_required
def admin_roles_user(user_id):
    """Zeige Rollen für einen bestimmten Benutzer (admin only)."""
    if not has_admin_card_access(current_user, 'admin_users'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.role import UserAdminCardPermission, UserModuleRole
    from app.models.booking import BookingFormRole, BookingFormRoleUser, BookingForm
    from flask import jsonify
    
    user = User.query.get_or_404(user_id)
    
    # Prüfe ob JSON-Format angefordert wird
    if request.args.get('format') == 'json':
        # Lade Modul-Rollen
        module_roles = {}
        user_module_roles = UserModuleRole.query.filter_by(user_id=user.id).all()
        for role in user_module_roles:
            module_roles[role.module_key] = role.has_access
        
        # Lade Buchungsrollen
        from sqlalchemy.orm import joinedload
        booking_roles = []
        all_booking_roles = BookingFormRole.query.options(joinedload(BookingFormRole.form)).join(BookingForm).all()
        assigned_role_ids = {
            row[0]
            for row in db.session.query(BookingFormRoleUser.role_id)
            .filter_by(user_id=user.id)
            .all()
        }
        for role in all_booking_roles:
            booking_roles.append({
                'role_id': role.id,
                'role_name': role.role_name,
                'form_id': role.form_id,
                'form_title': role.form.title,
                'form_is_active': role.form.is_active,
                'is_required': role.is_required,
                'is_assigned': role.id in assigned_role_ids
            })
        
        # Lade E-Mail-Berechtigungen
        email_permissions = None
        email_perm = EmailPermission.query.filter_by(user_id=user.id).first()
        if email_perm:
            email_permissions = {
                'can_read': email_perm.can_read,
                'can_send': email_perm.can_send
            }
        
        from app.models.file import Folder, UserFolderAccess
        from app.models.team import Team

        admin_cards = [
            p.card_key
            for p in UserAdminCardPermission.query.filter_by(user_id=user.id).all()
        ]

        folder_access = [
            {'folder_id': r.folder_id, 'permission': r.permission}
            for r in UserFolderAccess.query.filter_by(user_id=user.id).all()
        ]
        all_folders = (
            Folder.query.filter(
                Folder.deleted_at.is_(None),
                Folder.is_personal_root.is_(False),
                Folder.is_team_root.is_(False),
            )
            .order_by(Folder.name)
            .all()
        )
        Folder.prefetch_paths(all_folders)
        team_ids = {f.team_id for f in all_folders if f.team_id}
        team_names = {
            t.id: t.name for t in Team.query.filter(Team.id.in_(list(team_ids))).all()
        } if team_ids else {}
        available_folders = sorted(
            [
                {
                    'id': f.id,
                    'name': f.name,
                    'path': f.path,
                    'space': f.space or 'public',
                    'team_name': team_names.get(f.team_id),
                }
                for f in all_folders
            ],
            key=lambda item: (item['space'], (item['path'] or '').casefold()),
        )

        return jsonify({
            'has_full_access': user.has_full_access,
            'is_admin': bool(user.is_admin),
            'is_guest': bool(getattr(user, 'is_guest', False)),
            'can_access_public': bool(getattr(user, 'can_access_public', True)),
            'can_access_team': bool(getattr(user, 'can_access_team', True)),
            'can_access_private': bool(getattr(user, 'can_access_private', True)),
            'files_folder_restricted': bool(getattr(user, 'files_folder_restricted', False)),
            'folder_access': folder_access,
            'available_folders': available_folders,
            'module_roles': module_roles,
            'booking_roles': booking_roles,
            'email_permissions': email_permissions,
            'can_borrow': user.can_borrow,
            'admin_cards': admin_cards,
        })
    
    # HTML-Ansicht (falls benötigt)
    return redirect(url_for('settings.admin_users'))


@settings_bp.route('/admin/roles/user/<int:user_id>/update', methods=['POST'])
@login_required
def admin_roles_user_update(user_id):
    """Aktualisiere Rollen für einen bestimmten Benutzer (admin only)."""
    if not has_admin_card_access(current_user, 'admin_users'):
        from flask import jsonify
        return jsonify({'success': False, 'error': 'Nicht autorisiert'}), 403
    
    from app.models.role import UserAdminCardPermission, UserModuleRole
    from app.models.booking import BookingFormRoleUser
    from flask import jsonify
    
    user = User.query.get_or_404(user_id)
    
    # Super-Admins können nicht geändert werden
    if user.is_super_admin:
        return jsonify({'success': False, 'error': 'Hauptadministrator-Rollen können nicht geändert werden'}), 400
    
    try:
        # Aktualisiere Vollzugriff
        user.has_full_access = request.form.get('has_full_access') == 'on'
        user.can_access_public = request.form.get('can_access_public') == 'on'
        user.can_access_team = request.form.get('can_access_team') == 'on'
        user.can_access_private = request.form.get('can_access_private') == 'on'
        
        # Liste aller Module
        all_modules = [
            'module_chat',
            'module_files',
            'module_calendar',
            'module_events',
            'module_email',
            'module_contacts',
            'module_credentials',
            'module_manuals',
            'module_inventory',
            'module_wiki',
            'module_booking',
            'module_music',
            'module_media_downloader',
            'module_file_converter',
            'module_assessment',
            'module_shortlinks',
            'module_kanban',
            'module_excalidraw',
            'module_canvas',
            'module_surveys',
            'module_protocols',
            'module_meetings',
            'module_duty_roster',
            'module_booking_personal',
            'module_helpers',
            'module_todos',
            'module_keys',
        ]
        
        # Aktualisiere Modul-Rollen
        from app.models.file import Folder, UserFolderAccess

        is_folder_restricted = (
            (not user.has_full_access)
            and (not getattr(user, 'is_guest', False))
            and (request.form.get('files_folder_restricted') == 'on')
        )
        user.files_folder_restricted = is_folder_restricted

        if not user.has_full_access:
            # Lösche alle bestehenden Modul-Rollen
            UserModuleRole.query.filter_by(user_id=user.id).delete()
            
            # Erstelle neue Modul-Rollen
            for module_key in all_modules:
                if module_key == 'module_files' and is_folder_restricted:
                    continue
                if request.form.get(module_key) == 'on':
                    role = UserModuleRole(
                        user_id=user.id,
                        module_key=module_key,
                        has_access=True
                    )
                    db.session.add(role)
        else:
            # Bei Vollzugriff: Lösche alle Modul-Rollen
            UserModuleRole.query.filter_by(user_id=user.id).delete()

        UserFolderAccess.query.filter_by(user_id=user.id).delete()
        if is_folder_restricted:
            raw_folder_ids = request.form.getlist('folder_access_id')
            parsed_ids = []
            for raw_fid in raw_folder_ids:
                try:
                    fid = int(raw_fid)
                except (TypeError, ValueError):
                    continue
                if fid not in parsed_ids:
                    parsed_ids.append(fid)
            if parsed_ids:
                valid_folders = {
                    f.id
                    for f in Folder.query.filter(
                        Folder.id.in_(parsed_ids),
                        Folder.deleted_at.is_(None),
                        Folder.is_personal_root.is_(False),
                    ).all()
                }
                for fid in parsed_ids:
                    if fid not in valid_folders:
                        continue
                    perm = (request.form.get(f'folder_access_perm_{fid}') or 'view').strip().lower()
                    if perm not in ('view', 'edit'):
                        perm = 'view'
                    db.session.add(UserFolderAccess(
                        user_id=user.id,
                        folder_id=fid,
                        permission=perm,
                        created_by=current_user.id,
                    ))
        
        # Aktualisiere E-Mail-Berechtigungen
        email_can_read = request.form.get('email_can_read') == 'on'
        email_can_send = request.form.get('email_can_send') == 'on'
        
        email_perm = EmailPermission.query.filter_by(user_id=user.id).first()
        if email_can_read or email_can_send:
            if not email_perm:
                email_perm = EmailPermission(user_id=user.id, can_read=email_can_read, can_send=email_can_send)
                db.session.add(email_perm)
            else:
                email_perm.can_read = email_can_read
                email_perm.can_send = email_can_send
        else:
            # Wenn beide deaktiviert sind, lösche die Berechtigung
            if email_perm:
                db.session.delete(email_perm)
        
        # Aktualisiere Leihrechte
        user.can_borrow = request.form.get('can_borrow') == 'on'
        
        # Aktualisiere Buchungsrollen
        # Lösche alle bestehenden Buchungsrollen-Zuordnungen
        BookingFormRoleUser.query.filter_by(user_id=user.id).delete()
        
        # Füge neue Buchungsrollen-Zuordnungen hinzu
        booking_role_ids = request.form.getlist('booking_role')
        for role_id in booking_role_ids:
            try:
                role_id_int = int(role_id)
                assignment = BookingFormRoleUser(
                    role_id=role_id_int,
                    user_id=user.id
                )
                db.session.add(assignment)
            except ValueError:
                continue  # Ignoriere ungültige IDs
        
        # Limitierter Admin-Zugriff (nur durch Voll-Admins änderbar, nicht für Gäste)
        if current_user.is_admin and not getattr(user, 'is_guest', False):
            UserAdminCardPermission.query.filter_by(user_id=user.id).delete()
            if not user.is_admin:
                allowed_card_set = set(ALL_ADMIN_CARD_KEYS)
                seen_cards = set()
                for card_key in request.form.getlist('admin_card'):
                    card_key = (card_key or '').strip()
                    if card_key in allowed_card_set and card_key not in seen_cards:
                        seen_cards.add(card_key)
                        db.session.add(UserAdminCardPermission(user_id=user.id, card_key=card_key))

        db.session.commit()
        return jsonify({'success': True})
    
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Fehler beim Aktualisieren der Rollen: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@settings_bp.route('/admin/roles/default', methods=['GET', 'POST'])
@login_required
def admin_roles_default():
    """Konfiguriere Standardrollen für neue Benutzer (admin only)."""
    if not has_admin_card_access(current_user, 'admin_users'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    import json
    
    # Liste aller Module
    all_modules = [
        ('module_chat', 'Chat'),
        ('module_files', 'Dateien'),
        ('module_calendar', 'Kalender'),
        ('module_events', 'Veranstaltungen'),
        ('module_email', 'E-Mail'),
        ('module_contacts', 'Kontakte'),
        ('module_credentials', 'Zugangsdaten'),
        ('module_manuals', 'Anleitungen'),
        ('module_inventory', 'Lagerverwaltung'),
        ('module_wiki', 'Wiki'),
        ('module_booking', 'Raumbuchung'),
        ('module_music', 'Musik'),
        ('module_media_downloader', 'Media Downloader'),
        ('module_file_converter', 'Dateikonverter'),
        ('module_assessment', 'Bewertung'),
        ('module_shortlinks', 'Kurzlinks'),
        ('module_kanban', 'Kanban'),
        ('module_excalidraw', 'Excalidraw'),
        ('module_canvas', 'Canvas'),
        ('module_surveys', 'Umfragen'),
        ('module_protocols', 'Protokollführung'),
        ('module_meetings', 'Meetings'),
        ('module_duty_roster', 'Dienstplan'),
        ('module_booking_personal', 'Booking'),
        ('module_helpers', 'Helferverwaltung'),
        ('module_todos', 'ToDos'),
        ('module_keys', 'Schlüsselverwaltung'),
    ]
    
    from app.utils.access_control import load_default_module_roles, _roles_flag_enabled

    if request.method == 'POST':
        # Sammle Standardrollen-Einstellungen
        default_roles = {
            'full_access': request.form.get('default_full_access') == 'on',
            'can_access_public': request.form.get('default_can_access_public') == 'on',
            'can_access_team': request.form.get('default_can_access_team') == 'on',
            'can_access_private': request.form.get('default_can_access_private') == 'on',
        }
        
        # Modulspezifische Rollen (auch bei Vollzugriff mitspeichern, damit Umschalten Werte behält)
        for module_key, _ in all_modules:
            default_roles[module_key] = request.form.get(f'default_{module_key}') == 'on'
        
        # Speichere in SystemSettings
        default_roles_setting = SystemSettings.query.filter_by(key='default_module_roles').first()
        if default_roles_setting:
            default_roles_setting.value = json.dumps(default_roles)
        else:
            default_roles_setting = SystemSettings(
                key='default_module_roles',
                value=json.dumps(default_roles),
                description='Standardrollen für neue Benutzer'
            )
            db.session.add(default_roles_setting)
        
        db.session.commit()
        flash(translate('settings.admin.roles.flash_default_saved'), 'success')
        return redirect(url_for('settings.admin_roles_default'))
    
    # GET: Lade aktuelle Standardrollen (Fallback: Vollzugriff)
    raw_roles = load_default_module_roles()
    default_roles = {
        'full_access': _roles_flag_enabled(raw_roles.get('full_access', True)),
        'can_access_public': _roles_flag_enabled(raw_roles.get('can_access_public', True)),
        'can_access_team': _roles_flag_enabled(raw_roles.get('can_access_team', True)),
        'can_access_private': _roles_flag_enabled(raw_roles.get('can_access_private', True)),
    }
    for module_key, _ in all_modules:
        default_roles[module_key] = _roles_flag_enabled(raw_roles.get(module_key, False))
    
    return render_template('settings/admin_roles_default.html', 
                         default_roles=default_roles,
                         all_modules=all_modules)


@settings_bp.route('/admin/booking-forms')
@login_required
def booking_forms():
    """Booking forms management (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm
    forms = BookingForm.query.order_by(BookingForm.created_at.desc()).all()
    
    return render_template('booking/admin/forms.html', forms=forms)


@settings_bp.route('/admin/booking-forms/create', methods=['GET', 'POST'])
@login_required
def booking_form_create():
    """Create a new booking form (admin only) — opens full editor in one step."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.booking import BookingForm

    # Ein Schritt: Entwurf anlegen und direkt in den vollen Editor.
    form = BookingForm(
        title=translate('settings.admin.booking_forms.draft_title'),
        description=None,
        archive_days=30,
        enable_mailbox=False,
        enable_shared_folder=False,
        created_by=current_user.id,
        is_active=True,
    )
    db.session.add(form)
    db.session.commit()
    return redirect(url_for('settings.booking_form_edit', form_id=form.id, new=1))


@settings_bp.route('/admin/booking-forms/<int:form_id>/edit', methods=['GET', 'POST'])
@login_required
def booking_form_edit(form_id):
    """Edit a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.booking import BookingForm, BookingFormField

    form = BookingForm.query.get_or_404(form_id)
    is_new = request.args.get('new') == '1'

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        pdf_application_text = request.form.get('pdf_application_text', '').strip()
        pdf_footer_text = request.form.get('pdf_footer_text', '').strip()
        archive_days = int(request.form.get('archive_days', 30) or 30)
        enable_mailbox = request.form.get('enable_mailbox') == 'on'
        enable_shared_folder = request.form.get('enable_shared_folder') == 'on'
        is_active = request.form.get('is_active') == 'on'

        if not title:
            flash(translate('settings.admin.booking_forms.flash_title_required'), 'danger')
            fields = BookingFormField.query.filter_by(form_id=form_id).order_by(BookingFormField.field_order).all()
            from app.models.booking import BookingRoom
            all_rooms = BookingRoom.query.order_by(BookingRoom.name).all()
            return render_template(
                'booking/admin/form_edit.html',
                form=form,
                all_rooms=all_rooms,
                fields=fields,
                all_users=User.query.filter_by(is_active=True).all(),
                is_new=is_new,
            )

        form.title = title
        form.description = description or None
        form.pdf_application_text = pdf_application_text or None
        form.pdf_footer_text = pdf_footer_text or None
        form.archive_days = archive_days
        form.enable_mailbox = enable_mailbox
        form.enable_shared_folder = enable_shared_folder
        form.is_active = is_active
        room_id_raw = request.form.get('room_id')
        form.room_id = int(room_id_raw) if room_id_raw and room_id_raw.isdigit() else None
        form.allow_room_selection = request.form.get('allow_room_selection') == 'on'
        allowed_rooms = request.form.getlist('allowed_room_ids[]')
        form.set_allowed_rooms(allowed_rooms)

        db.session.commit()
        flash(translate('settings.admin.booking_forms.flash_form_updated', title=title), 'success')
        return _settings_redirect('settings.booking_forms')

    fields = BookingFormField.query.filter_by(form_id=form_id).order_by(BookingFormField.field_order).all()
    from app.models.booking import BookingRoom
    all_rooms = BookingRoom.query.order_by(BookingRoom.name).all()
    return render_template(
        'booking/admin/form_edit.html',
        form=form,
        all_rooms=all_rooms,
        fields=fields,
        all_users=User.query.filter_by(is_active=True).all(),
        is_new=is_new,
    )


@settings_bp.route('/admin/booking-forms/<int:form_id>/delete', methods=['POST'])
@login_required
def booking_form_delete(form_id):
    """Delete a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm
    
    form = BookingForm.query.get_or_404(form_id)
    title = form.title
    
    db.session.delete(form)
    db.session.commit()
    
    flash(translate('settings.admin.booking_forms.flash_form_deleted', title=title), 'success')
    return _settings_redirect('settings.booking_forms')


@settings_bp.route('/admin/booking-forms/<int:form_id>/secondary-logo/upload', methods=['POST'])
@login_required
def booking_secondary_logo_upload(form_id):
    """Upload secondary logo for booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm
    
    form = BookingForm.query.get_or_404(form_id)
    
    if 'logo' not in request.files:
        flash('Keine Datei ausgewählt.', 'danger')
        return redirect(url_for('settings.booking_form_edit', form_id=form_id))
    
    file = request.files['logo']
    if file.filename == '':
        flash('Keine Datei ausgewählt.', 'danger')
        return redirect(url_for('settings.booking_form_edit', form_id=form_id))
    
    # Validate file type (kein SVG wegen XSS-Risiko)
    allowed_extensions = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
    if '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in allowed_extensions:
        # Validate file size (5MB limit)
        file.seek(0, 2)  # Seek to end
        file_size = file.tell()
        file.seek(0)  # Reset to beginning
        
        max_size = 5 * 1024 * 1024  # 5MB in bytes
        if file_size > max_size:
            flash(f'Logo ist zu groß. Maximale Größe: 5MB. Ihre Datei: {file_size / (1024*1024):.1f}MB', 'danger')
            return redirect(url_for('settings.booking_form_edit', form_id=form_id))

        from app.utils.upload_scanner import scan_uploaded_file
        scan_res = scan_uploaded_file(file, file.filename, strict_content_match=True, require_image=True)
        if not scan_res.clean:
            flash(scan_res.reason or 'Logo wurde aus Sicherheitsgründen abgelehnt.', 'danger')
            return redirect(url_for('settings.booking_form_edit', form_id=form_id))
        
        # Create filename with timestamp
        filename = secure_filename(file.filename)
        timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        filename = f"secondary_logo_{form_id}_{timestamp}_{filename}"
        
        # Ensure upload directory exists
        project_root = os.path.dirname(current_app.root_path)
        upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'booking_forms', str(form_id))
        os.makedirs(upload_dir, exist_ok=True)
        
        # Delete old logo if exists
        if form.secondary_logo_path:
            old_path = os.path.join(project_root, form.secondary_logo_path)
            if os.path.exists(old_path):
                try:
                    os.remove(old_path)
                except:
                    pass
        
        # Save file
        filepath = os.path.join(upload_dir, filename)
        file.save(filepath)
        
        # Update form with relative path
        relative_path = os.path.join('booking_forms', str(form_id), filename).replace('\\', '/')
        form.secondary_logo_path = relative_path
        db.session.commit()
        
        flash('Optionales 2. Logo wurde erfolgreich hochgeladen.', 'success')
    else:
        flash('Ungültiger Dateityp. Erlaubt: PNG, JPG, JPEG, GIF, WEBP', 'danger')
    
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/secondary-logo/delete', methods=['POST'])
@login_required
def booking_secondary_logo_delete(form_id):
    """Delete secondary logo for booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm
    
    form = BookingForm.query.get_or_404(form_id)
    
    if form.secondary_logo_path:
        project_root = os.path.dirname(current_app.root_path)
        filepath = os.path.join(project_root, form.secondary_logo_path)
        
        if os.path.exists(filepath):
            try:
                os.remove(filepath)
            except:
                pass
        
        form.secondary_logo_path = None
        db.session.commit()
        flash('Optionales 2. Logo wurde gelöscht.', 'success')
    else:
        flash('Kein Logo vorhanden.', 'warning')
    
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/secondary-logo/<path:filename>')
@login_required
def booking_secondary_logo(form_id, filename):
    """Serve secondary logo for booking form."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        abort(403)
    
    try:
        import mimetypes
        from urllib.parse import unquote
        from app.utils.upload_scanner import matches_safe_inline_magic
        filename = unquote(filename)
        
        project_root = os.path.dirname(current_app.root_path)
        directory = os.path.abspath(os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'booking_forms', str(form_id)))
        full_path = os.path.abspath(os.path.join(directory, filename))
        
        if os.path.commonpath([directory, full_path]) != directory or not os.path.isfile(full_path):
            abort(404)

        guessed_mime = (mimetypes.guess_type(full_path)[0] or 'application/octet-stream').lower()
        safe_inline_image = (
            guessed_mime in {'image/png', 'image/jpeg', 'image/jpg', 'image/gif', 'image/webp'}
            and matches_safe_inline_magic(full_path, guessed_mime)
        )
        rel_path = os.path.relpath(full_path, directory).replace('\\', '/')
        resp = send_from_directory(
            directory,
            rel_path,
            as_attachment=not safe_inline_image,
            mimetype=guessed_mime if safe_inline_image else 'application/octet-stream',
        )
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        return resp
    except FileNotFoundError:
        abort(404)


@settings_bp.route('/admin/booking-forms/<int:form_id>/fields/add', methods=['POST'])
@login_required
def booking_field_add(form_id):
    """Add a field to a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm, BookingFormField
    
    form = BookingForm.query.get_or_404(form_id)
    
    field_type = request.form.get('field_type', '').strip()
    field_label = request.form.get('field_label', '').strip()
    field_name = request.form.get('field_name', '').strip()
    placeholder = request.form.get('placeholder', '').strip()
    is_required = request.form.get('is_required') == 'on'
    field_options = request.form.get('field_options', '').strip()
    
    if not field_label:
        flash(translate('settings.admin.booking_forms.flash_field_label_required'), 'danger')
        return redirect(url_for('settings.booking_form_edit', form_id=form_id))
    
    # Generate field_name if not provided
    if not field_name:
        import re
        field_name = re.sub(r'[^a-zA-Z0-9_]', '_', field_label.lower())
        field_name = re.sub(r'_+', '_', field_name)
    
    # Get max field_order
    max_order = db.session.query(db.func.max(BookingFormField.field_order)).filter_by(form_id=form_id).scalar() or 0
    
    # Parse options for select/checkbox fields
    options_json = None
    if field_type in ['select', 'checkbox'] and field_options:
        options = [opt.strip() for opt in field_options.split('\n') if opt.strip()]
        if options:
            import json
            options_json = json.dumps(options)
    
    field = BookingFormField(
        form_id=form_id,
        field_type=field_type,
        field_name=field_name,
        field_label=field_label,
        placeholder=placeholder or None,
        is_required=is_required,
        field_order=max_order + 1,
        field_options=options_json
    )
    
    db.session.add(field)
    db.session.commit()
    
    flash(translate('settings.admin.booking_forms.flash_field_added', label=field_label), 'success')
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/fields/<int:field_id>/edit', methods=['POST'])
@login_required
def booking_field_edit(form_id, field_id):
    """Edit a field on a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.booking import BookingForm, BookingFormField
    import json
    import re

    BookingForm.query.get_or_404(form_id)
    field = BookingFormField.query.filter_by(id=field_id, form_id=form_id).first_or_404()

    field_type = request.form.get('field_type', '').strip() or field.field_type
    field_label = request.form.get('field_label', '').strip()
    field_name = request.form.get('field_name', '').strip()
    placeholder = request.form.get('placeholder', '').strip()
    is_required = request.form.get('is_required') == 'on'
    field_options = request.form.get('field_options', '').strip()

    if not field_label:
        flash(translate('settings.admin.booking_forms.flash_field_label_required'), 'danger')
        return redirect(url_for('settings.booking_form_edit', form_id=form_id))

    if not field_name:
        field_name = re.sub(r'[^a-zA-Z0-9_]', '_', field_label.lower())
        field_name = re.sub(r'_+', '_', field_name)

    options_json = None
    if field_type in ['select', 'checkbox'] and field_options:
        options = [opt.strip() for opt in field_options.split('\n') if opt.strip()]
        if options:
            options_json = json.dumps(options)

    field.field_type = field_type
    field.field_label = field_label
    field.field_name = field_name
    field.placeholder = placeholder or None
    field.is_required = is_required
    field.field_options = options_json

    db.session.commit()
    flash(translate('settings.admin.booking_forms.flash_field_updated', label=field_label), 'success')
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/fields/<int:field_id>/delete', methods=['POST'])
@login_required
def booking_field_delete(form_id, field_id):
    """Delete a field from a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm, BookingFormField
    
    form = BookingForm.query.get_or_404(form_id)
    field = BookingFormField.query.filter_by(id=field_id, form_id=form_id).first_or_404()
    
    field_label = field.field_label
    db.session.delete(field)
    db.session.commit()
    
    flash(translate('settings.admin.booking_forms.flash_field_deleted', label=field_label), 'success')
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/roles/create', methods=['POST'])
@login_required
def booking_role_create(form_id):
    """Create a role for a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm, BookingFormRole
    
    form = BookingForm.query.get_or_404(form_id)
    
    role_name = request.form.get('role_name', '').strip()
    is_required = request.form.get('is_required') == 'on'
    
    if not role_name:
        flash(translate('settings.admin.booking_forms.flash_role_name_required'), 'danger')
        return redirect(url_for('settings.booking_form_edit', form_id=form_id))
    
    # Get max role_order
    max_order = db.session.query(db.func.max(BookingFormRole.role_order)).filter_by(form_id=form_id).scalar() or 0
    
    role = BookingFormRole(
        form_id=form_id,
        role_name=role_name,
        is_required=is_required,
        role_order=max_order + 1
    )
    
    db.session.add(role)
    db.session.commit()
    
    flash(translate('settings.admin.booking_forms.flash_role_added', name=role_name), 'success')
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/roles/<int:role_id>/edit', methods=['POST'])
@login_required
def booking_role_edit(form_id, role_id):
    """Edit a role for a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm, BookingFormRole
    
    form = BookingForm.query.get_or_404(form_id)
    role = BookingFormRole.query.filter_by(id=role_id, form_id=form_id).first_or_404()
    
    role_name = request.form.get('role_name', '').strip()
    is_required = request.form.get('is_required') == 'on'
    
    if not role_name:
        flash(translate('settings.admin.booking_forms.flash_role_name_required'), 'danger')
        return redirect(url_for('settings.booking_form_edit', form_id=form_id))
    
    role.role_name = role_name
    role.is_required = is_required
    
    db.session.commit()
    
    flash(translate('settings.admin.booking_forms.flash_role_updated'), 'success')
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/roles/<int:role_id>/delete', methods=['POST'])
@login_required
def booking_role_delete(form_id, role_id):
    """Delete a role from a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm, BookingFormRole
    
    form = BookingForm.query.get_or_404(form_id)
    role = BookingFormRole.query.filter_by(id=role_id, form_id=form_id).first_or_404()
    
    role_name = role.role_name
    db.session.delete(role)
    db.session.commit()
    
    flash(translate('settings.admin.booking_forms.flash_role_deleted'), 'success')
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/roles/<int:role_id>/users/add', methods=['POST'])
@login_required
def booking_role_user_add(form_id, role_id):
    """Add users to a role for a booking form (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    from app.models.booking import BookingForm, BookingFormRole, BookingFormRoleUser
    
    form = BookingForm.query.get_or_404(form_id)
    role = BookingFormRole.query.filter_by(id=role_id, form_id=form_id).first_or_404()
    
    # Get selected user IDs
    user_ids = request.form.getlist('user_ids')
    user_ids = [int(uid) for uid in user_ids if uid.isdigit()]
    
    # Remove all existing users from this role
    BookingFormRoleUser.query.filter_by(role_id=role_id).delete()
    
    # Add selected users
    valid_user_ids = (
        {
            u.id
            for u in User.query.filter(
                User.id.in_(user_ids),
                User.is_active.is_(True),
            ).all()
        }
        if user_ids else set()
    )
    for user_id in dict.fromkeys(user_ids):
        if user_id in valid_user_ids:
            db.session.add(BookingFormRoleUser(role_id=role_id, user_id=user_id))
    
    db.session.commit()
    
    flash(f'Benutzer für Rolle "{role.role_name}" wurden aktualisiert.', 'success')
    return redirect(url_for('settings.booking_form_edit', form_id=form_id))


@settings_bp.route('/admin/booking-forms/<int:form_id>/roles', methods=['GET'])
@login_required
def booking_roles(form_id):
    """Get roles for a booking form as JSON (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        from flask import jsonify
        return jsonify({'error': 'Unauthorized'}), 403
    
    from app.models.booking import BookingForm, BookingFormRole
    from flask import jsonify
    
    form = BookingForm.query.get_or_404(form_id)
    
    roles = []
    for role in form.roles:
        roles.append({
            'id': role.id,
            'role_name': role.role_name,
            'is_required': role.is_required,
            'role_order': role.role_order,
            'users': [{'id': u.user_id, 'full_name': u.user.full_name} for u in role.users]
        })
    
    return jsonify({'roles': roles})


@settings_bp.route('/admin/events', methods=['GET', 'POST'])
@login_required
def admin_events_settings():
    """Veranstaltungs-Einstellungen und benutzerdefinierte Felder (admin only)."""
    if not has_admin_card_access(current_user, 'admin_events'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.event import EventCustomField, EventCustomFieldValue

    if request.method == 'POST':
        action = request.form.get('action', '').strip()

        if action == 'add_field':
            label = request.form.get('label', '').strip()
            category = request.form.get('category', 'Allgemein').strip() or 'Allgemein'
            field_type = request.form.get('field_type', 'text').strip()
            placeholder = request.form.get('placeholder', '').strip()
            options_raw = request.form.get('options', '').strip()

            if not label:
                flash('Bitte einen Feldnamen angeben.', 'danger')
            else:
                max_pos = db.session.query(func.max(EventCustomField.position)).scalar() or 0
                options_val = None
                if field_type == 'select' and options_raw:
                    lines = [opt.strip() for opt in options_raw.replace(',', '\n').splitlines() if opt.strip()]
                    options_val = json.dumps(lines, ensure_ascii=False)

                field = EventCustomField(
                    label=label,
                    category=category,
                    field_type=field_type,
                    placeholder=placeholder or None,
                    options=options_val,
                    position=max_pos + 10,
                    is_active=True
                )
                db.session.add(field)
                db.session.commit()
                flash(f'Benutzerdefiniertes Feld „{label}“ erfolgreich angelegt.', 'success')

        elif action == 'edit_field':
            field_id = request.form.get('field_id', type=int)
            field = db.session.get(EventCustomField, field_id) if field_id else None
            if not field:
                flash('Feld nicht gefunden.', 'danger')
                return redirect(url_for('settings.admin_events_settings'))
            label = request.form.get('label', '').strip()
            category = request.form.get('category', 'Allgemein').strip() or 'Allgemein'
            field_type = request.form.get('field_type', field.field_type).strip()
            placeholder = request.form.get('placeholder', '').strip()
            options_raw = request.form.get('options', '').strip()

            if label:
                field.label = label
            field.category = category
            field.field_type = field_type
            field.placeholder = placeholder or None
            if field_type == 'select' and options_raw:
                lines = [opt.strip() for opt in options_raw.replace(',', '\n').splitlines() if opt.strip()]
                field.options = json.dumps(lines, ensure_ascii=False)
            elif field_type != 'select':
                field.options = None

            db.session.commit()
            flash(f'Feld „{field.label}“ aktualisiert.', 'success')

        elif action == 'delete_field':
            field_id = request.form.get('field_id', type=int)
            field = db.session.get(EventCustomField, field_id) if field_id else None
            if field:
                name = field.label
                db.session.delete(field)
                db.session.commit()
                flash(f'Feld „{name}“ gelöscht.', 'success')

        elif action == 'load_defaults':
            defaults = [
                # Kategorie: Allgemein (inkl. Vorverkauf & Sicherheit)
                ('EPISODE', 'number', '1', None, 'Allgemein'),
                ('ALTERSBESCHRÄNKUNG', 'select', 'Auswählen...', ['Keine', 'Ab 16', 'Ab 18', 'Familienfreundlich'], 'Allgemein'),
                ('AK', 'text', 'AK hinzufügen ...', None, 'Allgemein'),
                ('VVK', 'text', 'VVK hinzufügen ...', None, 'Allgemein'),
                ('VVK VIA T4G?', 'checkbox', None, None, 'Allgemein'),
                ('ANZAHL SECU', 'number', 'ANZAHL SECU...', None, 'Allgemein'),
                ('SECU BESTELLT?', 'checkbox', None, None, 'Allgemein'),
                # Kategorie: Personal & Gewerke
                ('VA LEITUNG', 'person', 'Auswählen ...', None, 'Personal & Gewerke'),
                ('GASTRO', 'person', 'Auswählen ...', None, 'Personal & Gewerke'),
                ('AWARENESS AP', 'person', 'AWARENESS AP...', None, 'Personal & Gewerke'),
                ('TECH SUPPORT ALL', 'text', 'TECH SUPPORT ALL...', None, 'Personal & Gewerke'),
                ('OPERATOR LICHT', 'text', 'OPERATOR LICHT...', None, 'Personal & Gewerke'),
                ('GARDEROBE', 'text', 'GARDEROBE hinzufügen...', None, 'Personal & Gewerke'),
                ('EINLASS', 'text', 'EINLASS hinzufügen...', None, 'Personal & Gewerke'),
                # Kategorie: Besonderheiten & Notizen
                ('BESONDERHEITEN TON', 'textarea', 'BESONDERHEITEN TON...', None, 'Besonderheiten & Notizen'),
                ('BESONDERHEITEN LICHT', 'textarea', 'BESONDERHEITEN LICHT...', None, 'Besonderheiten & Notizen'),
                ('BESONDERHEITEN GASTRO', 'textarea', 'BESONDERHEITEN GASTRO...', None, 'Besonderheiten & Notizen'),
            ]
            added = 0
            existing_labels = {f.label.upper() for f in EventCustomField.query.all()}
            for idx, (lbl, ftype, ph, opts, cat) in enumerate(defaults):
                if lbl.upper() not in existing_labels:
                    opt_val = json.dumps(opts, ensure_ascii=False) if opts else None
                    db.session.add(EventCustomField(
                        label=lbl,
                        category=cat,
                        field_type=ftype,
                        placeholder=ph,
                        options=opt_val,
                        position=(idx + 1) * 10,
                        is_active=True
                    ))
                    added += 1
            db.session.commit()
            flash(f'{added} Standard-Felder wurden angelegt.', 'success')

        return redirect(url_for('settings.admin_events_settings'))

    fields = EventCustomField.query.order_by(EventCustomField.position, EventCustomField.id).all()
    return render_template('settings/admin_events_settings.html', fields=fields)


@settings_bp.route('/admin/booking-rooms')
@login_required
def booking_rooms():
    """Room management (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.booking import BookingRoom
    rooms = BookingRoom.query.order_by(BookingRoom.name.asc()).all()
    return render_template('booking/admin/rooms.html', rooms=rooms)


def _save_booking_room_image(room, file):
    """Validiert, scannt und speichert ein Raumbild (ohne SVG)."""
    if not file or not file.filename or '.' not in file.filename:
        return
    allowed_exts = {'png', 'jpg', 'jpeg', 'webp'}
    if file.filename.rsplit('.', 1)[1].lower() not in allowed_exts:
        return
    file.seek(0, 2)
    file_size = file.tell()
    file.seek(0)
    if file_size > 5 * 1024 * 1024:
        return
    from app.utils.upload_scanner import scan_uploaded_file
    scan_res = scan_uploaded_file(file, file.filename, strict_content_match=True, require_image=True)
    if not scan_res.clean:
        return
    fname = secure_filename(file.filename)
    ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    filename = f"room_{room.id}_{ts}_{fname}"
    project_root = os.path.dirname(current_app.root_path)
    upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'booking_rooms', str(room.id))
    os.makedirs(upload_dir, exist_ok=True)
    filepath = os.path.join(upload_dir, filename)
    file.save(filepath)
    room.image_path = os.path.join('booking_rooms', str(room.id), filename).replace('\\', '/')


@settings_bp.route('/admin/booking-rooms/create', methods=['GET', 'POST'])
@login_required
def booking_room_create():
    """Create a new room (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.booking import BookingRoom, BookingForm
    from app.utils.booking_rooms import ensure_room_calendar

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip() or None
        location = request.form.get('location', '').strip() or None
        capacity_raw = request.form.get('capacity', '').strip()
        capacity = int(capacity_raw) if capacity_raw and capacity_raw.isdigit() else None
        color = request.form.get('color', '').strip() or '#4f46e5'
        default_form_id_raw = request.form.get('default_form_id', '').strip()
        default_form_id = int(default_form_id_raw) if default_form_id_raw and default_form_id_raw.isdigit() else None
        is_active = request.form.get('is_active') == 'on'

        if not name:
            flash('Bitte geben Sie einen Raumnamen ein.', 'danger')
            all_forms = BookingForm.query.order_by(BookingForm.title).all()
            return render_template('booking/admin/room_edit.html', room=None, all_forms=all_forms, is_new=True)

        room = BookingRoom(
            name=name,
            description=description,
            location=location,
            capacity=capacity,
            color=color,
            default_form_id=default_form_id,
            is_active=is_active,
        )
        db.session.add(room)
        db.session.flush()

        # Image Upload
        if 'image' in request.files:
            _save_booking_room_image(room, request.files['image'])

        ensure_room_calendar(room)
        db.session.commit()
        flash(f'Raum "{room.name}" wurde erfolgreich angelegt.', 'success')
        return _settings_redirect('settings.booking_rooms')

    all_forms = BookingForm.query.order_by(BookingForm.title).all()
    return render_template('booking/admin/room_edit.html', room=None, all_forms=all_forms, is_new=True)


@settings_bp.route('/admin/booking-rooms/<int:room_id>/edit', methods=['GET', 'POST'])
@login_required
def booking_room_edit(room_id):
    """Edit an existing room (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.booking import BookingRoom, BookingForm
    from app.utils.booking_rooms import ensure_room_calendar

    room = BookingRoom.query.get_or_404(room_id)

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip() or None
        location = request.form.get('location', '').strip() or None
        capacity_raw = request.form.get('capacity', '').strip()
        capacity = int(capacity_raw) if capacity_raw and capacity_raw.isdigit() else None
        color = request.form.get('color', '').strip() or '#4f46e5'
        default_form_id_raw = request.form.get('default_form_id', '').strip()
        default_form_id = int(default_form_id_raw) if default_form_id_raw and default_form_id_raw.isdigit() else None
        is_active = request.form.get('is_active') == 'on'

        if not name:
            flash('Bitte geben Sie einen Raumnamen ein.', 'danger')
            all_forms = BookingForm.query.order_by(BookingForm.title).all()
            return render_template('booking/admin/room_edit.html', room=room, all_forms=all_forms, is_new=False)

        room.name = name
        room.description = description
        room.location = location
        room.capacity = capacity
        room.color = color
        room.default_form_id = default_form_id
        room.is_active = is_active

        # Image Upload
        if 'image' in request.files:
            _save_booking_room_image(room, request.files['image'])

        ensure_room_calendar(room)
        db.session.commit()
        flash(f'Raum "{room.name}" wurde aktualisiert.', 'success')
        return _settings_redirect('settings.booking_rooms')

    all_forms = BookingForm.query.order_by(BookingForm.title).all()
    return render_template('booking/admin/room_edit.html', room=room, all_forms=all_forms, is_new=False)


@settings_bp.route('/admin/booking-rooms/<int:room_id>/delete', methods=['POST'])
@login_required
def booking_room_delete(room_id):
    """Delete room (admin only)."""
    if not has_admin_card_access(current_user, 'admin_booking'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.booking import BookingRoom
    room = BookingRoom.query.get_or_404(room_id)
    name = room.name
    # Soft delete / deactive or delete
    if room.requests:
        room.is_active = False
        db.session.commit()
        flash(f'Raum "{name}" besitzt bestehende Buchungen und wurde daher deaktiviert.', 'info')
    else:
        if room.calendar_id:
            from app.models.calendar import Calendar
            cal = Calendar.query.get(room.calendar_id)
            if cal:
                db.session.delete(cal)
        db.session.delete(room)
        db.session.commit()
        flash(f'Raum "{name}" wurde gelöscht.', 'success')

    return _settings_redirect('settings.booking_rooms')


@settings_bp.route('/admin/helpers', methods=['GET'])
@login_required
def admin_helpers_settings():
    """Admin-Einstellungen für das Modul Helferverwaltung innerhalb der Portal-Einstellungen."""
    if not has_admin_card_access(current_user, 'admin_helpers'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.email import Mailbox
    from app.models.helpers import HelperEvent
    from app.utils.helpers_seed import ensure_helper_schema

    ensure_helper_schema()

    events = HelperEvent.query.filter_by(is_active=True).order_by(HelperEvent.created_at.desc()).all()

    selected_id = request.args.get('event_id', type=int)
    current_event = (next((ev for ev in events if ev.id == selected_id), None) or events[0]) if events else None
    public_url = url_for('helpers.public_register', token=current_event.apply_token, _external=True) if current_event else ''
    mailboxes = Mailbox.query.filter_by(is_active=True).order_by(Mailbox.name.asc()).all()

    return render_template(
        'settings/admin_helpers_settings.html',
        events=events,
        current_event=current_event,
        public_url=public_url,
        mailboxes=mailboxes,
    )


@settings_bp.route('/admin/keys-settings', methods=['GET', 'POST'])
@login_required
def admin_keys_settings():
    """Admin settings for Key Management (liability notices & PDF letterhead)."""
    if not has_admin_card_access(current_user, 'admin_modules'):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.key_pdf import (
        DEFAULT_KEYS_LIABILITY_NOTICES,
        DEFAULT_KEYS_RETURN_NOTICES,
        KEYS_LIABILITY_NOTICES_KEY,
        KEYS_RETURN_NOTICES_KEY,
        get_keys_liability_notices,
        get_keys_return_notices,
    )
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    if request.method == 'POST':
        action = (request.form.get('action') or 'save').strip()
        row_issue = SystemSettings.query.filter_by(key=KEYS_LIABILITY_NOTICES_KEY).first()
        row_return = SystemSettings.query.filter_by(key=KEYS_RETURN_NOTICES_KEY).first()
        if action == 'reset':
            for row in (row_issue, row_return):
                if row:
                    db.session.delete(row)
            db.session.commit()
            invalidate_system_settings_cache()
            flash(translate('keys.settings.flash_reset'), 'success')
        else:
            for form_field, db_key, row, desc in (
                (
                    'liability_notices',
                    KEYS_LIABILITY_NOTICES_KEY,
                    row_issue,
                    'Konfigurierbare Warn- und Haftungshinweise für Schlüsselübergabe-Protokolle',
                ),
                (
                    'return_notices',
                    KEYS_RETURN_NOTICES_KEY,
                    row_return,
                    'Konfigurierbare Bestätigungs- und Hinweistexte für Schlüsselrückgabe-Protokolle',
                ),
            ):
                if form_field not in request.form:
                    continue
                raw_text = (request.form.get(form_field) or '').strip()
                cleaned_lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
                value = '\n'.join(cleaned_lines)
                if row:
                    row.value = value
                else:
                    db.session.add(SystemSettings(key=db_key, value=value, description=desc))
            db.session.commit()
            invalidate_system_settings_cache()
            flash(translate('keys.settings.flash_saved'), 'success')
        return redirect(url_for('settings.admin_keys_settings'))

    notices_text = '\n'.join(get_keys_liability_notices())
    return_notices_text = '\n'.join(get_keys_return_notices())
    default_notices_text = '\n'.join(DEFAULT_KEYS_LIABILITY_NOTICES)
    default_return_notices_text = '\n'.join(DEFAULT_KEYS_RETURN_NOTICES)
    return render_template(
        'settings/admin_keys_settings.html',
        notices_text=notices_text,
        return_notices_text=return_notices_text,
        default_notices_text=default_notices_text,
        default_return_notices_text=default_return_notices_text,
    )


@settings_bp.route('/admin/ai-assistant', methods=['GET', 'POST'])
@login_required
def admin_ai_settings():
    """Admin settings for the AI Assistant module."""
    if not (has_admin_card_access(current_user, 'admin_ai') or has_admin_card_access(current_user, 'admin_modules')):
        flash(translate('settings.admin.booking_forms.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    import json as _json
    from app.blueprints.settings._bp import _settings_save_response
    from app.utils.ai_providers import (
        AI_ACCESS_MODES,
        AI_LIMIT_METRICS,
        AI_PROVIDERS,
        AI_SCOPE_KEYS,
        SETTING_AI_ACCESS_MODE,
        SETTING_AI_ALLOWED_SCOPES,
        SETTING_AI_API_KEYS,
        SETTING_AI_CUSTOM_BASE_URL,
        SETTING_AI_FALLBACK_MODELS,
        SETTING_AI_FALLBACK_ORDER,
        SETTING_AI_FEEDBACK_EMAIL,
        SETTING_AI_LIMIT_METRIC,
        SETTING_AI_LIMIT_VALUE,
        SETTING_AI_EMAIL_BATCH_LIMIT,
        SETTING_AI_PROVIDER_LIMITS,
        SETTING_AI_MODEL,
        SETTING_AI_NAME,
        SETTING_AI_AVATAR,
        SETTING_AI_NOTICE_TEXT,
        SETTING_AI_PROVIDER,
        dump_encrypted_api_keys,
        get_ai_config,
        get_ai_usage_stats,
        reset_ai_usage_stats,
        scope_label_key,
        test_provider_connection,
    )
    from app.utils.bot_protection import upsert_setting
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    if request.method == 'POST':
        action = (request.form.get('action') or 'save').strip()
        if action == 'reset_usage':
            reset_ai_usage_stats()
            invalidate_system_settings_cache()
            return _settings_save_response(
                True,
                translate('ai_assistant.settings.usage_reset_ok'),
                'settings.admin_ai_settings',
            )

        cfg = get_ai_config(include_secrets=True)
        existing_keys = dict(cfg.get('all_api_keys') or {})

        provider = (request.form.get('ai_provider') or 'groq').strip().lower()
        if provider not in AI_PROVIDERS:
            provider = 'groq'
        model = (request.form.get('ai_model') or '').strip()
        custom_base_url = (request.form.get('ai_custom_base_url') or '').strip()
        access_mode = (request.form.get('ai_access_mode') or 'read_write').strip()
        if access_mode not in AI_ACCESS_MODES:
            access_mode = 'read_write'

        allowed_scopes = {
            key: (request.form.get(f'scope_{key}') == 'on')
            for key in AI_SCOPE_KEYS
        }
        notice_text = (request.form.get('ai_notice_text') or '').strip()[:2000]
        feedback_email = (request.form.get('ai_feedback_email') or '').strip()[:255]
        assistant_name = (request.form.get('ai_assistant_name') or '').strip()[:80]
        limit_metric = (request.form.get('ai_limit_metric') or 'tpd').strip().lower()
        if limit_metric not in AI_LIMIT_METRICS:
            limit_metric = 'tpd'
        try:
            limit_value = max(0, int(request.form.get('ai_limit_value') or 0))
        except (TypeError, ValueError):
            limit_value = 0

        avatar_filename = cfg.get('assistant_avatar') or ''
        if request.form.get('clear_ai_avatar') == 'on':
            avatar_filename = ''
        avatar_file = request.files.get('ai_assistant_avatar')
        if avatar_file and avatar_file.filename:
            import os as _os
            import secrets as _secrets
            from flask import current_app as _current_app
            from werkzeug.utils import secure_filename as _secure_filename

            ext = _os.path.splitext(_secure_filename(avatar_file.filename))[1].lower()
            if ext in ('.png', '.jpg', '.jpeg', '.webp', '.gif'):
                avatar_dir = _os.path.join(_current_app.instance_path, 'ai_avatars')
                _os.makedirs(avatar_dir, exist_ok=True)
                avatar_filename = f"ai_avatar_{_secrets.token_hex(6)}{ext}"
                avatar_file.save(_os.path.join(avatar_dir, avatar_filename))

        for prov_key in AI_PROVIDERS:
            if request.form.get(f'clear_key_{prov_key}') == 'on':
                existing_keys.pop(prov_key, None)
                continue
            new_key = (request.form.get(f'api_key_{prov_key}') or '').strip()
            if new_key:
                existing_keys[prov_key] = new_key

        fallback_order_list = [
            p.strip().lower()
            for p in (request.form.get('ai_fallback_order') or '').split(',')
            if p.strip().lower() in AI_PROVIDERS and request.form.get(f'fb_enabled_{p.strip().lower()}') == 'on'
        ]
        fallback_models_map = {}
        for prov_key in AI_PROVIDERS:
            m_val = (request.form.get(f'fb_model_{prov_key}') or '').strip()[:120]
            if m_val:
                fallback_models_map[prov_key] = m_val

        # If unified list has enabled providers, the first one is primary; otherwise keep explicit/configured fallback
        if fallback_order_list:
            provider = fallback_order_list[0]
            model = fallback_models_map.get(provider) or model or AI_PROVIDERS[provider]['default_model']
        elif not request.form.get('ai_provider'):
            first_configured = next((p for p in AI_PROVIDERS if existing_keys.get(p)), 'groq')
            provider = first_configured
            model = fallback_models_map.get(provider) or model or AI_PROVIDERS[provider]['default_model']
        elif not model and fallback_models_map.get(provider):
            model = fallback_models_map[provider]

        upsert_setting(SETTING_AI_PROVIDER, provider, 'Aktiver KI-Anbieter')
        upsert_setting(SETTING_AI_MODEL, model, 'KI-Modell')
        upsert_setting(SETTING_AI_CUSTOM_BASE_URL, custom_base_url, 'Eigene OpenAI-kompatible Base-URL')
        upsert_setting(SETTING_AI_API_KEYS, dump_encrypted_api_keys(existing_keys), 'Verschlüsselte KI-API-Schlüssel')
        upsert_setting(SETTING_AI_FALLBACK_ORDER, ','.join(fallback_order_list), 'KI-Fallback-Reihenfolge')
        upsert_setting(SETTING_AI_FALLBACK_MODELS, _json.dumps(fallback_models_map), 'KI-Fallback-Modelle')
        upsert_setting(SETTING_AI_ACCESS_MODE, access_mode, 'Zugriffslimit für KI-Assistent')
        upsert_setting(SETTING_AI_ALLOWED_SCOPES, _json.dumps(allowed_scopes), 'Erlaubte KI-Module')
        provider_limits_map = {}
        for prov_key in AI_PROVIDERS:
            pm = (request.form.get(f'limit_metric_{prov_key}') or '').strip().lower()
            pv_raw = request.form.get(f'limit_value_{prov_key}')
            if pm in AI_LIMIT_METRICS or pv_raw is not None:
                try:
                    pv = max(0, int(pv_raw or 0))
                except (TypeError, ValueError):
                    pv = 0
                provider_limits_map[prov_key] = {
                    'metric': pm if pm in AI_LIMIT_METRICS else 'tpd',
                    'value': pv,
                }

        upsert_setting(SETTING_AI_NOTICE_TEXT, notice_text, 'Hinweistext im KI-Assistenten')
        upsert_setting(SETTING_AI_FEEDBACK_EMAIL, feedback_email, 'Ziel-E-Mail für KI-Problem-Reports')
        try:
            email_batch_limit = max(1, min(200, int(request.form.get('ai_email_batch_limit') or 20)))
        except (TypeError, ValueError):
            email_batch_limit = 20
        upsert_setting(SETTING_AI_LIMIT_METRIC, limit_metric, 'KI-Tracking-Metrik')
        upsert_setting(SETTING_AI_LIMIT_VALUE, str(limit_value), 'KI-Limit-Wert')
        upsert_setting(SETTING_AI_EMAIL_BATCH_LIMIT, str(email_batch_limit), 'Max. E-Mails pro KI-Prüfung')
        if provider_limits_map:
            upsert_setting(SETTING_AI_PROVIDER_LIMITS, _json.dumps(provider_limits_map), 'KI-Limits pro Anbieter')
        upsert_setting(SETTING_AI_NAME, assistant_name, 'Name des KI-Assistenten')
        upsert_setting(SETTING_AI_AVATAR, avatar_filename, 'Profilbild des KI-Assistenten')
        db.session.commit()
        invalidate_system_settings_cache()

        if action == 'test':
            effective_model = model or AI_PROVIDERS[provider]['default_model']
            ok, msg = test_provider_connection(
                provider=provider,
                api_key=existing_keys.get(provider, ''),
                model=effective_model,
                base_url=custom_base_url,
            )
            if ok:
                flash(translate('ai_assistant.settings.test_ok', detail=msg), 'success')
            else:
                flash(translate('ai_assistant.settings.test_failed', error=msg), 'danger')
            return redirect(url_for('settings.admin_ai_settings'))
        return _settings_save_response(
            True,
            translate('settings.autosave.saved'),
            'settings.admin_ai_settings',
        )

    cfg = get_ai_config(include_secrets=False)
    usage = get_ai_usage_stats(cfg.get('limit_metric'), cfg.get('limit_value'))
    return render_template(
        'settings/admin_ai_settings.html',
        ai_cfg=cfg,
        ai_usage=usage,
        ai_providers=AI_PROVIDERS,
        ai_access_modes=AI_ACCESS_MODES,
        ai_scope_keys=AI_SCOPE_KEYS,
        ai_limit_metrics=AI_LIMIT_METRICS,
        scope_label_key=scope_label_key,
    )


@settings_bp.route('/admin/ai-assistant/models', methods=['POST'])
@login_required
def admin_ai_models():
    """Fetch available models for the selected provider (JSON)."""
    if not (has_admin_card_access(current_user, 'admin_ai') or has_admin_card_access(current_user, 'admin_modules')):
        return jsonify({'ok': False, 'error': translate('settings.admin.booking_forms.flash_unauthorized')}), 403

    from app.utils.ai_providers import AI_PROVIDERS, get_ai_config, list_provider_models

    data = request.get_json(silent=True) or {}
    provider = (data.get('provider') or 'groq').strip().lower()
    if provider not in AI_PROVIDERS:
        return jsonify({'ok': False, 'error': 'Unsupported provider'}), 400

    cfg = get_ai_config(include_secrets=True)
    typed_key = (data.get('api_key') or '').strip()
    effective_key = typed_key or (cfg.get('all_api_keys') or {}).get(provider, '')
    custom_base_url = (data.get('custom_base_url') or '').strip() or cfg.get('custom_base_url', '')

    ok, models, err = list_provider_models(provider, effective_key, base_url=custom_base_url)
    if not ok:
        return jsonify({'ok': False, 'models': [], 'error': err}), 400
    return jsonify({'ok': True, 'models': models})
