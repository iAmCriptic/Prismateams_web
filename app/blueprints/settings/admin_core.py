from flask import Blueprint, render_template, request, redirect, url_for, flash, send_from_directory, abort, current_app, send_file, g, after_this_request, jsonify
from flask_login import login_required, current_user
from app import db, limiter
from app.models.user import User
from app.models.email import EmailPermission
from app.models.settings import SystemSettings
from app.models.notification import NotificationSettings, ChatNotificationSettings, PushSubscription, NotificationLog
from app.models.chat import Chat, ChatMember
from app.models.whitelist import WhitelistEntry
from app.utils.notifications import get_or_create_notification_settings, sync_user_notification_flags
from app.utils.backup import (
    export_backup,
    import_backup,
    estimate_backup_sizes,
    SUPPORTED_CATEGORIES,
    CATEGORY_DEFINITIONS,
)
from werkzeug.utils import secure_filename
from datetime import datetime
from collections import defaultdict
import json
import os
import secrets
import tempfile
from app.utils.admin_cards import has_admin_card_access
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

@settings_bp.route('/admin/email-footer', methods=['GET', 'POST'])
@login_required
def admin_email_footer():
    """Configure email footer template (admin only)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    if request.method == 'POST':
        footer_template = request.form.get('footer_template', '').strip()
        
        # Save or update footer template
        existing = SystemSettings.query.filter_by(key='email_footer_template').first()
        if existing:
            existing.value = footer_template
        else:
            new_setting = SystemSettings(key='email_footer_template', value=footer_template)
            db.session.add(new_setting)
        
        db.session.commit()
        redirect_ep = 'settings.admin_email_module' if request.form.get('return_to') == 'module' else 'settings.admin_email_footer'
        return _settings_save_response(True, translate('settings.admin.email_footer.flash_saved'), redirect_ep)
    
    # Get current footer template
    footer_template = SystemSettings.query.filter_by(key='email_footer_template').first()
    current_template = footer_template.value if footer_template else ''
    
    # Set default template if none exists
    if not current_template:
        current_template = """Mit freundlichen Grüßen
Ihr Team

---
Gesendet von <user> (<email>)
<app_name> - <date> um <time>"""
    
    now = now_in_portal_timezone()
    return render_template(
        'settings/admin_email_footer.html',
        footer_template=current_template,
        footer_preview_date=now.strftime('%d.%m.%Y'),
        footer_preview_time=now.strftime('%H:%M'),
    )


@settings_bp.route('/admin/email-permissions')
@login_required
def admin_email_permissions():
    """Umleitung zur Benutzerverwaltung (E-Mail-Berechtigungen wurden in Rollenverwaltung verschoben)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    flash(translate('settings.admin.email_permissions.flash_moved_to_roles'), 'info')
    return redirect(url_for('settings.admin_users'))


@settings_bp.route('/admin/email-permissions/<int:user_id>/toggle-read', methods=['POST'])
@login_required
def toggle_email_read(user_id):
    """Toggle email read permission for a user (admin only)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return redirect(url_for('settings.index'))
    
    perm = EmailPermission.query.filter_by(user_id=user_id).first()
    if not perm:
        perm = EmailPermission(user_id=user_id, can_read=False, can_send=True)
        db.session.add(perm)
    else:
        perm.can_read = not perm.can_read
    
    db.session.commit()
    
    user = User.query.get(user_id)
    status = translate('common.active') if perm.can_read else translate('common.inactive')
    flash(translate('settings.admin.email_permissions.flash_read_toggled', name=user.full_name, status=status), 'success')
    return redirect(url_for('settings.admin_email_permissions'))


@settings_bp.route('/admin/email-permissions/<int:user_id>/toggle-send', methods=['POST'])
@login_required
def toggle_email_send(user_id):
    """Toggle email send permission for a user (admin only)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return redirect(url_for('settings.index'))
    
    perm = EmailPermission.query.filter_by(user_id=user_id).first()
    if not perm:
        perm = EmailPermission(user_id=user_id, can_read=True, can_send=False)
        db.session.add(perm)
    else:
        perm.can_send = not perm.can_send
    
    db.session.commit()
    
    user = User.query.get(user_id)
    status = translate('common.active') if perm.can_send else translate('common.inactive')
    flash(translate('settings.admin.email_permissions.flash_send_toggled', name=user.full_name, status=status), 'success')
    return redirect(url_for('settings.admin_email_permissions'))


@settings_bp.route('/admin/system', methods=['GET', 'POST'])
@login_required
def admin_system():
    """System settings (admin only)."""
    if not has_admin_card_access(current_user, 'admin_system'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    if request.method == 'POST':
        # Update portal name
        portal_name = request.form.get('portal_name', '').strip()
        
        portal_name_setting = SystemSettings.query.filter_by(key='portal_name').first()
        if portal_name_setting:
            portal_name_setting.value = portal_name
        else:
            portal_name_setting = SystemSettings(key='portal_name', value=portal_name)
            db.session.add(portal_name_setting)
        
        # Handle portal logo removal (checkbox / hidden from UI)
        if request.form.get('remove_portal_logo') == '1':
            logo_setting = SystemSettings.query.filter_by(key='portal_logo').first()
            if logo_setting and logo_setting.value:
                try:
                    project_root = os.path.dirname(current_app.root_path)
                    upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system')
                    old_path = os.path.join(upload_dir, logo_setting.value)
                    if os.path.exists(old_path):
                        os.remove(old_path)
                except OSError:
                    pass
                db.session.delete(logo_setting)
                flash(translate('settings.admin.system.flash_logo_removed'), 'success')

        # Handle portal logo upload (replaces existing; skips if only removal flagged without new file)
        if 'portal_logo' in request.files:
            file = request.files['portal_logo']
            if file and file.filename:
                # Validate file type
                allowed_extensions = {'png', 'jpg', 'jpeg', 'gif', 'svg'}
                if '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in allowed_extensions:
                    # Validate file size (5MB limit)
                    file.seek(0, 2)  # Seek to end
                    file_size = file.tell()
                    file.seek(0)  # Reset to beginning
                    
                    max_size = 5 * 1024 * 1024  # 5MB in bytes
                    if file_size > max_size:
                        flash(translate('settings.admin.system.flash_logo_too_large', size=file_size / (1024*1024)), 'danger')
                        return redirect(url_for('settings.admin_system'))
                    
                    # Create filename with timestamp
                    filename = secure_filename(file.filename)
                    timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                    filename = f"portal_logo_{timestamp}_{filename}"
                    
                    # Ensure upload directory exists
                    project_root = os.path.dirname(current_app.root_path)
                    upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system')
                    os.makedirs(upload_dir, exist_ok=True)
                    
                    # Save file
                    filepath = os.path.join(upload_dir, filename)
                    file.save(filepath)
                    
                    # Delete old portal logo if it exists
                    old_logo_setting = SystemSettings.query.filter_by(key='portal_logo').first()
                    if old_logo_setting and old_logo_setting.value:
                        try:
                            old_path = os.path.join(upload_dir, old_logo_setting.value)
                            if os.path.exists(old_path):
                                os.remove(old_path)
                        except OSError:
                            pass  # Ignore if file doesn't exist
                    
                    # Update portal logo setting
                    if old_logo_setting:
                        old_logo_setting.value = filename
                    else:
                        logo_setting = SystemSettings(key='portal_logo', value=filename)
                        db.session.add(logo_setting)
                    flash(translate('settings.admin.system.flash_logo_uploaded'), 'success')
                else:
                    flash(translate('settings.admin.system.flash_logo_invalid_type'), 'danger')
                    return redirect(url_for('settings.admin_system'))

        letterhead_changed = False
        if request.form.get('remove_portal_letterhead') == '1':
            lh_setting = SystemSettings.query.filter_by(key='portal_letterhead').first()
            if lh_setting and lh_setting.value:
                try:
                    project_root = os.path.dirname(current_app.root_path)
                    upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system')
                    old_path = os.path.join(upload_dir, lh_setting.value)
                    if os.path.exists(old_path):
                        os.remove(old_path)
                except OSError:
                    pass
                db.session.delete(lh_setting)
                letterhead_changed = True
                flash(translate('settings.admin.system.flash_letterhead_removed'), 'success')

        if 'portal_letterhead' in request.files:
            file = request.files['portal_letterhead']
            if file and file.filename:
                allowed_extensions = {'png', 'jpg', 'jpeg', 'gif'}
                if '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in allowed_extensions:
                    file.seek(0, 2)
                    file_size = file.tell()
                    file.seek(0)

                    max_size = 5 * 1024 * 1024
                    if file_size > max_size:
                        return _settings_save_response(
                            False,
                            translate('settings.admin.system.flash_letterhead_too_large', size=file_size / (1024 * 1024)),
                            'settings.admin_system',
                            status=400,
                        )

                    filename = secure_filename(file.filename)
                    timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                    filename = f"portal_letterhead_{timestamp}_{filename}"

                    project_root = os.path.dirname(current_app.root_path)
                    upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system')
                    os.makedirs(upload_dir, exist_ok=True)

                    filepath = os.path.join(upload_dir, filename)
                    file.save(filepath)

                    old_lh_setting = SystemSettings.query.filter_by(key='portal_letterhead').first()
                    if old_lh_setting and old_lh_setting.value:
                        try:
                            old_path = os.path.join(upload_dir, old_lh_setting.value)
                            if os.path.exists(old_path):
                                os.remove(old_path)
                        except OSError:
                            pass

                    if old_lh_setting:
                        old_lh_setting.value = filename
                    else:
                        db.session.add(SystemSettings(key='portal_letterhead', value=filename, description='Portal-Briefkopf für PDFs'))
                    letterhead_changed = True
                    flash(translate('settings.admin.system.flash_letterhead_uploaded'), 'success')
                else:
                    return _settings_save_response(
                        False,
                        translate('settings.admin.system.flash_letterhead_invalid_type'),
                        'settings.admin_system',
                        status=400,
                    )

        # Update default accent color
        default_accent_color = request.form.get('default_accent_color', '#0d6efd').strip()
        accent_color_setting = SystemSettings.query.filter_by(key='default_accent_color').first()
        if accent_color_setting:
            accent_color_setting.value = default_accent_color
        else:
            accent_color_setting = SystemSettings(
                key='default_accent_color',
                value=default_accent_color,
                description='Standard-Akzentfarbe für neue Benutzer'
            )
            db.session.add(accent_color_setting)
        
        # Update color gradient
        color_gradient = request.form.get('color_gradient', '').strip()
        gradient_setting = SystemSettings.query.filter_by(key='color_gradient').first()
        if color_gradient:
            if gradient_setting:
                gradient_setting.value = color_gradient
            else:
                gradient_setting = SystemSettings(
                    key='color_gradient',
                    value=color_gradient,
                    description='Farbverlauf für Login/Register-Seiten'
                )
                db.session.add(gradient_setting)
        else:
            # If empty, remove existing gradient setting (use default)
            if gradient_setting:
                db.session.delete(gradient_setting)

        auth_brand_color = request.form.get('auth_brand_color', '#667eea').strip()
        if not auth_brand_color.startswith('#'):
            auth_brand_color = f'#{auth_brand_color.lstrip("#")}'
        brand_color_setting = SystemSettings.query.filter_by(key='auth_brand_color').first()
        if brand_color_setting:
            brand_color_setting.value = auth_brand_color
        else:
            db.session.add(SystemSettings(
                key='auth_brand_color',
                value=auth_brand_color,
                description='Hintergrundfarbe Auth-Brand-Seite ohne Bild',
            ))

        from app.utils.auth_branding import normalize_auth_brand_logo_position

        auth_brand_text = request.form.get('auth_brand_text', '').strip()
        text_setting = SystemSettings.query.filter_by(key='auth_brand_text').first()
        if text_setting:
            text_setting.value = auth_brand_text
        else:
            db.session.add(SystemSettings(
                key='auth_brand_text',
                value=auth_brand_text,
                description='Optionaler Text auf der Login/Register Brand-Seite',
            ))

        logo_position = normalize_auth_brand_logo_position(
            request.form.get('auth_brand_logo_position', '').strip()
        )
        position_setting = SystemSettings.query.filter_by(key='auth_brand_logo_position').first()
        if position_setting:
            position_setting.value = logo_position
        else:
            db.session.add(SystemSettings(
                key='auth_brand_logo_position',
                value=logo_position,
                description='Logo-Position auf der Auth-Brand-Seite',
            ))

        if request.form.get('remove_auth_brand_image') == '1':
            image_setting = SystemSettings.query.filter_by(key='auth_brand_image').first()
            if image_setting and image_setting.value:
                try:
                    project_root = os.path.dirname(current_app.root_path)
                    upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system')
                    old_path = os.path.join(upload_dir, image_setting.value)
                    if os.path.exists(old_path):
                        os.remove(old_path)
                except OSError:
                    pass
                db.session.delete(image_setting)
                flash(translate('settings.admin.system.flash_auth_brand_image_removed'), 'success')

        if 'auth_brand_image' in request.files:
            file = request.files['auth_brand_image']
            if file and file.filename:
                allowed_extensions = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
                if '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in allowed_extensions:
                    file.seek(0, 2)
                    file_size = file.tell()
                    file.seek(0)
                    max_size = 8 * 1024 * 1024
                    if file_size > max_size:
                        flash(translate('settings.admin.system.flash_auth_brand_image_too_large'), 'danger')
                        return redirect(url_for('settings.admin_system'))

                    filename = secure_filename(file.filename)
                    timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                    filename = f"auth_brand_{timestamp}_{filename}"

                    project_root = os.path.dirname(current_app.root_path)
                    upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system')
                    os.makedirs(upload_dir, exist_ok=True)
                    filepath = os.path.join(upload_dir, filename)
                    file.save(filepath)

                    old_image_setting = SystemSettings.query.filter_by(key='auth_brand_image').first()
                    if old_image_setting and old_image_setting.value:
                        try:
                            old_path = os.path.join(upload_dir, old_image_setting.value)
                            if os.path.exists(old_path):
                                os.remove(old_path)
                        except OSError:
                            pass

                    if old_image_setting:
                        old_image_setting.value = filename
                    else:
                        db.session.add(SystemSettings(
                            key='auth_brand_image',
                            value=filename,
                            description='Hintergrundbild Auth-Brand-Seite',
                        ))
                    flash(translate('settings.admin.system.flash_auth_brand_image_uploaded'), 'success')
                else:
                    flash(translate('settings.admin.system.flash_auth_brand_image_invalid_type'), 'danger')
                    return redirect(url_for('settings.admin_system'))

        # Update portal timezone
        timezone_choices = dict(get_timezone_choices())
        portal_timezone = request.form.get('portal_timezone', DEFAULT_TIMEZONE).strip()
        if portal_timezone not in timezone_choices:
            portal_timezone = DEFAULT_TIMEZONE

        timezone_setting = SystemSettings.query.filter_by(key='portal_timezone').first()
        if timezone_setting:
            timezone_setting.value = portal_timezone
        else:
            timezone_setting = SystemSettings(
                key='portal_timezone',
                value=portal_timezone,
                description='Globale Zeitzone für Datums- und Zeitangaben'
            )
            db.session.add(timezone_setting)

        # Gast-E-Mail-Domain (ohne @), gilt für alle Gast-Accounts
        from app.utils.guest_accounts import (
            GUEST_EMAIL_DOMAIN_SETTING_KEY,
            get_guest_email_domain,
            normalize_guest_email_domain,
        )
        old_guest_domain = get_guest_email_domain()
        guest_domain_raw = request.form.get('guest_email_domain', '').strip()
        guest_email_domain = normalize_guest_email_domain(guest_domain_raw)
        if not guest_email_domain:
            flash(translate('settings.admin.system.flash_guest_domain_invalid'), 'danger')
            return redirect(url_for('settings.admin_system'))

        guest_domain_setting = SystemSettings.query.filter_by(key=GUEST_EMAIL_DOMAIN_SETTING_KEY).first()
        if guest_domain_setting:
            guest_domain_setting.value = guest_email_domain
        else:
            guest_domain_setting = SystemSettings(
                key=GUEST_EMAIL_DOMAIN_SETTING_KEY,
                value=guest_email_domain,
                description='Domain-Suffix für Gast-Login-Adressen (ohne @)'
            )
            db.session.add(guest_domain_setting)

        if guest_email_domain != old_guest_domain:
            guests = User.query.filter_by(is_guest=True).all()
            for guest in guests:
                if guest.guest_username:
                    guest.email = f"{guest.guest_username}@{guest_email_domain}"

        from app.utils.search_indexing import SETTING_DESCRIPTION as INDEXING_DESC
        from app.utils.search_indexing import SETTING_KEY as INDEXING_KEY
        indexing_enabled = request.form.get('search_indexing_enabled') == 'on'
        indexing_setting = SystemSettings.query.filter_by(key=INDEXING_KEY).first()
        if indexing_setting:
            indexing_setting.value = str(indexing_enabled)
            if not indexing_setting.description:
                indexing_setting.description = INDEXING_DESC
        else:
            db.session.add(SystemSettings(
                key=INDEXING_KEY,
                value=str(indexing_enabled),
                description=INDEXING_DESC,
            ))

        team_invite_allow_portal_user = request.form.get('team_invite_allow_portal_user') == 'on'
        team_invite_setting = SystemSettings.query.filter_by(key='team_invite_allow_portal_user').first()
        if team_invite_setting:
            team_invite_setting.value = str(team_invite_allow_portal_user)
        else:
            db.session.add(SystemSettings(
                key='team_invite_allow_portal_user',
                value=str(team_invite_allow_portal_user),
                description='Erlaube Teameinladungen mit vollwertigen Portalnutzer-Rechten'
            ))

        from app.utils.offline_mode import set_offline_mode_enabled
        offline_mode_enabled = request.form.get('offline_mode_enabled') == 'on'
        set_offline_mode_enabled(offline_mode_enabled)

        from app.utils.access_log_retention import (
            set_session_record_retention_days,
            set_share_access_log_retention_days,
        )
        try:
            session_ret_days = int(request.form.get('session_record_retention_days', '30') or 30)
        except (TypeError, ValueError):
            session_ret_days = 30
        try:
            share_log_days = int(request.form.get('share_access_log_retention_days', '90') or 90)
        except (TypeError, ValueError):
            share_log_days = 90
        set_session_record_retention_days(session_ret_days)
        set_share_access_log_retention_days(share_log_days)
        
        db.session.commit()
        from app.utils.system_settings_cache import invalidate_system_settings_cache
        invalidate_system_settings_cache()
        return _settings_save_response(
            True,
            translate('settings.autosave.saved'),
            'settings.admin_system',
            full_reload=letterhead_changed,
        )
    
    # Get current settings
    from app.utils.guest_accounts import get_guest_email_domain
    from app.utils.search_indexing import is_search_indexing_enabled
    from app.utils.access_log_retention import (
        get_session_record_retention_days,
        get_share_access_log_retention_days,
    )

    portal_name_setting = SystemSettings.query.filter_by(key='portal_name').first()
    portal_logo_setting = SystemSettings.query.filter_by(key='portal_logo').first()
    portal_letterhead_setting = SystemSettings.query.filter_by(key='portal_letterhead').first()
    accent_color_setting = SystemSettings.query.filter_by(key='default_accent_color').first()
    gradient_setting = SystemSettings.query.filter_by(key='color_gradient').first()
    timezone_setting = SystemSettings.query.filter_by(key='portal_timezone').first()
    auth_brand_image_setting = SystemSettings.query.filter_by(key='auth_brand_image').first()
    auth_brand_color_setting = SystemSettings.query.filter_by(key='auth_brand_color').first()
    auth_brand_text_setting = SystemSettings.query.filter_by(key='auth_brand_text').first()
    auth_brand_position_setting = SystemSettings.query.filter_by(key='auth_brand_logo_position').first()
    from app.utils.auth_branding import AUTH_BRAND_LOGO_POSITIONS, normalize_auth_brand_logo_position
    
    portal_name = portal_name_setting.value if portal_name_setting else ''
    portal_logo = portal_logo_setting.value if portal_logo_setting else None
    portal_letterhead = portal_letterhead_setting.value if portal_letterhead_setting else None
    from app.utils.pdf_letterhead import get_letterhead_config, is_letterhead_configured
    letterhead_configured = is_letterhead_configured()
    letterhead_mode = get_letterhead_config().get('mode', 'editor')
    default_accent_color = accent_color_setting.value if accent_color_setting else '#0d6efd'
    color_gradient = gradient_setting.value if gradient_setting else ''
    portal_timezone = timezone_setting.value if timezone_setting and timezone_setting.value else DEFAULT_TIMEZONE
    auth_brand_image = auth_brand_image_setting.value if auth_brand_image_setting else None
    auth_brand_color = auth_brand_color_setting.value if auth_brand_color_setting else '#667eea'
    auth_brand_text = auth_brand_text_setting.value if auth_brand_text_setting else ''
    auth_brand_logo_position = normalize_auth_brand_logo_position(
        auth_brand_position_setting.value if auth_brand_position_setting else None
    )
    guest_email_domain = get_guest_email_domain()
    search_indexing_enabled = is_search_indexing_enabled()
    session_record_retention_days = get_session_record_retention_days()
    share_access_log_retention_days = get_share_access_log_retention_days()
    from app.models.team import is_team_invite_portal_user_allowed
    from app.utils.main_mail_config import get_main_mail_config, is_main_mail_configured
    from app.utils.offline_mode import is_offline_mode_enabled
    team_invite_allow_portal_user = is_team_invite_portal_user_allowed()
    offline_mode_enabled = is_offline_mode_enabled()

    return render_template('settings/admin_system.html', 
                         team_invite_allow_portal_user=team_invite_allow_portal_user,
                         offline_mode_enabled=offline_mode_enabled,
                         portal_name=portal_name, 
                         portal_logo=portal_logo,
                         portal_letterhead=portal_letterhead,
                         letterhead_configured=letterhead_configured,
                         letterhead_mode=letterhead_mode,
                         default_accent_color=default_accent_color,
                         color_gradient=color_gradient,
                         portal_timezone=portal_timezone,
                         auth_brand_image=auth_brand_image,
                         auth_brand_color=auth_brand_color,
                         auth_brand_text=auth_brand_text,
                         auth_brand_logo_position=auth_brand_logo_position,
                         auth_brand_logo_positions=AUTH_BRAND_LOGO_POSITIONS,
                         guest_email_domain=guest_email_domain,
                         search_indexing_enabled=search_indexing_enabled,
                         session_record_retention_days=session_record_retention_days,
                         share_access_log_retention_days=share_access_log_retention_days,
                         main_mail_cfg=get_main_mail_config(),
                         main_mail_configured=is_main_mail_configured(),
                         timezone_choices=get_timezone_choices())


def _format_backup_size(num_bytes: int) -> str:
    size = float(max(0, int(num_bytes or 0)))
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if size < 1024.0 or unit == 'TB':
            return f'{int(size)} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024.0
    return f'{size:.1f} TB'


def _get_admin_update_auth_capabilities(user) -> dict:
    from app.models.passkey import UserPasskey
    has_totp = bool(getattr(user, 'totp_enabled', False) and getattr(user, 'totp_secret', None))
    try:
        passkeys_count = UserPasskey.query.filter_by(user_id=user.id).count()
    except Exception:
        passkeys_count = 0
    passkeys_supported = passkeys_supported_for_request()
    return {
        'has_totp': has_totp,
        'has_passkeys': passkeys_count > 0,
        'passkeys_supported': passkeys_supported,
        'has_any': has_totp or passkeys_count > 0,
    }


def _verify_admin_update_auth(data: dict) -> tuple[bool, str | None, str | None, int]:
    """Verifies TOTP 2FA code, Passkey assertion, or password fallback for critical update actions."""
    from app.models.passkey import UserPasskey
    from app.utils.webauthn_helper import WebAuthnError, apply_verification_result, verify_2fa

    caps = _get_admin_update_auth_capabilities(current_user)
    if not caps['has_any']:
        if not getattr(current_user, 'password_hash', None):
            return False, 'password_not_configured', translate('settings.admin.updates.auth.not_configured'), 403
        password = data.get('password')
        if not isinstance(password, str) or not password:
            return False, 'password_required', translate('settings.admin.updates.auth.password_required'), 401
        if current_user.check_password(password):
            db.session.commit()
            return True, None, None, 200
        return False, 'invalid_password', translate('settings.admin.updates.auth.invalid_password'), 401

    passkey_cred = data.get('passkey_credential')
    if isinstance(passkey_cred, dict) and passkey_cred:
        try:
            passkeys = UserPasskey.query.filter_by(user_id=current_user.id).all()
        except Exception:
            passkeys = []
        if not passkeys:
            return False, 'no_passkey', translate('settings.admin.updates.auth.no_passkey'), 400
        try:
            passkey, verification = verify_2fa(passkeys, passkey_cred)
            apply_verification_result(passkey, verification)
            db.session.commit()
            return True, None, None, 200
        except WebAuthnError as exc:
            return False, 'invalid_passkey', str(exc), exc.status_code
        except Exception:
            current_app.logger.exception('Passkey verification for update failed')
            return False, 'invalid_passkey', translate('auth.passkey.verify_failed'), 401

    totp_code = str(data.get('totp_code') or '').strip()
    if totp_code:
        if not caps['has_totp']:
            return False, 'totp_not_enabled', translate('settings.admin.updates.auth.totp_not_enabled'), 400
        if verify_totp(current_user.totp_secret, totp_code, user=current_user):
            db.session.commit()
            return True, None, None, 200
        return False, 'invalid_totp', translate('settings.admin.updates.auth.invalid_totp'), 401

    return False, 'auth_required', translate('settings.admin.updates.auth.required'), 401


@settings_bp.route('/admin/updates')
@login_required
def admin_updates():
    """Portal-Updates & Docker-Container-Verwaltung."""
    if not has_admin_card_access(current_user, 'admin_updates'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    is_full_admin = bool(getattr(current_user, 'is_admin', False))
    updater_env = None
    updater_status = None
    optional_migrations = []
    docker_env = None
    docker_containers = []
    docker_error = None
    docker_job_status = None
    backup_total_bytes = 0
    backup_total_formatted = '0 B'
    update_auth_caps = {'has_totp': False, 'has_passkeys': False, 'passkeys_supported': False, 'has_any': False}

    if is_full_admin:
        from app.utils.portal_updater import (
            get_optional_migrations,
            get_updater_environment,
            get_update_status,
        )
        from app.utils.docker_manager import (
            get_docker_environment,
            get_docker_job_status,
            list_containers,
        )
        project_root = os.path.dirname(current_app.root_path)
        updater_env = get_updater_environment(project_root)
        updater_status = get_update_status(current_app.instance_path)
        docker_env = get_docker_environment()
        if docker_env.get('available'):
            ok_dc, docker_containers, docker_error = list_containers()
            if not ok_dc:
                docker_containers = []
        optional_migrations = get_optional_migrations(
            project_root,
            current_app.instance_path,
            docker_containers=docker_containers if docker_env.get('available') else None,
        )
        docker_job_status = get_docker_job_status(current_app.instance_path)
        try:
            backup_total_bytes = sum(estimate_backup_sizes().values())
        except Exception:
            backup_total_bytes = 0
        backup_total_formatted = _format_backup_size(backup_total_bytes)
        update_auth_caps = _get_admin_update_auth_capabilities(current_user)

    return render_template(
        'settings/admin_updates.html',
        is_full_admin=is_full_admin,
        updater_env=updater_env,
        updater_status=updater_status,
        optional_migrations=optional_migrations,
        docker_env=docker_env,
        docker_containers=docker_containers,
        docker_error=docker_error,
        docker_job_status=docker_job_status,
        backup_total_bytes=backup_total_bytes,
        backup_total_formatted=backup_total_formatted,
        update_auth_caps=update_auth_caps,
        release_version=current_app.config.get('ABOUT_RELEASE_VERSION', ''),
        build_number=current_app.config.get('ABOUT_BUILD_NUMBER', ''),
    )


@settings_bp.route('/admin/updates/auth/passkey/options', methods=['POST'])
@login_required
@limiter.limit('30 per hour')
def admin_updates_passkey_options():
    """Erstellt WebAuthn-2FA-Optionen zur Update-Bestätigung (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    from app.models.passkey import UserPasskey
    from app.utils.webauthn_helper import WebAuthnError, build_2fa_options

    passkeys = UserPasskey.query.filter_by(user_id=current_user.id).all()
    if not passkeys:
        return jsonify({'ok': False, 'error': translate('settings.admin.updates.auth.no_passkey')}), 400
    try:
        options = build_2fa_options(passkeys)
        return jsonify({'ok': True, 'options': options})
    except WebAuthnError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), exc.status_code
    except Exception:
        current_app.logger.exception('Passkey options for admin update failed')
        return jsonify({'ok': False, 'error': translate('auth.passkey.verify_failed')}), 500


@settings_bp.route('/admin/updates/backup/download', methods=['GET'])
@login_required
def admin_updates_backup_download():
    """Lädt ein komplettes Backup aller Kategorien herunter (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        abort(403)
    temp_path = None
    try:
        timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.prismateams', mode='w', encoding='utf-8')
        temp_path = temp_file.name
        temp_file.close()

        result = export_backup(list(SUPPORTED_CATEGORIES), temp_path)
        if result.get('success'):
            @after_this_request
            def _cleanup_temp_file(response):
                try:
                    if temp_path and os.path.exists(temp_path):
                        os.unlink(temp_path)
                except OSError as cleanup_error:
                    current_app.logger.warning(f'Temporäre Backup-Datei konnte nicht gelöscht werden: {cleanup_error}')
                return response

            return send_file(
                temp_path,
                as_attachment=True,
                download_name=f'prismateams_full_backup_{timestamp}.prismateams',
                mimetype='application/json',
            )
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)
        flash(translate('settings.admin.backup.flash_export_error'), 'danger')
    except Exception as exc:
        current_app.logger.error(f'Fehler beim Komplett-Backup vor Update: {exc}')
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        flash(translate('settings.admin.backup.flash_export_error_detail', error=str(exc)), 'danger')
    return redirect(url_for('settings.admin_updates'))


@settings_bp.route('/admin/updates/portal/check', methods=['POST'])
@settings_bp.route('/admin/system/update/check', methods=['POST'])
@login_required
def admin_system_update_check():
    """Prüft per git fetch, ob neue Commits verfügbar sind (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    from app.utils.portal_updater import check_for_updates
    project_root = os.path.dirname(current_app.root_path)
    result = check_for_updates(project_root)
    return jsonify(result), (200 if result.get('ok') else 400)


@settings_bp.route('/admin/updates/portal/start', methods=['POST'])
@settings_bp.route('/admin/system/update/start', methods=['POST'])
@login_required
def admin_system_update_start():
    """Startet Portal-Update im Hintergrund + aktiviert Wartungsmodus (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    data = request.get_json(silent=True) or {}
    auth_ok, auth_code, auth_err, auth_status = _verify_admin_update_auth(data)
    if not auth_ok:
        return jsonify({'ok': False, 'error': auth_code, 'status': auth_err, 'message': auth_err}), auth_status
    force_replace = bool(data.get('force_replace')) or (request.form.get('force_replace') == '1')
    run_rspamd_migration = bool(data.get('run_rspamd_migration')) or (request.form.get('run_rspamd_migration') == '1')
    optional_migrations = data.get('optional_migrations') if isinstance(data.get('optional_migrations'), list) else []
    migrations_only = bool(data.get('migrations_only'))
    sudo_password = data.get('sudo_password')
    if not isinstance(sudo_password, str) or not sudo_password:
        sudo_password = None
    from app.utils.portal_updater import start_portal_update
    project_root = os.path.dirname(current_app.root_path)
    ok, msg = start_portal_update(
        project_root,
        current_app.instance_path,
        force_replace=force_replace,
        run_rspamd_migration=run_rspamd_migration,
        optional_migrations=optional_migrations,
        migrations_only=migrations_only,
        sudo_password=sudo_password,
        user_id=current_user.id,
    )
    status_code = 200 if ok else (400 if msg == 'no_migrations_selected' else 409)
    return jsonify({'ok': ok, 'status': msg}), status_code


@settings_bp.route('/admin/updates/portal/status', methods=['GET'])
@settings_bp.route('/admin/system/update/status', methods=['GET'])
@login_required
def admin_system_update_status():
    """Gibt aktuellen Update-Fortschritt und Wartungsstatus zurück (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    from app.utils.portal_updater import get_update_status
    status = get_update_status(current_app.instance_path)
    return jsonify({'ok': True, **status})


@settings_bp.route('/admin/updates/docker/containers', methods=['GET'])
@login_required
def admin_updates_docker_containers():
    """Listet relevante Docker-Container und den Docker-Daemon-Status (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    from app.utils.docker_manager import get_docker_environment, list_containers
    env = get_docker_environment()
    if not env.get('available'):
        return jsonify({'ok': False, 'env': env, 'containers': [], 'error': env.get('reason')})
    ok, containers, err = list_containers()
    return jsonify({'ok': ok, 'env': env, 'containers': containers, 'error': err}), (200 if ok else 500)


@settings_bp.route('/admin/updates/docker/check-updates', methods=['GET'])
@login_required
def admin_updates_docker_check_updates():
    """Prüft für alle relevanten Container, ob Image-Updates in der Registry vorliegen (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    from app.utils.docker_manager import check_container_updates, get_docker_environment
    env = get_docker_environment()
    if not env.get('available'):
        return jsonify({'ok': False, 'updates': {}, 'error': env.get('reason')})
    res = check_container_updates()
    return jsonify(res), (200 if res.get('ok') else 500)


@settings_bp.route('/admin/updates/docker/container/<container_id>/restart', methods=['POST'])
@login_required
def admin_updates_docker_restart(container_id):
    """Startet einen einzelnen Docker-Container neu (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    data = request.get_json(silent=True) or {}
    if data.get('async'):
        from app.utils.docker_manager import start_docker_batch_job
        ok, msg = start_docker_batch_job(
            current_app.instance_path,
            action='restart_one',
            container_id=container_id,
        )
        return jsonify({'ok': ok, 'async': True, 'status': msg, 'error': None if ok else msg}), (200 if ok else 409)
    from app.utils.docker_manager import restart_container
    res = restart_container(container_id)
    return jsonify(res), (200 if res.get('ok') else 400)


@settings_bp.route('/admin/updates/docker/container/<container_id>/update', methods=['POST'])
@login_required
def admin_updates_docker_update(container_id):
    """Aktualisiert einen einzelnen Docker-Container (Pull + Neuerstellung, nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    data = request.get_json(silent=True) or {}
    auth_ok, auth_code, auth_err, auth_status = _verify_admin_update_auth(data)
    if not auth_ok:
        return jsonify({'ok': False, 'error': auth_code, 'status': auth_err, 'message': auth_err}), auth_status
    force = bool(data.get('force'))
    if data.get('async', True):
        from app.utils.docker_manager import start_docker_batch_job
        ok, msg = start_docker_batch_job(
            current_app.instance_path,
            action='update_one',
            force=force,
            container_id=container_id,
        )
        return jsonify({'ok': ok, 'async': True, 'status': msg, 'error': None if ok else msg}), (200 if ok else 409)
    from app.utils.docker_manager import update_container
    res = update_container(container_id, force=force)
    return jsonify(res), (200 if res.get('ok') else 400)


@settings_bp.route('/admin/updates/docker/batch', methods=['POST'])
@login_required
def admin_updates_docker_batch():
    """Startet Batch-Update oder Batch-Neustart für Docker-Container (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    data = request.get_json(silent=True) or {}
    action = str(data.get('action') or '').strip()
    if action in ('update_all', 'update_one'):
        auth_ok, auth_code, auth_err, auth_status = _verify_admin_update_auth(data)
        if not auth_ok:
            return jsonify({'ok': False, 'error': auth_code, 'status': auth_err, 'message': auth_err}), auth_status
    force = bool(data.get('force'))
    container_id = str(data.get('container_id') or '').strip() or None
    from app.utils.docker_manager import start_docker_batch_job
    ok, msg = start_docker_batch_job(
        current_app.instance_path,
        action=action,
        force=force,
        container_id=container_id,
    )
    return jsonify({'ok': ok, 'status': msg, 'error': None if ok else msg}), (200 if ok else 409)


@settings_bp.route('/admin/updates/docker/status', methods=['GET'])
@login_required
def admin_updates_docker_status():
    """Gibt den aktuellen Fortschritt des Docker-Batch-Jobs zurück (nur Voll-Admin)."""
    if not getattr(current_user, 'is_admin', False):
        return jsonify({'ok': False, 'error': 'forbidden'}), 403
    from app.utils.docker_manager import get_docker_job_status
    status = get_docker_job_status(current_app.instance_path)
    return jsonify({'ok': True, **status})


@settings_bp.route('/admin/letterhead', methods=['GET', 'POST'])
@login_required
def admin_letterhead():
    """DIN-5008-Briefkopf-Editor für PDFs (admin only)."""
    if not has_admin_card_access(current_user, 'admin_system'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    import json as _json
    from app.utils.bot_protection import upsert_setting
    from app.utils.pdf_letterhead import (
        LETTERHEAD_CONFIG_KEY,
        get_letterhead_config,
        get_portal_letterhead_filename,
    )
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    if request.method == 'POST':
        cfg = get_letterhead_config()
        mode = request.form.get('letterhead_mode', cfg.get('mode', 'editor')).strip()
        if mode not in ('editor', 'image'):
            mode = 'editor'
        logo_position = request.form.get('logo_position', cfg.get('logo_position', 'right')).strip()
        if logo_position not in ('left', 'right'):
            logo_position = 'right'
        text_align = request.form.get('text_align', cfg.get('text_align', 'right')).strip()
        if text_align not in ('left', 'right'):
            text_align = 'right'
        try:
            logo_width_mm = max(20, min(90, int(request.form.get('logo_width_mm', cfg.get('logo_width_mm', 55)) or 55)))
        except (TypeError, ValueError):
            logo_width_mm = 55

        cfg['mode'] = mode
        cfg['logo_position'] = logo_position
        cfg['text_align'] = text_align
        cfg['logo_width_mm'] = logo_width_mm
        cfg['headline'] = request.form.get('headline', '').strip()
        cfg['body_text'] = request.form.get('body_text', '').replace('\r\n', '\n').strip()
        cfg['sender_line'] = request.form.get('sender_line', '').strip()

        project_root = os.path.dirname(current_app.root_path)
        upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system')
        allowed_extensions = {'png', 'jpg', 'jpeg', 'gif'}
        max_size = 5 * 1024 * 1024
        file_changed = False

        if request.form.get('remove_letterhead_logo') == '1' and cfg.get('logo_filename'):
            try:
                old_path = os.path.join(upload_dir, cfg['logo_filename'])
                if os.path.exists(old_path):
                    os.remove(old_path)
            except OSError:
                pass
            cfg['logo_filename'] = ''
            file_changed = True

        if 'letterhead_logo' in request.files:
            file = request.files['letterhead_logo']
            if file and file.filename:
                if '.' not in file.filename or file.filename.rsplit('.', 1)[1].lower() not in allowed_extensions:
                    return _settings_save_response(
                        False,
                        translate('settings.admin.system.flash_letterhead_invalid_type'),
                        'settings.admin_letterhead',
                        status=400,
                    )
                file.seek(0, 2)
                file_size = file.tell()
                file.seek(0)
                if file_size > max_size:
                    return _settings_save_response(
                        False,
                        translate('settings.admin.system.flash_letterhead_too_large', size=file_size / (1024 * 1024)),
                        'settings.admin_letterhead',
                        status=400,
                    )
                os.makedirs(upload_dir, exist_ok=True)
                timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                new_name = f"portal_letterhead_logo_{timestamp}_{secure_filename(file.filename)}"
                file.save(os.path.join(upload_dir, new_name))
                if cfg.get('logo_filename'):
                    try:
                        old_path = os.path.join(upload_dir, cfg['logo_filename'])
                        if os.path.exists(old_path):
                            os.remove(old_path)
                    except OSError:
                        pass
                cfg['logo_filename'] = new_name
                file_changed = True

        if request.form.get('remove_portal_letterhead') == '1':
            lh_setting = SystemSettings.query.filter_by(key='portal_letterhead').first()
            if lh_setting and lh_setting.value:
                try:
                    old_path = os.path.join(upload_dir, lh_setting.value)
                    if os.path.exists(old_path):
                        os.remove(old_path)
                except OSError:
                    pass
                db.session.delete(lh_setting)
                file_changed = True

        if 'portal_letterhead' in request.files:
            file = request.files['portal_letterhead']
            if file and file.filename:
                if '.' not in file.filename or file.filename.rsplit('.', 1)[1].lower() not in allowed_extensions:
                    return _settings_save_response(
                        False,
                        translate('settings.admin.system.flash_letterhead_invalid_type'),
                        'settings.admin_letterhead',
                        status=400,
                    )
                file.seek(0, 2)
                file_size = file.tell()
                file.seek(0)
                if file_size > max_size:
                    return _settings_save_response(
                        False,
                        translate('settings.admin.system.flash_letterhead_too_large', size=file_size / (1024 * 1024)),
                        'settings.admin_letterhead',
                        status=400,
                    )
                os.makedirs(upload_dir, exist_ok=True)
                timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                new_name = f"portal_letterhead_{timestamp}_{secure_filename(file.filename)}"
                file.save(os.path.join(upload_dir, new_name))
                old_lh_setting = SystemSettings.query.filter_by(key='portal_letterhead').first()
                if old_lh_setting and old_lh_setting.value:
                    try:
                        old_path = os.path.join(upload_dir, old_lh_setting.value)
                        if os.path.exists(old_path):
                            os.remove(old_path)
                    except OSError:
                        pass
                if old_lh_setting:
                    old_lh_setting.value = new_name
                else:
                    db.session.add(SystemSettings(key='portal_letterhead', value=new_name, description='Portal-Briefkopf für PDFs'))
                file_changed = True

        upsert_setting(
            LETTERHEAD_CONFIG_KEY,
            _json.dumps(cfg, ensure_ascii=False),
            'DIN-5008-Briefkopf-Konfiguration für PDFs',
        )
        db.session.commit()
        invalidate_system_settings_cache()
        return _settings_save_response(
            True,
            translate('settings.autosave.saved'),
            'settings.admin_letterhead',
            full_reload=file_changed,
        )

    invalidate_system_settings_cache(bump_remote=False)
    cfg = get_letterhead_config()
    return render_template(
        'settings/admin_letterhead.html',
        cfg=cfg,
        portal_letterhead=get_portal_letterhead_filename(),
    )


@settings_bp.route('/admin/letterhead/preview-pdf')
@login_required
def admin_letterhead_preview_pdf():
    """Erzeugt eine 2-seitige Beispiel-PDF mit dem aktuellen Briefkopf."""
    if not has_admin_card_access(current_user, 'admin_system'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from flask import send_file
    from reportlab.lib.units import cm
    from reportlab.platypus import PageBreak, Paragraph, Spacer
    from app.utils.pdf_generator import build_standard_header, build_standard_pdf, pdf_paragraph_styles
    from app.utils.pdf_letterhead import is_letterhead_configured

    ps = pdf_paragraph_styles()
    story = [
        build_standard_header(
            'Beispiel-Dokument (Seite 1)',
            subtitle='Vorschau mit Portal-Briefkopf',
            show_logo=not is_letterhead_configured(),
        ),
        Spacer(1, 0.4 * cm),
        Paragraph('Dies ist der Inhalt auf Seite 1 unterhalb des Briefkopfs.', ps['body']),
        PageBreak(),
        Paragraph('Seite 2 (ohne Briefkopf)', ps['section']),
        Spacer(1, 0.2 * cm),
        Paragraph('Ab Seite 2 wird der Briefkopf nicht mehr wiederholt.', ps['body']),
    ]
    buf = build_standard_pdf(story, force_letterhead=True)
    return send_file(buf, mimetype='application/pdf', as_attachment=False, download_name='briefkopf-vorschau.pdf')


_MODULE_PDF_SETTINGS_META = {
    'module_protocols': ('admin_protocols', 'bi-journal-richtext', 'settings.admin.admin_modules.module_protocols'),
    'module_duty_roster': ('admin_duty_roster', 'bi-calendar3', 'settings.admin.admin_modules.module_duty_roster'),
    'module_booking_personal': ('admin_booking_personal', 'bi-person-badge', 'settings.admin.admin_modules.module_booking_personal'),
}

_MODULE_TO_ADMIN_CARD = {
    'module_inventory': 'admin_inventory',
    'module_events': 'admin_events',
    'module_helpers': 'admin_helpers',
    'module_booking': 'admin_booking',
    'module_booking_personal': 'admin_booking_personal',
    'module_duty_roster': 'admin_duty_roster',
    'module_email': 'admin_email',
    'module_protocols': 'admin_protocols',
    'module_assessment': 'admin_assessment',
    'module_music': 'admin_music',
}


@settings_bp.route('/admin/pdf-letterhead-toggle/<module_key>', methods=['POST'])
@login_required
def admin_pdf_letterhead_toggle(module_key):
    """Aktiviert/deaktiviert den PDF-Briefkopf für ein einzelnes Modul."""
    from app.utils.bot_protection import upsert_setting
    from app.utils.pdf_letterhead import PDF_LETTERHEAD_MODULES, letterhead_setting_key
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    valid_keys = {k for k, _icon, _lbl in PDF_LETTERHEAD_MODULES}
    if module_key not in valid_keys:
        return _settings_save_response(False, translate('settings.admin.flash_unauthorized'), status=404)

    card_key = _MODULE_TO_ADMIN_CARD.get(module_key, 'admin_modules')
    if not (current_user.is_admin or has_admin_card_access(current_user, card_key) or has_admin_card_access(current_user, 'admin_modules')):
        return _settings_save_response(False, translate('settings.admin.flash_unauthorized'), status=403)

    lh_key = letterhead_setting_key(module_key)
    enabled = request.form.get(lh_key) == 'on'
    upsert_setting(lh_key, str(enabled).lower(), f'PDF-Briefkopf für {module_key}')
    db.session.commit()
    invalidate_system_settings_cache()
    return _settings_save_response(True, translate('settings.autosave.saved'))


@settings_bp.route('/admin/module-pdf/<module_key>')
@login_required
def admin_module_pdf_settings(module_key):
    """Moduleinstellungen für Module ohne eigene Unterseite (z. B. Protokolle, Dienstplan)."""
    meta = _MODULE_PDF_SETTINGS_META.get(module_key)
    if not meta:
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    card_key, icon, title_key = meta
    if not has_admin_card_access(current_user, card_key):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    work_codes = []
    if module_key == 'module_duty_roster':
        from app.utils.duty_roster import get_duty_roster_work_codes
        work_codes = sorted(get_duty_roster_work_codes().items())

    return render_template(
        'settings/admin_module_pdf_settings.html',
        module_key=module_key,
        module_icon=icon,
        module_title_key=title_key,
        work_codes=work_codes,
    )


@settings_bp.route('/admin/duty-roster-work-codes', methods=['POST'])
@login_required
def admin_duty_roster_work_codes():
    """Speichert Dienstplan-Kürzel mit zugeordneter Arbeitszeit (z. B. TJP -> 8 Std.)."""
    if not (
        current_user.is_admin
        or has_admin_card_access(current_user, 'admin_duty_roster')
        or has_admin_card_access(current_user, 'admin_modules')
    ):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.duty_roster import save_duty_roster_work_codes

    raw_codes = request.form.getlist('code[]')
    raw_hours = request.form.getlist('hours[]')
    parsed: dict[str, float] = {}
    for raw_c, raw_h in zip(raw_codes, raw_hours):
        code = (raw_c or '').strip().upper()[:50]
        if not code:
            continue
        try:
            hours = float(str(raw_h or '').strip().replace(',', '.'))
        except (TypeError, ValueError):
            continue
        if 0 < hours <= 24.0:
            parsed[code] = round(hours, 2)

    save_duty_roster_work_codes(parsed)
    flash(translate('settings.admin.duty_roster.work_codes_saved'), 'success')
    return redirect(url_for('settings.admin_module_pdf_settings', module_key='module_duty_roster'))


@settings_bp.route('/admin/legal', methods=['GET', 'POST'])
@login_required
def admin_legal():
    """Datenschutz, Impressum & Nutzungsbedingungen bearbeiten (admin only)."""
    from app.utils.legal_pages import get_default_legal_content, get_legal_content, set_legal_content

    if not has_admin_card_access(current_user, 'admin_legal'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    if request.method == 'POST':
        set_legal_content('terms', request.form.get('terms_text', ''))
        set_legal_content('privacy', request.form.get('privacy_text', ''))
        set_legal_content('imprint', request.form.get('imprint_text', ''))
        db.session.commit()
        return _settings_save_response(True, translate('settings.autosave.saved'), 'settings.admin_legal')

    return render_template(
        'settings/admin_legal.html',
        terms_text=get_legal_content('terms'),
        privacy_text=get_legal_content('privacy'),
        imprint_text=get_legal_content('imprint'),
        default_templates={
            'terms': get_default_legal_content('terms'),
            'privacy': get_default_legal_content('privacy'),
            'imprint': get_default_legal_content('imprint'),
        },
    )


@settings_bp.route('/admin/registration', methods=['GET', 'POST'])
@login_required
def admin_registration():
    """Registration and login bot protection settings (admin only)."""
    from app.utils.bot_protection import (
        SETTING_KEYS,
        VALID_PROVIDERS,
        VALID_RECAPTCHA_VERSIONS,
        generate_honeypot_field_name,
        get_config,
        is_configured,
        upsert_setting,
    )

    if not has_admin_card_access(current_user, 'admin_registration'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    if request.method == 'POST':
        provider = request.form.get('portal_bot_protection', 'none').strip()
        if provider not in VALID_PROVIDERS:
            provider = 'none'

        recaptcha_version = request.form.get('portal_recaptcha_version', 'v2').strip()
        if recaptcha_version not in VALID_RECAPTCHA_VERSIONS:
            recaptcha_version = 'v2'

        register_enabled = request.form.get('portal_bot_protection_register') == 'on'
        login_enabled = request.form.get('portal_bot_protection_login') == 'on'
        share_edit_enabled = request.form.get('portal_bot_protection_share_edit') == 'on'
        mailbox_enabled = request.form.get('portal_bot_protection_mailbox') == 'on'
        surveys_enabled = request.form.get('portal_bot_protection_surveys') == 'on'

        recaptcha_site_key = request.form.get('portal_recaptcha_site_key', '').strip()
        recaptcha_secret_key = request.form.get('portal_recaptcha_secret_key', '').strip()
        turnstile_site_key = request.form.get('portal_turnstile_site_key', '').strip()
        turnstile_secret_key = request.form.get('portal_turnstile_secret_key', '').strip()

        existing = get_config()
        if not recaptcha_secret_key:
            recaptcha_secret_key = existing.get('recaptcha_secret_key', '')
        if not turnstile_secret_key:
            turnstile_secret_key = existing.get('turnstile_secret_key', '')

        pending_config = {
            'provider': provider,
            'register_enabled': register_enabled,
            'login_enabled': login_enabled,
            'share_edit_enabled': share_edit_enabled,
            'mailbox_enabled': mailbox_enabled,
            'surveys_enabled': surveys_enabled,
            'recaptcha_version': recaptcha_version,
            'recaptcha_site_key': recaptcha_site_key,
            'recaptcha_secret_key': recaptcha_secret_key,
            'turnstile_site_key': turnstile_site_key,
            'turnstile_secret_key': turnstile_secret_key,
            'honeypot_field': _get_setting_value_for_admin(SETTING_KEYS['honeypot_field']),
        }

        if provider in {'recaptcha', 'turnstile'} and not is_configured(pending_config):
            flash(translate('settings.admin.registration.flash_keys_required'), 'danger')
            return redirect(url_for('settings.admin_registration'))

        upsert_setting(SETTING_KEYS['provider'], provider)
        upsert_setting(SETTING_KEYS['register_enabled'], 'true' if register_enabled else 'false')
        upsert_setting(SETTING_KEYS['login_enabled'], 'true' if login_enabled else 'false')
        upsert_setting(SETTING_KEYS['share_edit_enabled'], 'true' if share_edit_enabled else 'false')
        upsert_setting(SETTING_KEYS['mailbox_enabled'], 'true' if mailbox_enabled else 'false')
        upsert_setting(SETTING_KEYS['surveys_enabled'], 'true' if surveys_enabled else 'false')
        upsert_setting(SETTING_KEYS['recaptcha_version'], recaptcha_version)
        upsert_setting(SETTING_KEYS['recaptcha_site_key'], recaptcha_site_key)
        upsert_setting(SETTING_KEYS['recaptcha_secret_key'], recaptcha_secret_key)
        upsert_setting(SETTING_KEYS['turnstile_site_key'], turnstile_site_key)
        upsert_setting(SETTING_KEYS['turnstile_secret_key'], turnstile_secret_key)

        if provider == 'honeypot':
            honeypot_field = pending_config['honeypot_field'] or generate_honeypot_field_name()
            upsert_setting(SETTING_KEYS['honeypot_field'], honeypot_field)

        db.session.commit()
        return _settings_save_response(True, translate('settings.autosave.saved'), 'settings.admin_registration')

    config = get_config()
    return render_template('settings/admin_registration.html', config=config)


def _get_setting_value_for_admin(key: str) -> str:
    setting = SystemSettings.query.filter_by(key=key).first()
    return setting.value.strip() if setting and setting.value else ''


@settings_bp.route('/admin/file-settings', methods=['GET', 'POST'])
@login_required
def admin_file_settings():
    """File settings (admin only)."""
    if not has_admin_card_access(current_user, 'admin_files'):
        flash(translate('settings.admin.file_settings.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.models.file import FileStorageException
    from app.utils.file_storage_limits import (
        SETTING_MAX_FILE,
        SETTING_QUOTA_BYTES,
        SETTING_QUOTA_ENABLED,
        bytes_from_value_unit,
        format_bytes_de,
        get_default_quota,
        get_global_max_file_size,
        is_quota_enabled,
        split_bytes_for_ui,
        sync_flask_max_content_length,
    )

    def _upsert_text(key: str, value: str, description: str | None = None):
        setting = SystemSettings.query.filter_by(key=key).first()
        if setting:
            setting.value = value
        else:
            db.session.add(SystemSettings(key=key, value=value, description=description))

    if request.method == 'POST':
        action = (request.form.get('storage_action') or 'save').strip().lower()

        if action == 'delete_exception':
            exc_id = request.form.get('exception_id', type=int)
            row = FileStorageException.query.get(exc_id) if exc_id else None
            if row:
                db.session.delete(row)
                db.session.commit()
                try:
                    sync_flask_max_content_length(current_app._get_current_object())
                except Exception:
                    pass
                flash(translate('settings.admin.file_settings.flash_exception_deleted'), 'success')
            return _settings_redirect('settings.admin_file_settings')

        if action == 'add_exception':
            user_id = request.form.get('exception_user_id', type=int)
            user = User.query.filter_by(id=user_id, is_active=True).first() if user_id else None
            if not user or user.is_guest:
                flash(translate('settings.admin.file_settings.flash_exception_user_invalid'), 'danger')
                return _settings_redirect('settings.admin_file_settings')
            if FileStorageException.query.filter_by(user_id=user.id).first():
                flash(translate('settings.admin.file_settings.flash_exception_exists'), 'warning')
                return _settings_redirect('settings.admin_file_settings')

            max_override = None
            if request.form.get('exception_max_file_custom') == 'on':
                max_override = bytes_from_value_unit(
                    request.form.get('exception_max_file_value', '100'),
                    request.form.get('exception_max_file_unit', 'MB'),
                )
                if max_override < 1:
                    flash(translate('settings.admin.file_settings.flash_invalid_size'), 'danger')
                    return _settings_redirect('settings.admin_file_settings')

            quota_override = None
            if request.form.get('exception_quota_custom') == 'on':
                quota_override = bytes_from_value_unit(
                    request.form.get('exception_quota_value', '15'),
                    request.form.get('exception_quota_unit', 'GB'),
                )

            if max_override is None and quota_override is None:
                flash(translate('settings.admin.file_settings.flash_exception_empty'), 'warning')
                return _settings_redirect('settings.admin_file_settings')

            db.session.add(FileStorageException(
                user_id=user.id,
                max_file_size_bytes=max_override,
                quota_bytes=quota_override,
            ))
            db.session.commit()
            try:
                sync_flask_max_content_length(current_app._get_current_object())
            except Exception:
                pass
            flash(translate('settings.admin.file_settings.flash_exception_added'), 'success')
            return _settings_redirect('settings.admin_file_settings')

        # Feature Flags: Dateien
        from app.utils.document_formats import (
            FORMAT_OFFICE,
            FORMAT_OPENDOCUMENT,
            SETTING_DOCUMENT_FORMAT,
        )

        dropbox_enabled = request.form.get('files_dropbox_enabled') == 'on'
        sharing_enabled = request.form.get('files_sharing_enabled') == 'on'
        webdav_enabled = request.form.get('files_webdav_enabled') == 'on'
        document_format = (request.form.get('files_document_format') or FORMAT_OFFICE).strip().lower()
        if document_format not in (FORMAT_OFFICE, FORMAT_OPENDOCUMENT):
            document_format = FORMAT_OFFICE
        _upsert_text('files_dropbox_enabled', str(dropbox_enabled))
        _upsert_text('files_sharing_enabled', str(sharing_enabled))
        _upsert_text('files_webdav_enabled', str(webdav_enabled))
        _upsert_text(
            SETTING_DOCUMENT_FORMAT,
            document_format,
            'Format für neue Dokumente: office (docx/xlsx/pptx) oder opendocument (odt/ods/odp)',
        )

        max_file_bytes = bytes_from_value_unit(
            request.form.get('files_max_file_value', '100'),
            request.form.get('files_max_file_unit', 'MB'),
        )
        if max_file_bytes < 1:
            flash(translate('settings.admin.file_settings.flash_invalid_size'), 'danger')
            return _settings_redirect('settings.admin_file_settings')

        quota_enabled = request.form.get('files_storage_quota_enabled') == 'on'
        quota_bytes = bytes_from_value_unit(
            request.form.get('files_quota_value', '15'),
            request.form.get('files_quota_unit', 'GB'),
        )

        _upsert_text(SETTING_MAX_FILE, str(max_file_bytes), 'Maximale Dateigroesse in Bytes (global)')
        _upsert_text(SETTING_QUOTA_ENABLED, str(quota_enabled).lower(), 'Speicherkontingente aktiv')
        _upsert_text(SETTING_QUOTA_BYTES, str(max(0, quota_bytes)), 'Standard-Speicherkontingent pro Nutzer')

        # Nextcloud-Einstellungen für Dateien
        import json as _json
        from app.models.team import Team
        from app.utils.nextcloud_settings import (
            SETTING_NC_ENABLED,
            SETTING_NC_EUROOFFICE,
            SETTING_NC_MD_EDIT,
            SETTING_NC_MODE,
            SETTING_NC_PRIVATE_BASE,
            SETTING_NC_PRIVATE_ENABLED,
            SETTING_NC_PUBLIC_ACCESS,
            SETTING_NC_PUBLIC_ENABLED,
            SETTING_NC_PUBLIC_PATH,
            SETTING_NC_TEAM_MAPPINGS,
            SETTING_NC_WEBDAV_LOCKS,
            VALID_PUBLIC_ACCESS_MODES,
            VALID_STORAGE_MODES,
            normalize_remote_path,
        )

        nc_enabled = request.form.get('files_nextcloud_enabled') == 'on'
        nc_mode = (request.form.get('files_storage_mode') or 'local').strip().lower()
        if nc_mode not in VALID_STORAGE_MODES:
            nc_mode = 'local'
        nc_eurooffice = request.form.get('files_nextcloud_eurooffice_enabled') == 'on'
        nc_md = request.form.get('files_nextcloud_markdown_enabled') == 'on'
        nc_locks = request.form.get('files_nextcloud_webdav_locks_enabled') == 'on'
        nc_private_enabled = request.form.get('files_nextcloud_private_enabled') == 'on'
        nc_private_base = normalize_remote_path(request.form.get('files_nextcloud_private_base_path')) or '/Ablage'
        nc_public_enabled = request.form.get('files_nextcloud_public_enabled') == 'on'
        nc_public_path = normalize_remote_path(request.form.get('files_nextcloud_public_path')) or '/Public'
        nc_public_access = (request.form.get('files_nextcloud_public_access') or 'all').strip().lower()
        if nc_public_access not in VALID_PUBLIC_ACCESS_MODES:
            nc_public_access = 'all'

        team_mappings = {}
        for t in Team.query.order_by(Team.name.asc()).all():
            t_path = normalize_remote_path(request.form.get(f'nc_team_path_{t.id}'))
            t_enabled = request.form.get(f'nc_team_enabled_{t.id}') == 'on'
            if t_path:
                team_mappings[str(t.id)] = {'path': t_path, 'enabled': t_enabled}

        _upsert_text(SETTING_NC_ENABLED, str(nc_enabled).lower(), 'Nextcloud-Integration für Dateien aktiv')
        _upsert_text(SETTING_NC_MODE, nc_mode, 'Speicher-Modus: local, nextcloud oder hybrid')
        _upsert_text(SETTING_NC_EUROOFFICE, str(nc_eurooffice).lower(), 'Euro-Office Live-Coop für Nextcloud')
        _upsert_text(SETTING_NC_MD_EDIT, str(nc_md).lower(), 'Markdown-Bearbeitung für Nextcloud')
        _upsert_text(SETTING_NC_WEBDAV_LOCKS, str(nc_locks).lower(), 'Nextcloud WebDAV-Locks bei Bearbeitung')
        _upsert_text(SETTING_NC_PRIVATE_ENABLED, str(nc_private_enabled).lower(), 'Nextcloud Meine Ablage aktiv')
        _upsert_text(SETTING_NC_PRIVATE_BASE, nc_private_base, 'Nextcloud Basis-Pfad für Meine Ablage')
        _upsert_text(SETTING_NC_PUBLIC_ENABLED, str(nc_public_enabled).lower(), 'Nextcloud Public-Bereich aktiv')
        _upsert_text(SETTING_NC_PUBLIC_PATH, nc_public_path, 'Nextcloud Pfad für Public-Bereich')
        _upsert_text(SETTING_NC_PUBLIC_ACCESS, nc_public_access, 'Nextcloud Public-Zugriffsbeschränkung')
        _upsert_text(SETTING_NC_TEAM_MAPPINGS, _json.dumps(team_mappings, ensure_ascii=False), 'Nextcloud Team-Ordner-Zuweisungen')

        from app.utils.files_trash_retention import set_trash_retention_days
        try:
            trash_days = int(request.form.get('files_trash_retention_days', '30') or 30)
        except (TypeError, ValueError):
            trash_days = 30
        if trash_days < 0:
            trash_days = 0
        if trash_days > 3650:
            trash_days = 3650
        set_trash_retention_days(trash_days)

        db.session.commit()
        try:
            sync_flask_max_content_length(current_app._get_current_object())
        except Exception as sync_err:
            current_app.logger.warning('MAX_CONTENT_LENGTH sync failed: %s', sync_err)

        return _settings_save_response(
            True,
            translate('settings.admin.file_settings.flash_updated'),
            'settings.admin_file_settings',
        )

    # GET
    from app.utils.document_formats import FORMAT_OFFICE, get_document_format

    dropbox_setting = SystemSettings.query.filter_by(key='files_dropbox_enabled').first()
    sharing_setting = SystemSettings.query.filter_by(key='files_sharing_enabled').first()
    webdav_setting = SystemSettings.query.filter_by(key='files_webdav_enabled').first()
    private_setting = SystemSettings.query.filter_by(key='files_private_folders_enabled').first()
    team_setting = SystemSettings.query.filter_by(key='files_team_folders_enabled').first()

    files_dropbox_enabled = (dropbox_setting and str(dropbox_setting.value).lower() == 'true') or False
    files_sharing_enabled = (sharing_setting and str(sharing_setting.value).lower() == 'true') or False
    files_webdav_enabled = (webdav_setting and str(webdav_setting.value).lower() == 'true') or False
    from app.utils.private_files import is_private_folders_enabled, is_team_folders_enabled
    files_private_folders_enabled = is_private_folders_enabled()
    files_team_folders_enabled = is_team_folders_enabled()
    files_document_format = get_document_format() or FORMAT_OFFICE
    webdav_url = f"{request.url_root.rstrip('/')}/webdav"

    max_file_value, max_file_unit = split_bytes_for_ui(get_global_max_file_size())
    quota_value, quota_unit = split_bytes_for_ui(get_default_quota())
    quota_enabled = is_quota_enabled()

    from app.utils.files_trash_retention import get_trash_retention_days
    files_trash_retention_days = get_trash_retention_days()

    exceptions = (
        FileStorageException.query
        .order_by(FileStorageException.id.desc())
        .all()
    )
    exception_user_ids = {e.user_id for e in exceptions}
    users_q = User.query.filter(User.is_active.is_(True), User.is_guest.is_(False))
    if exception_user_ids:
        users_q = users_q.filter(~User.id.in_(exception_user_ids))
    users_for_exceptions = users_q.order_by(User.last_name.asc(), User.first_name.asc()).all()

    exception_rows = []
    for exc in exceptions:
        u = exc.user
        name = ''
        if u:
            name = f'{u.first_name or ""} {u.last_name or ""}'.strip() or (u.email or f'#{u.id}')
        else:
            name = f'#{exc.user_id}'
        exception_rows.append({
            'id': exc.id,
            'user_id': exc.user_id,
            'name': name,
            'email': getattr(u, 'email', '') or '',
            'max_file_label': format_bytes_de(exc.max_file_size_bytes) if exc.max_file_size_bytes else None,
            'quota_label': format_bytes_de(exc.quota_bytes) if exc.quota_bytes is not None else None,
        })

    from app.models.team import Team
    from app.utils.integrations import nextcloud_configured
    from app.utils.nextcloud_settings import (
        SETTING_NC_ENABLED,
        SETTING_NC_EUROOFFICE,
        SETTING_NC_MD_EDIT,
        SETTING_NC_MODE,
        SETTING_NC_PRIVATE_BASE,
        SETTING_NC_PRIVATE_ENABLED,
        SETTING_NC_PUBLIC_ACCESS,
        SETTING_NC_PUBLIC_ENABLED,
        SETTING_NC_PUBLIC_PATH,
        SETTING_NC_WEBDAV_LOCKS,
        get_nextcloud_team_mappings,
    )
    from app.utils.system_settings_cache import get_setting as _nc_text, setting_bool as _nc_bool

    nc_teams = Team.query.order_by(Team.name.asc()).all()
    nc_team_mappings = get_nextcloud_team_mappings()

    return render_template(
        'settings/admin_file_settings.html',
        files_dropbox_enabled=files_dropbox_enabled,
        files_sharing_enabled=files_sharing_enabled,
        files_webdav_enabled=files_webdav_enabled,
        webdav_url=webdav_url,
        files_private_folders_enabled=files_private_folders_enabled,
        files_team_folders_enabled=files_team_folders_enabled,
        files_document_format=files_document_format,
        max_file_value=max_file_value,
        max_file_unit=max_file_unit,
        quota_enabled=quota_enabled,
        quota_value=quota_value,
        quota_unit=quota_unit,
        exception_rows=exception_rows,
        users_for_exceptions=users_for_exceptions,
        size_units=('KB', 'MB', 'GB', 'TB'),
        files_trash_retention_days=files_trash_retention_days,
        nc_configured=nextcloud_configured(),
        nc_enabled=_nc_bool(SETTING_NC_ENABLED, False),
        nc_mode=(_nc_text(SETTING_NC_MODE, 'local') or 'local').lower(),
        nc_eurooffice=_nc_bool(SETTING_NC_EUROOFFICE, True),
        nc_md_edit=_nc_bool(SETTING_NC_MD_EDIT, True),
        nc_webdav_locks=_nc_bool(SETTING_NC_WEBDAV_LOCKS, True),
        nc_private_enabled=_nc_bool(SETTING_NC_PRIVATE_ENABLED, True),
        nc_private_base=_nc_text(SETTING_NC_PRIVATE_BASE, '/Ablage') or '/Ablage',
        nc_public_enabled=_nc_bool(SETTING_NC_PUBLIC_ENABLED, True),
        nc_public_path=_nc_text(SETTING_NC_PUBLIC_PATH, '/Public') or '/Public',
        nc_public_access=(_nc_text(SETTING_NC_PUBLIC_ACCESS, 'all') or 'all').lower(),
        nc_teams=nc_teams,
        nc_team_mappings=nc_team_mappings,
    )


@settings_bp.route('/admin/file-settings/nextcloud-folders', methods=['GET'])
@login_required
def admin_file_settings_nextcloud_folders():
    """List Nextcloud directories for the admin folder picker."""
    if not has_admin_card_access(current_user, 'admin_files'):
        return jsonify({'success': False, 'error': 'unauthorized'}), 403
    from app.utils.integrations import nextcloud_configured
    from app.utils.nextcloud_storage import get_portal_nextcloud_provider

    if not nextcloud_configured():
        return jsonify({'success': False, 'error': translate('settings.admin.file_settings.nc_not_configured')}), 400
    path = (request.args.get('path') or '').strip().strip('/')
    try:
        provider = get_portal_nextcloud_provider()
        entries = provider.list_children(path)
        folders = [{'name': e.name, 'path': '/' + (e.path or e.id).strip('/')} for e in entries if e.is_dir]
        return jsonify({'success': True, 'path': ('/' + path) if path else '/', 'folders': folders})
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 502


def _upsert_bool_setting(key, enabled):
    setting = SystemSettings.query.filter_by(key=key).first()
    if setting:
        setting.value = str(enabled)
    else:
        db.session.add(SystemSettings(key=key, value=str(enabled)))


@settings_bp.route('/admin/calendar-settings', methods=['GET', 'POST'])
@login_required
def admin_calendar_settings():
    """Calendar module settings (admin only)."""
    if not has_admin_card_access(current_user, 'admin_calendar'):
        flash(translate('settings.admin.calendar_settings.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    if request.method == 'POST':
        export_enabled = request.form.get('calendar_export_enabled') == 'on'
        import_enabled = request.form.get('calendar_import_enabled') == 'on'

        _upsert_bool_setting('calendar_export_enabled', export_enabled)
        _upsert_bool_setting('calendar_import_enabled', import_enabled)

        from app.utils.nextcloud_calendar_settings import (
            SETTING_NC_CAL_ENABLED,
            SETTING_NC_CAL_EVENTS_INTERNAL_ID,
            SETTING_NC_CAL_EVENTS_NC_URL,
            SETTING_NC_CAL_EVENTS_TARGET,
            SETTING_NC_CAL_MODE,
            VALID_CALENDAR_MODES,
            VALID_EVENTS_TARGETS,
            upsert_calendar_setting,
        )

        nc_cal_enabled = request.form.get('calendar_nextcloud_enabled') == 'on'
        nc_cal_mode = (request.form.get('calendar_storage_mode') or 'local').strip().lower()
        if nc_cal_mode not in VALID_CALENDAR_MODES:
            nc_cal_mode = 'local'
        nc_events_target = (request.form.get('calendar_events_sync_target') or 'internal').strip().lower()
        if nc_events_target not in VALID_EVENTS_TARGETS:
            nc_events_target = 'internal'
        nc_events_nc_url = (request.form.get('calendar_events_nextcloud_url') or '').strip()
        nc_events_internal_id = (request.form.get('calendar_events_internal_id') or '').strip()

        upsert_calendar_setting(SETTING_NC_CAL_ENABLED, str(nc_cal_enabled).lower(), 'Nextcloud-Kalender aktiv')
        upsert_calendar_setting(SETTING_NC_CAL_MODE, nc_cal_mode, 'Kalender-Modus: local, nextcloud oder hybrid')
        upsert_calendar_setting(SETTING_NC_CAL_EVENTS_TARGET, nc_events_target, 'Veranstaltungen-Sync Ziel: internal oder nextcloud')
        upsert_calendar_setting(SETTING_NC_CAL_EVENTS_NC_URL, nc_events_nc_url, 'Nextcloud-Kalender URL für Veranstaltungen')
        upsert_calendar_setting(SETTING_NC_CAL_EVENTS_INTERNAL_ID, nc_events_internal_id, 'Interner Kalender-ID für Veranstaltungen')

        db.session.commit()

        from app.utils.multi_calendars import (
            backfill_space_calendars,
            ensure_imported_calendar_for_source,
            fold_events_calendar_into_public,
            get_or_create_events_calendar,
            get_public_calendar,
            is_calendar_personal_enabled,
            is_calendar_team_enabled,
        )
        from app.models.calendar import CalendarEvent, CalendarSyncSource

        multi_enabled = is_calendar_personal_enabled() or is_calendar_team_enabled()
        if multi_enabled:
            try:
                backfill_space_calendars()
                public = get_public_calendar()
                events_cal = get_or_create_events_calendar()
                CalendarEvent.query.filter(CalendarEvent.calendar_id.is_(None)).update(
                    {CalendarEvent.calendar_id: public.id},
                    synchronize_session=False,
                )
                booking_or_event_ids = set()
                for row in CalendarEvent.query.filter(
                    CalendarEvent.calendar_id == public.id,
                    CalendarEvent.booking_request_id.isnot(None),
                ).with_entities(CalendarEvent.id).all():
                    booking_or_event_ids.add(row[0])
                try:
                    from app.models.event import EventAppointment
                    for row in EventAppointment.query.filter(
                        EventAppointment.calendar_event_id.isnot(None)
                    ).with_entities(EventAppointment.calendar_event_id).all():
                        booking_or_event_ids.add(row[0])
                except Exception:
                    pass
                if booking_or_event_ids:
                    CalendarEvent.query.filter(
                        CalendarEvent.id.in_(list(booking_or_event_ids)),
                        CalendarEvent.calendar_id == public.id,
                    ).update(
                        {CalendarEvent.calendar_id: events_cal.id},
                        synchronize_session=False,
                    )
                sync_sources = CalendarSyncSource.query.all()
                source_ids = [s.id for s in sync_sources]
                existing_source_cals = (
                    {
                        c.sync_source_id: c
                        for c in Calendar.query.filter(Calendar.sync_source_id.in_(source_ids)).all()
                    }
                    if source_ids else {}
                )
                for source in sync_sources:
                    cal = existing_source_cals.get(source.id) or ensure_imported_calendar_for_source(source)
                    CalendarEvent.query.filter_by(sync_source_id=source.id).update(
                        {CalendarEvent.calendar_id: cal.id},
                        synchronize_session=False,
                    )
                db.session.commit()
            except Exception as exc:
                db.session.rollback()
                current_app.logger.error('Fehler beim Aktivieren Multi-Kalender: %s', exc)
        else:
            try:
                fold_events_calendar_into_public()
                db.session.commit()
            except Exception as exc:
                db.session.rollback()
                current_app.logger.error('Fehler beim Deaktivieren Multi-Kalender: %s', exc)

        return _settings_save_response(
            True,
            translate('settings.admin.calendar_settings.flash_updated'),
            'settings.admin_calendar_settings',
        )

    from app.models.calendar import Calendar
    from app.utils.integrations import nextcloud_configured
    from app.utils.multi_calendars import (
        is_calendar_export_enabled,
        is_calendar_import_enabled,
        is_calendar_personal_enabled,
        is_calendar_team_enabled,
    )
    from app.utils.nextcloud_calendar_settings import (
        SETTING_NC_CAL_ENABLED,
        SETTING_NC_CAL_EVENTS_INTERNAL_ID,
        SETTING_NC_CAL_EVENTS_NC_URL,
        SETTING_NC_CAL_EVENTS_TARGET,
        SETTING_NC_CAL_MODE,
    )
    from app.utils.system_settings_cache import get_setting as _cal_text, setting_bool as _cal_bool

    internal_calendars = (
        Calendar.query.filter(
            Calendar.storage_backend == 'local',
            Calendar.calendar_type.in_(['public', 'events', 'team']),
        )
        .order_by(Calendar.name.asc())
        .all()
    )
    nextcloud_calendars = (
        Calendar.query.filter_by(storage_backend='nextcloud')
        .order_by(Calendar.name.asc())
        .all()
    )

    return render_template(
        'settings/admin_calendar_settings.html',
        calendar_personal_enabled=is_calendar_personal_enabled(),
        calendar_team_enabled=is_calendar_team_enabled(),
        calendar_export_enabled=is_calendar_export_enabled(),
        calendar_import_enabled=is_calendar_import_enabled(),
        nc_cal_configured=nextcloud_configured(),
        nc_cal_enabled=_cal_bool(SETTING_NC_CAL_ENABLED, False),
        nc_cal_mode=(_cal_text(SETTING_NC_CAL_MODE, 'local') or 'local').lower(),
        nc_events_target=(_cal_text(SETTING_NC_CAL_EVENTS_TARGET, 'internal') or 'internal').lower(),
        nc_events_nc_url=_cal_text(SETTING_NC_CAL_EVENTS_NC_URL, '') or '',
        nc_events_internal_id=_cal_text(SETTING_NC_CAL_EVENTS_INTERNAL_ID, '') or '',
        internal_calendars=internal_calendars,
        nextcloud_calendars=nextcloud_calendars,
    )


@settings_bp.route('/admin/calendar-settings/nextcloud-calendars', methods=['GET'])
@login_required
def admin_calendar_settings_nextcloud_calendars():
    """Discover Nextcloud CalDAV calendars for the admin settings dropdown."""
    if not has_admin_card_access(current_user, 'admin_calendar'):
        return jsonify({'success': False, 'error': 'unauthorized'}), 403
    from app.utils.integrations import nextcloud_configured
    from app.utils.nextcloud_calendar_sync import sync_nextcloud_calendars

    if not nextcloud_configured():
        return jsonify({'success': False, 'error': translate('settings.admin.file_settings.nc_not_configured')}), 400
    try:
        cals = sync_nextcloud_calendars(force=True)
        return jsonify({
            'success': True,
            'calendars': [
                {
                    'id': c.id,
                    'name': c.name,
                    'url': c.remote_url,
                    'color': c.color,
                    'read_only': bool(c.remote_read_only),
                }
                for c in cals
            ],
        })
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 502


@settings_bp.route('/admin/modules', methods=['GET', 'POST'])
@login_required
def admin_modules():
    """Module settings (admin only)."""
    if not has_admin_card_access(current_user, 'admin_modules'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    if request.method == 'POST':
        from app.utils.common import AVAILABLE_MODULES
        from app.utils.bot_protection import upsert_setting
        from app.utils.module_visibility_settings import (
            SETTING_ALLOW_PRIVATE,
            SETTING_ALLOW_PUBLIC,
            SETTING_ALLOW_TEAM,
            sync_legacy_visibility_keys,
        )

        modules = {key: request.form.get(key) == 'on' for key in AVAILABLE_MODULES}
        from app.utils.mirotalk import mirotalk_configured
        from app.utils.canvas import is_hycanvas_installed
        # Meetings nur mit MiroTalk — ohne URL immer aus (kein „stuck“ True in der DB)
        if not mirotalk_configured():
            modules['module_meetings'] = False
        if not is_hycanvas_installed():
            modules['module_canvas'] = False
        existing_settings = {
            s.key: s
            for s in SystemSettings.query.filter(
                SystemSettings.key.in_(
                    list(AVAILABLE_MODULES) + [SETTING_ALLOW_PRIVATE, SETTING_ALLOW_TEAM, SETTING_ALLOW_PUBLIC]
                )
            ).all()
        }

        for module_key, enabled in modules.items():
            target_val = str(enabled)
            module_setting = existing_settings.get(module_key)
            if module_setting:
                if module_setting.value != target_val:
                    module_setting.value = target_val
            else:
                db.session.add(SystemSettings(key=module_key, value=target_val, description=f'Modul {module_key} aktiviert'))

        allow_private = request.form.get('modules_allow_private') == 'on'
        allow_team = request.form.get('modules_allow_team') == 'on'
        allow_public = request.form.get('modules_allow_public') == 'on'

        prev_private = (existing_settings.get(SETTING_ALLOW_PRIVATE).value if existing_settings.get(SETTING_ALLOW_PRIVATE) else None)
        prev_team = (existing_settings.get(SETTING_ALLOW_TEAM).value if existing_settings.get(SETTING_ALLOW_TEAM) else None)
        prev_public = (existing_settings.get(SETTING_ALLOW_PUBLIC).value if existing_settings.get(SETTING_ALLOW_PUBLIC) else None)

        upsert_setting(SETTING_ALLOW_PRIVATE, str(allow_private).lower(), 'Module: Private Varianten')
        upsert_setting(SETTING_ALLOW_TEAM, str(allow_team).lower(), 'Module: Team-Varianten')
        upsert_setting(SETTING_ALLOW_PUBLIC, str(allow_public).lower(), 'Module: Public-Varianten')

        if (
            prev_private != str(allow_private).lower()
            or prev_team != str(allow_team).lower()
            or prev_public != str(allow_public).lower()
        ):
            sync_legacy_visibility_keys(allow_private, allow_team, allow_public)

        from app.utils.pdf_letterhead import PDF_LETTERHEAD_MODULES, letterhead_setting_key
        for mod_key, _icon, _label_key in PDF_LETTERHEAD_MODULES:
            lh_key = letterhead_setting_key(mod_key)
            lh_enabled = request.form.get(lh_key) == 'on'
            upsert_setting(lh_key, str(lh_enabled).lower(), f'PDF-Briefkopf für {mod_key}')

        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        from app.utils.system_settings_cache import invalidate_system_settings_cache
        invalidate_system_settings_cache()
        if modules.get('module_email'):
            try:
                from flask import current_app
                from app.blueprints.email.scheduler import start_email_sync, wake_email_sync_scheduler
                start_email_sync(current_app._get_current_object())
                wake_email_sync_scheduler()
            except Exception:
                pass
        return _settings_save_response(
            True,
            translate('settings.autosave.saved'),
            'settings.admin_modules',
            full_reload=True,
        )
    
    # Get module settings — immer frisch aus der DB laden (auch ohne Redis multi-worker-sicher)
    from app.utils.system_settings_cache import invalidate_system_settings_cache
    invalidate_system_settings_cache(bump_remote=False)
    from app.utils.common import is_module_enabled, AVAILABLE_MODULES
    from app.utils.module_visibility_settings import (
        is_global_private_enabled,
        is_global_public_enabled,
        is_global_team_enabled,
    )
    from app.utils.mirotalk import mirotalk_configured
    from app.utils.canvas import is_hycanvas_installed
    from app.utils.pdf_letterhead import (
        PDF_LETTERHEAD_MODULES,
        get_portal_letterhead_path,
        is_pdf_letterhead_enabled,
        letterhead_setting_key,
    )
    module_flags = {f'{key}_enabled': is_module_enabled(key) for key in AVAILABLE_MODULES}
    pdf_letterhead_modules = [
        {
            'key': mod_key,
            'setting_key': letterhead_setting_key(mod_key),
            'icon': icon,
            'label_key': label_key,
            'enabled': is_pdf_letterhead_enabled(mod_key),
            'module_enabled': is_module_enabled(mod_key),
        }
        for mod_key, icon, label_key in PDF_LETTERHEAD_MODULES
    ]

    return render_template(
        'settings/admin_modules.html',
        modules_allow_private=is_global_private_enabled(),
        modules_allow_team=is_global_team_enabled(),
        modules_allow_public=is_global_public_enabled(),
        mirotalk_ready=mirotalk_configured(),
        hycanvas_installed=is_hycanvas_installed(),
        pdf_letterhead_modules=pdf_letterhead_modules,
        has_portal_letterhead=bool(get_portal_letterhead_path()),
        **module_flags,
    )


@settings_bp.route('/admin/canvas')
@login_required
def admin_canvas_settings():
    """Canvas- / HyCanvas-Moduleinstellungen (Benutzer, Registrierung & Speicher)."""
    if not has_admin_card_access(current_user, 'admin_canvas'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.canvas import (
        get_hycanvas_asset_quota_display,
        is_hycanvas_registration_enabled,
        list_hycanvas_accounts,
        sync_hycanvas_registration_db_guard,
    )

    reg_enabled = is_hycanvas_registration_enabled()
    sync_hycanvas_registration_db_guard(reg_enabled)
    quota_val, quota_unit = get_hycanvas_asset_quota_display()
    hycanvas_accounts, hycanvas_accounts_error = list_hycanvas_accounts()
    return render_template(
        'settings/admin_canvas.html',
        hycanvas_registration_enabled=reg_enabled,
        hycanvas_asset_quota_value=quota_val,
        hycanvas_asset_quota_unit=quota_unit,
        hycanvas_accounts=hycanvas_accounts,
        hycanvas_accounts_error=hycanvas_accounts_error,
    )


@settings_bp.route('/admin/modules/hycanvas/settings', methods=['POST'])
@login_required
def admin_hycanvas_settings():
    """Speichert HyCanvas-Registrierungs- und Speicherplatz-Einstellungen."""
    if not has_admin_card_access(current_user, 'admin_canvas'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.canvas import (
        get_hycanvas_asset_quota_display,
        set_hycanvas_asset_quota,
        set_hycanvas_registration_enabled,
    )

    reg_enabled = request.form.get('hycanvas_registration_enabled') == 'on'
    set_hycanvas_registration_enabled(reg_enabled)

    quota_raw = (request.form.get('hycanvas_asset_quota_value') or '').strip()
    quota_unit = (request.form.get('hycanvas_asset_quota_unit') or 'MB').strip().upper()
    if quota_unit not in ('MB', 'GB', 'TB', 'PB'):
        quota_unit = 'MB'
    try:
        quota_val = max(0, int(quota_raw))
    except ValueError:
        quota_val, quota_unit = get_hycanvas_asset_quota_display()

    env_updated = set_hycanvas_asset_quota(quota_val, quota_unit)
    if env_updated:
        flash(translate('settings.admin.admin_modules.hycanvas.settings_saved_env'), 'success')
    else:
        flash(translate('settings.admin.admin_modules.hycanvas.settings_saved'), 'success')
    return redirect(url_for('settings.admin_canvas_settings'))


@settings_bp.route('/admin/modules/hycanvas/restart', methods=['POST'])
@login_required
def admin_hycanvas_restart():
    """Startet den HyCanvas-Docker-Container neu, um .env-Änderungen zu übernehmen."""
    if not has_admin_card_access(current_user, 'admin_canvas'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.canvas import restart_hycanvas_container

    ok, err = restart_hycanvas_container()
    if ok:
        flash(translate('settings.admin.admin_modules.hycanvas.restart_ok'), 'success')
    else:
        flash(translate('settings.admin.admin_modules.hycanvas.restart_failed', error=err or 'unknown'), 'danger')
    return redirect(url_for('settings.admin_canvas_settings'))


@settings_bp.route('/admin/modules/hycanvas/accounts/<hycanvas_user_id>/toggle', methods=['POST'])
@login_required
def admin_hycanvas_account_toggle(hycanvas_user_id):
    """Sperrt oder entsperrt einen HyCanvas-Benutzeraccount."""
    if not has_admin_card_access(current_user, 'admin_canvas'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.canvas import set_hycanvas_account_blocked

    block = request.form.get('action') == 'block'
    ok, err = set_hycanvas_account_blocked(hycanvas_user_id, block)
    if ok:
        key = (
            'settings.admin.admin_modules.hycanvas.account_blocked_flash'
            if block
            else 'settings.admin.admin_modules.hycanvas.account_unblocked_flash'
        )
        flash(translate(key), 'success')
    else:
        base_msg = translate('settings.admin.admin_modules.hycanvas.account_action_failed')
        if err and err not in ('error', 'no_db', 'no_users_table', 'not_found'):
            flash(f'{base_msg} ({err})', 'danger')
        else:
            flash(base_msg, 'danger')
    return redirect(url_for('settings.admin_canvas_settings'))


@settings_bp.route('/admin/modules/hycanvas/accounts/<hycanvas_user_id>/delete', methods=['POST'])
@login_required
def admin_hycanvas_account_delete(hycanvas_user_id):
    """Löscht einen HyCanvas-Benutzeraccount aus der HyCanvas-Datenbank."""
    if not has_admin_card_access(current_user, 'admin_canvas'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.canvas import delete_hycanvas_account

    ok, err = delete_hycanvas_account(hycanvas_user_id)
    if ok:
        flash(translate('settings.admin.admin_modules.hycanvas.account_deleted_flash'), 'success')
    else:
        base_msg = translate('settings.admin.admin_modules.hycanvas.account_action_failed')
        if err and err not in ('error', 'no_db', 'no_users_table', 'not_found'):
            flash(f'{base_msg} ({err})', 'danger')
        else:
            flash(base_msg, 'danger')
    return redirect(url_for('settings.admin_canvas_settings'))


@settings_bp.route('/admin/integrations', methods=['GET', 'POST'])
@login_required
def admin_integrations():
    """Google Cloud + Microsoft Azure Verknüpfungen (admin only)."""
    if not has_admin_card_access(current_user, 'admin_integrations'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.integrations import (
        get_google_credentials,
        get_microsoft_credentials,
        get_nextcloud_credentials,
        get_soundcloud_credentials,
        save_integrations_from_form,
        save_nextcloud_from_form,
        migrate_youtube_keys_to_system,
    )

    migrate_youtube_keys_to_system()

    if request.method == 'POST':
        save_integrations_from_form(request.form)
        save_nextcloud_from_form(request.form)
        from app.models.music import MusicSettings

        spotify_client_id = request.form.get('spotify_client_id', '').strip()
        spotify_client_secret = request.form.get('spotify_client_secret', '').strip()

        for key, value, desc in (
            ('spotify_client_id', spotify_client_id, 'Spotify OAuth Client ID'),
            ('spotify_client_secret', spotify_client_secret, 'Spotify Client Secret'),
        ):
            row = MusicSettings.query.filter_by(key=key).first()
            if row:
                row.value = value
            else:
                db.session.add(MusicSettings(key=key, value=value, description=desc))

        db.session.commit()
        return _settings_save_response(True, translate('settings.autosave.saved'), 'settings.admin_integrations')

    google = get_google_credentials()
    microsoft = get_microsoft_credentials()
    nextcloud = get_nextcloud_credentials(include_password=False)
    soundcloud = get_soundcloud_credentials()
    from app.utils.integrations import google_oauth_redirect_uri
    from app.models.music import MusicSettings

    spotify_client_id = MusicSettings.query.filter_by(key='spotify_client_id').first()
    spotify_client_secret = MusicSettings.query.filter_by(key='spotify_client_secret').first()

    return render_template(
        'settings/admin_integrations.html',
        google=google,
        microsoft=microsoft,
        nextcloud=nextcloud,
        soundcloud=soundcloud,
        google_redirect=google_oauth_redirect_uri(),
        microsoft_redirect=url_for('settings.mailbox_oauth_callback', provider='microsoft', _external=True),
        spotify_client_id=spotify_client_id.value if spotify_client_id else '',
        spotify_client_secret=spotify_client_secret.value if spotify_client_secret else '',
        spotify_redirect_uri=url_for('music.spotify_callback', _external=True),
    )


@settings_bp.route('/admin/integrations/nextcloud/test', methods=['POST'])
@login_required
def admin_integrations_nextcloud_test():
    """Test portal-wide Nextcloud WebDAV connection."""
    if not has_admin_card_access(current_user, 'admin_integrations'):
        return jsonify({'success': False, 'error': 'unauthorized'}), 403

    from app.utils.cloud_import.nextcloud import NextcloudProvider
    from app.utils.integrations import get_nextcloud_credentials

    data = request.get_json(silent=True) or request.form
    saved = get_nextcloud_credentials(include_password=True)
    server_url = (data.get('nextcloud_url') or saved.get('server_url') or '').strip().rstrip('/')
    username = (data.get('nextcloud_username') or saved.get('username') or '').strip()
    password = (data.get('nextcloud_password') or '').strip() or saved.get('app_password') or ''

    if not server_url or not username or not password:
        return jsonify({
            'success': False,
            'error': translate('settings.integrations.nextcloud_test_missing'),
        }), 400

    try:
        provider = NextcloudProvider(server_url=server_url, username=username, app_password=password)
        provider.test_connection()
        return jsonify({
            'success': True,
            'message': translate('settings.integrations.nextcloud_test_ok'),
        })
    except Exception as exc:
        return jsonify({
            'success': False,
            'error': f"{translate('settings.integrations.nextcloud_test_failed')}: {exc}",
        }), 400


@settings_bp.route('/admin/push-subscriptions', methods=['GET', 'POST'])
@login_required
def admin_push_subscriptions():
    """Legacy route — admin push page removed."""
    return redirect(url_for('settings.admin_system'))


def _admin_backup_ctx():
    return {
        'categories': SUPPORTED_CATEGORIES,
        'category_definitions': CATEGORY_DEFINITIONS,
        'category_sizes': estimate_backup_sizes(),
    }


@settings_bp.route('/admin/backup', methods=['GET', 'POST'])
@login_required
def admin_backup():
    """Backup Import/Export (admin only)."""
    if not has_admin_card_access(current_user, 'admin_backup'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    ctx = _admin_backup_ctx()

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'export':
            categories = request.form.getlist('export_categories')
            if not categories:
                flash(translate('settings.admin.backup.flash_no_export_categories'), 'danger')
                return render_template('settings/admin_backup.html', **ctx)

            try:
                timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.prismateams', mode='w', encoding='utf-8')
                temp_path = temp_file.name
                temp_file.close()

                result = export_backup(categories, temp_path)

                if result['success']:
                    @after_this_request
                    def _cleanup_temp_file(response):
                        try:
                            os.unlink(temp_path)
                        except OSError as cleanup_error:
                            current_app.logger.warning(f'Temporäre Backup-Datei konnte nicht gelöscht werden: {cleanup_error}')
                        return response

                    return send_file(
                        temp_path,
                        as_attachment=True,
                        download_name=f'backup_{timestamp}.prismateams',
                        mimetype='application/json'
                    )
                else:
                    os.unlink(temp_path)
                    flash(translate('settings.admin.backup.flash_export_error'), 'danger')
            except Exception as e:
                current_app.logger.error(f"Fehler beim Export: {str(e)}")
                try:
                    if 'temp_path' in locals() and os.path.exists(temp_path):
                        os.unlink(temp_path)
                except OSError as cleanup_error:
                    current_app.logger.warning(f'Temporäre Backup-Datei konnte nach Fehler nicht gelöscht werden: {cleanup_error}')
                flash(translate('settings.admin.backup.flash_export_error_detail', error=str(e)), 'danger')

        elif action == 'import':
            if 'backup_file' not in request.files:
                flash(translate('settings.admin.backup.flash_no_file'), 'danger')
                return render_template('settings/admin_backup.html', **ctx)

            file = request.files['backup_file']
            if file.filename == '':
                flash(translate('settings.admin.backup.flash_no_file'), 'danger')
                return render_template('settings/admin_backup.html', **ctx)

            if not file.filename.endswith('.prismateams'):
                flash(translate('settings.admin.backup.flash_invalid_extension'), 'danger')
                return render_template('settings/admin_backup.html', **ctx)

            try:
                temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.prismateams', mode='wb')
                file.save(temp_file.name)
                temp_path = temp_file.name
                temp_file.close()

                import_categories = request.form.getlist('import_categories')
                if not import_categories:
                    flash(translate('settings.admin.backup.flash_no_import_categories'), 'danger')
                    os.unlink(temp_path)
                    return render_template('settings/admin_backup.html', **ctx)

                reset_2fa = request.form.get('reset_2fa') == '1'
                result = import_backup(temp_path, import_categories, current_user.id, reset_2fa=reset_2fa)
                os.unlink(temp_path)

                if result['success']:
                    imported = ', '.join(result.get('imported', []))
                    flash(translate('settings.admin.backup.flash_import_success', categories=imported), 'success')
                else:
                    flash(translate('settings.admin.backup.flash_import_error', error=result.get("error", translate('common.unknown_error'))), 'danger')
            except Exception as e:
                current_app.logger.error(f"Fehler beim Import: {str(e)}")
                flash(translate('settings.admin.backup.flash_import_error', error=str(e)), 'danger')
                if 'temp_path' in locals():
                    try:
                        os.unlink(temp_path)
                    except OSError:
                        pass

    return render_template('settings/admin_backup.html', **ctx)


@settings_bp.route('/admin/backup/import-upload/init', methods=['POST'])
@login_required
def admin_backup_upload_init():
    """Startet einen chunked Upload für große .prismateams-Backups."""
    if not has_admin_card_access(current_user, 'admin_backup'):
        return jsonify({'success': False, 'error': translate('settings.admin.flash_unauthorized')}), 403
    data = request.get_json(silent=True) or {}
    try:
        from app.utils.backup.import_jobs import init_chunked_upload
        res = init_chunked_upload(
            filename=data.get('filename', ''),
            total_size=int(data.get('total_size') or 0),
            total_chunks=int(data.get('total_chunks') or 0),
            scope='admin',
            user_id=current_user.id,
        )
        return jsonify({'success': True, **res})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        current_app.logger.error('Backup chunked upload init failed: %s', exc)
        return jsonify({'success': False, 'error': str(exc)}), 500


@settings_bp.route('/admin/backup/import-upload/chunk', methods=['POST'])
@login_required
def admin_backup_upload_chunk():
    """Nimmt einen einzelnen Chunk eines .prismateams-Backups entgegen."""
    if not has_admin_card_access(current_user, 'admin_backup'):
        return jsonify({'success': False, 'error': translate('settings.admin.flash_unauthorized')}), 403
    upload_id = request.form.get('upload_id', '')
    chunk_file = request.files.get('chunk')
    if not chunk_file:
        return jsonify({'success': False, 'error': translate('settings.admin.backup.flash_no_file')}), 400
    try:
        chunk_index = int(request.form.get('chunk_index', -1))
        from app.utils.backup.import_jobs import save_upload_chunk
        res = save_upload_chunk(upload_id, chunk_index, chunk_file, scope='admin', user_id=current_user.id)
        return jsonify({'success': True, **res})
    except FileNotFoundError:
        return jsonify({'success': False, 'error': 'Upload session not found'}), 404
    except PermissionError:
        return jsonify({'success': False, 'error': translate('settings.admin.flash_unauthorized')}), 403
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        current_app.logger.error('Backup chunk upload failed: %s', exc)
        return jsonify({'success': False, 'error': str(exc)}), 500


@settings_bp.route('/admin/backup/import-upload/complete', methods=['POST'])
@login_required
def admin_backup_upload_complete():
    """Fügt Chunks zusammen und startet den Backup-Import im Hintergrund."""
    if not has_admin_card_access(current_user, 'admin_backup'):
        return jsonify({'success': False, 'error': translate('settings.admin.flash_unauthorized')}), 403
    data = request.get_json(silent=True) or {}
    upload_id = data.get('upload_id', '')
    import_categories = data.get('import_categories') or []
    if not import_categories:
        return jsonify({'success': False, 'error': translate('settings.admin.backup.flash_no_import_categories')}), 400
    reset_2fa = bool(data.get('reset_2fa', True))
    try:
        from app.utils.backup.import_jobs import complete_chunked_upload, start_backup_import_job
        assembled_path = complete_chunked_upload(upload_id, scope='admin', user_id=current_user.id)
        job_id = start_backup_import_job(
            current_app._get_current_object(),
            assembled_path,
            import_categories,
            current_user.id,
            reset_2fa=reset_2fa,
            scope='admin',
        )
        return jsonify({'success': True, 'job_id': job_id})
    except FileNotFoundError:
        return jsonify({'success': False, 'error': 'Upload session not found'}), 404
    except PermissionError:
        return jsonify({'success': False, 'error': translate('settings.admin.flash_unauthorized')}), 403
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        current_app.logger.error('Backup chunked upload complete failed: %s', exc)
        return jsonify({'success': False, 'error': str(exc)}), 500


@settings_bp.route('/admin/backup/import-status/<job_id>', methods=['GET'])
@login_required
def admin_backup_import_status(job_id):
    """Gibt den aktuellen Status eines laufenden Backup-Imports zurück."""
    if not has_admin_card_access(current_user, 'admin_backup'):
        return jsonify({'success': False, 'error': translate('settings.admin.flash_unauthorized')}), 403
    try:
        from app.utils.backup.import_jobs import get_backup_import_job
        job = get_backup_import_job(job_id, scope='admin', user_id=current_user.id)
    except ValueError:
        return jsonify({'success': False, 'error': 'Invalid job id'}), 400
    except PermissionError:
        return jsonify({'success': False, 'error': translate('settings.admin.flash_unauthorized')}), 403
    if not job:
        return jsonify({'success': False, 'error': 'Job not found'}), 404

    if request.args.get('flash') == '1' and job.get('status') == 'completed':
        imported = ', '.join(job.get('imported') or [])
        flash(translate('settings.admin.backup.flash_import_success', categories=imported), 'success')
    return jsonify({'success': True, **job})


@settings_bp.route('/admin/whitelist')
@login_required
def admin_whitelist():
    """Manage whitelist entries (admin only)."""
    if not has_admin_card_access(current_user, 'admin_whitelist'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    # Get all whitelist entries
    whitelist_entries = WhitelistEntry.query.order_by(WhitelistEntry.entry_type, WhitelistEntry.entry).all()
    
    return render_template('settings/admin_whitelist.html', whitelist_entries=whitelist_entries)


@settings_bp.route('/admin/whitelist/add', methods=['POST'])
@login_required
def add_whitelist_entry():
    """Add a new whitelist entry (admin only)."""
    if not has_admin_card_access(current_user, 'admin_whitelist'):
        return redirect(url_for('settings.index'))
    
    entry = request.form.get('entry', '').strip()
    entry_type = request.form.get('entry_type', '')
    description = request.form.get('description', '').strip()
    
    if not entry or entry_type not in ['email', 'domain']:
        flash(translate('settings.admin.whitelist.flash_invalid_entry'), 'danger')
        return redirect(url_for('settings.admin_whitelist'))
    
    # Validate entry format
    if entry_type == 'email':
        if '@' not in entry:
            flash(translate('settings.admin.whitelist.flash_invalid_email'), 'danger')
            return redirect(url_for('settings.admin_whitelist'))
    elif entry_type == 'domain':
        if not entry.startswith('@'):
            entry = '@' + entry
    
    # Add entry
    result = WhitelistEntry.add_entry(entry, entry_type, description, current_user.id)
    
    if result:
        flash(translate('settings.admin.whitelist.flash_entry_added', entry=entry), 'success')
    else:
        flash(translate('settings.admin.whitelist.flash_entry_add_error'), 'danger')
    
    return redirect(url_for('settings.admin_whitelist'))


@settings_bp.route('/admin/whitelist/<int:entry_id>/toggle', methods=['POST'])
@login_required
def toggle_whitelist_entry(entry_id):
    """Toggle whitelist entry active status (admin only)."""
    if not has_admin_card_access(current_user, 'admin_whitelist'):
        return redirect(url_for('settings.index'))
    
    result = WhitelistEntry.toggle_active(entry_id)
    
    if result:
        entry = WhitelistEntry.query.get(entry_id)
        status = translate('common.active') if entry.is_active else translate('common.inactive')
        flash(translate('settings.admin.whitelist.flash_entry_toggled', entry=entry.entry, status=status), 'success')
    else:
        flash(translate('settings.admin.whitelist.flash_entry_toggle_error'), 'danger')
    
    return redirect(url_for('settings.admin_whitelist'))


@settings_bp.route('/admin/whitelist/<int:entry_id>/delete', methods=['POST'])
@login_required
def delete_whitelist_entry(entry_id):
    """Delete a whitelist entry (admin only)."""
    if not has_admin_card_access(current_user, 'admin_whitelist'):
        return redirect(url_for('settings.index'))
    
    entry = WhitelistEntry.query.get(entry_id)
    if not entry:
        flash(translate('settings.admin.whitelist.flash_entry_not_found'), 'danger')
        return redirect(url_for('settings.admin_whitelist'))
    
    result = WhitelistEntry.remove_entry(entry_id)
    
    if result:
        flash(translate('settings.admin.whitelist.flash_entry_deleted', entry=entry.entry), 'success')
    else:
        flash(translate('settings.admin.whitelist.flash_entry_delete_error'), 'danger')
    
    return redirect(url_for('settings.admin_whitelist'))


@settings_bp.route('/admin/inventory-settings', methods=['GET', 'POST'])
@login_required
def admin_inventory_settings():
    """Lagerverwaltung-Einstellungen (admin only)."""
    if not has_admin_card_access(current_user, 'admin_inventory'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.inventory_features import (
        FEATURE_KEYS,
        is_inventory_accounting_enabled,
        is_inventory_borrow_enabled,
        is_inventory_dguv_enabled,
        is_inventory_owners_enabled,
        is_inventory_quick_scan_enabled,
        is_inventory_stocktake_enabled,
    )
    
    if request.method == 'POST':
        ownership_text = request.form.get('ownership_text', '').strip()
        label_header_text = request.form.get('label_header_text', '').strip()[:24]
        
        # Speichere Eigentumstext in SystemSettings
        ownership_setting = SystemSettings.query.filter_by(key='inventory_ownership_text').first()
        if ownership_setting:
            ownership_setting.value = ownership_text if ownership_text else 'Eigentum der Technik'
        else:
            ownership_setting = SystemSettings(
                key='inventory_ownership_text',
                value=ownership_text if ownership_text else 'Eigentum der Technik',
                description='Text der auf öffentlichen Produktseiten angezeigt wird'
            )
            db.session.add(ownership_setting)

        # Speichere kurzen Label-Kopftext in SystemSettings
        label_header_setting = SystemSettings.query.filter_by(key='inventory_label_header_text').first()
        if label_header_setting:
            label_header_setting.value = label_header_text
        else:
            db.session.add(SystemSettings(
                key='inventory_label_header_text',
                value=label_header_text,
                description='Kurzer Text mittig auf Kabel-Wicklungs-Etiketten'
            ))

        for key in FEATURE_KEYS:
            enabled = request.form.get(key) == 'on'
            _upsert_bool_setting(key, enabled)
        
        db.session.commit()
        return _settings_save_response(True, translate('settings.autosave.saved'), 'settings.admin_inventory_settings')
    
    # Lade aktuelle Einstellungen
    ownership_setting = SystemSettings.query.filter_by(key='inventory_ownership_text').first()
    ownership_text = ownership_setting.value if ownership_setting and ownership_setting.value else 'Eigentum der Technik'
    label_header_setting = SystemSettings.query.filter_by(key='inventory_label_header_text').first()
    label_header_text = (label_header_setting.value or '').strip() if label_header_setting else ''

    from app.utils.dguv_signing import certificate_status

    return render_template(
        'settings/admin_inventory_settings.html',
        ownership_text=ownership_text,
        label_header_text=label_header_text,
        inventory_borrow_enabled=is_inventory_borrow_enabled(),
        inventory_quick_scan_enabled=is_inventory_quick_scan_enabled(),
        inventory_dguv_enabled=is_inventory_dguv_enabled(),
        inventory_owners_enabled=is_inventory_owners_enabled(),
        inventory_accounting_enabled=is_inventory_accounting_enabled(),
        inventory_stocktake_enabled=is_inventory_stocktake_enabled(),
        dguv_cert_status=certificate_status(),
    )


@settings_bp.route('/admin/inventory-settings/dguv-cert', methods=['POST'])
@login_required
def admin_inventory_dguv_cert():
    """Generate organisational DGUV signing certificate (admin only)."""
    if not has_admin_card_access(current_user, 'admin_inventory'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.dguv_signing import generate_org_certificate

    action = (request.form.get('action') or 'generate').strip()
    if action != 'generate':
        flash(translate('settings.admin.inventory.dguv_cert_unknown_action'), 'warning')
        return redirect(url_for('settings.admin_inventory_settings'))

    try:
        cn = (request.form.get('cert_cn') or '').strip() or None
        # Empty CN → always use current portal_name
        status = generate_org_certificate(cn=cn)
        flash(
            translate(
                'settings.admin.inventory.dguv_cert_generated',
                cn=status.get('cn') or '',
                not_after=status.get('not_after') or '',
            ),
            'success',
        )
    except Exception as exc:
        current_app.logger.exception('DGUV cert generate failed: %s', exc)
        flash(translate('settings.admin.inventory.dguv_cert_error'), 'danger')

    return redirect(url_for('settings.admin_inventory_settings'))


@settings_bp.route('/admin/kanban-settings', methods=['GET', 'POST'])
@login_required
def admin_kanban_settings():
    """Legacy URL: Sichtbarkeit über Module, Import unter Board-Import."""
    if not has_admin_card_access(current_user, 'admin_modules'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    from app.utils.common import is_module_enabled
    if is_module_enabled('module_kanban'):
        return redirect(url_for('settings.kanban_import'))
    return redirect(url_for('settings.admin_modules'))


@settings_bp.route('/kanban-import')
@login_required
def kanban_import():
    """Legacy route: redirect to unified imports wizard."""
    return redirect(url_for('settings.imports', source='kanban'))


def _require_kanban_import_access():
    from app.utils.access_control import has_module_access
    from app.utils.common import is_module_enabled
    from app.utils.kanban_access import allowed_import_board_targets

    if not is_module_enabled('module_kanban') or not has_module_access(current_user, 'module_kanban'):
        return jsonify({'error': translate('settings.kanban_import.unavailable')}), 403
    if not allowed_import_board_targets(current_user):
        return jsonify({'error': translate('settings.kanban_import.no_targets')}), 403
    return None


@settings_bp.route('/kanban-import/trello/callback')
@login_required
def kanban_import_trello_callback():
    """Popup callback page that forwards Trello's #token=... fragment to opener."""
    return (
        '<!doctype html><html><head><meta charset="utf-8"><title>Trello</title></head><body>'
        '<script>'
        '(function(){'
        'var h=window.location.hash||"";'
        'var m=h.match(/token=([^&]+)/);'
        'var tok=m?decodeURIComponent(m[1]):"";'
        'if(window.opener&&tok){try{window.opener.postMessage({type:"prismateams_trello_token",token:tok},window.location.origin);}catch(e){}}'
        'window.close();'
        '})();'
        '</script></body></html>',
        200,
        {'Content-Type': 'text/html; charset=utf-8'},
    )


@settings_bp.route('/kanban-import/trello/connect', methods=['POST'])
@login_required
def kanban_import_trello_connect():
    err = _require_kanban_import_access()
    if err:
        return err
    from app.utils.trello_client import (
        TrelloApiError,
        save_trello_session_auth,
        validate_trello_credentials,
    )

    data = request.get_json(silent=True) or {}
    api_key = (data.get('api_key') or '').strip()
    token = (data.get('token') or '').strip()
    try:
        profile = validate_trello_credentials(api_key, token)
    except TrelloApiError as exc:
        status = 401 if exc.code == 'unauthorized' else 400
        return jsonify({'error': translate('settings.kanban_import.trello_auth_failed'), 'code': exc.code}), status
    save_trello_session_auth(api_key, token, profile)
    return jsonify({'success': True, 'profile': profile})


@settings_bp.route('/kanban-import/trello/disconnect', methods=['POST'])
@login_required
def kanban_import_trello_disconnect():
    err = _require_kanban_import_access()
    if err:
        return err
    from app.utils.trello_client import clear_trello_session_auth

    clear_trello_session_auth()
    return jsonify({'success': True})


@settings_bp.route('/kanban-import/trello/boards', methods=['GET'])
@login_required
def kanban_import_trello_boards():
    err = _require_kanban_import_access()
    if err:
        return err
    from app.utils.trello_client import (
        TrelloApiError,
        get_trello_session_auth,
        list_trello_boards,
    )

    auth = get_trello_session_auth()
    if not auth:
        return jsonify({'error': translate('settings.kanban_import.trello_not_connected'), 'code': 'not_connected'}), 401
    try:
        boards = list_trello_boards(auth[0], auth[1])
    except TrelloApiError as exc:
        status = 401 if exc.code == 'unauthorized' else 502
        return jsonify({'error': translate('settings.kanban_import.trello_fetch_failed'), 'code': exc.code}), status
    return jsonify({'success': True, 'boards': boards})


@settings_bp.route('/kanban-import/trello/import', methods=['POST'])
@login_required
def kanban_import_trello_import():
    err = _require_kanban_import_access()
    if err:
        return err
    from app.blueprints.kanban.helpers import _log_activity, _serialize_board
    from app.utils.kanban_access import KanbanImportPermissionError, VISIBILITY_PRIVATE
    from app.utils.kanban_import import KanbanImportError, import_trello_board_dict
    from app.utils.trello_client import (
        TrelloApiError,
        fetch_trello_board_json,
        get_trello_session_auth,
    )

    auth = get_trello_session_auth()
    if not auth:
        return jsonify({'error': translate('settings.kanban_import.trello_not_connected'), 'code': 'not_connected'}), 401

    data = request.get_json(silent=True) or {}
    board_ids = data.get('board_ids') or []
    if isinstance(board_ids, str):
        board_ids = [board_ids]
    board_ids = [str(bid).strip() for bid in board_ids if str(bid).strip()]
    if not board_ids:
        return jsonify({'error': translate('settings.kanban_import.trello_select_board'), 'code': 'no_boards'}), 400

    visibility = (data.get('visibility') or VISIBILITY_PRIVATE).strip().lower()
    raw_team_id = data.get('team_id')
    team_id = int(raw_team_id) if raw_team_id not in (None, '', 'null') else None

    imported_boards = []
    errors = []
    for bid in board_ids:
        try:
            board_json = fetch_trello_board_json(auth[0], auth[1], bid)
            board = import_trello_board_dict(
                board_json,
                user=current_user,
                visibility=visibility,
                team_id=team_id,
                trello_auth=auth,
            )
            _log_activity(board.id, 'board_imported', board.title, user_id=current_user.id)
            db.session.commit()
            imported_boards.append(_serialize_board(board))
        except KanbanImportPermissionError as exc:
            db.session.rollback()
            return jsonify({'error': translate('kanban.import.error_forbidden'), 'code': str(exc) or 'forbidden'}), 403
        except (TrelloApiError, KanbanImportError) as exc:
            db.session.rollback()
            errors.append({'file': bid, 'code': getattr(exc, 'code', None) or str(exc) or 'failed'})
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Direct Trello board import failed for %s', bid)
            errors.append({'file': bid, 'code': 'failed'})

    if not imported_boards and errors:
        return jsonify({'error': translate('settings.kanban_import.failed'), 'errors': errors}), 400

    return jsonify({
        'success': True,
        'boards': imported_boards,
        'board': imported_boards[0] if imported_boards else None,
        'errors': errors,
    }), 201


def _serialize_kanban_job(job) -> dict:
    """Serialize a KanbanImportJob for JSON responses and initial template hydration."""
    raw_boards = []
    if job.result_boards_json:
        try:
            parsed = json.loads(job.result_boards_json)
            if isinstance(parsed, list):
                raw_boards = parsed
        except (TypeError, ValueError):
            raw_boards = []

    boards = []
    for b in raw_boards:
        if not isinstance(b, dict) or not b.get('id'):
            continue
        boards.append({
            'id': b['id'],
            'public_id': b.get('public_id'),
            'title': b.get('title') or f"#{b['id']}",
            'url': url_for('kanban.board', board_id=b.get('public_id') or b['id']),
        })

    return {
        'id': job.id,
        'source': job.source,
        'display_name': job.display_name,
        'status': job.status,
        'visibility': job.visibility,
        'team_id': job.team_id,
        'target_label': job.target_label,
        'boards_total': job.boards_total or 1,
        'boards_done': job.boards_done or 0,
        'boards': boards,
        'error_message': job.error_message,
        'created_at': job.created_at.isoformat() + 'Z' if job.created_at else None,
        'started_at': job.started_at.isoformat() + 'Z' if job.started_at else None,
        'completed_at': job.completed_at.isoformat() + 'Z' if job.completed_at else None,
    }


@settings_bp.route('/kanban-import/trello/jobs', methods=['POST'])
@login_required
def kanban_import_trello_jobs():
    """Start an asynchronous Trello board import job persisted in the database."""
    err = _require_kanban_import_access()
    if err:
        return err

    from datetime import datetime
    from app.models.cloud_import import KanbanImportJob
    from app.utils.kanban_access import (
        KanbanImportPermissionError,
        VISIBILITY_PRIVATE,
        assert_can_import_board_visibility,
    )
    from app.utils.kanban_import_worker import start_trello_import_job
    from app.utils.trello_client import get_trello_session_auth

    auth = get_trello_session_auth()
    if not auth:
        return jsonify({'error': translate('settings.kanban_import.trello_not_connected'), 'code': 'not_connected'}), 401

    data = request.get_json(silent=True) or {}
    board_ids = data.get('board_ids') or []
    if isinstance(board_ids, str):
        board_ids = [board_ids]
    board_ids = [str(bid).strip() for bid in board_ids if str(bid).strip()]
    if not board_ids:
        return jsonify({'error': translate('settings.kanban_import.trello_select_board'), 'code': 'no_boards'}), 400

    visibility = (data.get('visibility') or VISIBILITY_PRIVATE).strip().lower()
    raw_team_id = data.get('team_id')
    try:
        team_id = int(raw_team_id) if raw_team_id not in (None, '', 'null') else None
    except (TypeError, ValueError):
        return jsonify({'error': translate('kanban.import.error_forbidden'), 'code': 'invalid_target'}), 400

    try:
        assert_can_import_board_visibility(current_user, visibility, team_id)
    except KanbanImportPermissionError as exc:
        return jsonify({'error': translate('kanban.import.error_forbidden'), 'code': str(exc) or 'forbidden'}), 403

    board_names = data.get('board_names') or []
    if isinstance(board_names, list):
        clean_names = [str(n).strip() for n in board_names if str(n).strip()]
    else:
        clean_names = []

    if len(board_ids) == 1 and clean_names:
        display_name = clean_names[0][:255]
    else:
        display_name = (str(data.get('display_name') or '').strip() or translate('settings.imports.source.kanban.mode_trello'))[:255]

    target_label = (str(data.get('target_label') or '').strip() or visibility)[:255]

    now = datetime.utcnow()
    job = KanbanImportJob(
        user_id=current_user.id,
        source='trello',
        display_name=display_name,
        status='pending',
        visibility=visibility,
        team_id=team_id if visibility == 'team' else None,
        target_label=target_label,
        boards_total=len(board_ids),
        boards_done=0,
        created_at=now,
        started_at=now,
    )
    db.session.add(job)
    db.session.commit()

    start_trello_import_job(
        current_app._get_current_object(),
        job.id,
        board_ids,
        auth[0],
        auth[1],
    )
    return jsonify({'ok': True, 'job': _serialize_kanban_job(job)}), 202


@settings_bp.route('/kanban-import/jobs/<int:job_id>', methods=['GET'])
@login_required
def kanban_import_job_status(job_id):
    """Return current status and imported boards for a persisted KanbanImportJob."""
    err = _require_kanban_import_access()
    if err:
        return err

    from app.models.cloud_import import KanbanImportJob

    job = KanbanImportJob.query.filter_by(id=job_id, user_id=current_user.id).first()
    if not job:
        return jsonify({'ok': False, 'error': 'not_found'}), 404
    return jsonify({'ok': True, 'job': _serialize_kanban_job(job)})


VISIBILITY_SETTINGS_MODULES = {
    'credentials': {
        'module_key': 'module_credentials',
        'label_key': 'layout.nav.credentials',
        'icon': 'bi-key',
    },
    'manuals': {
        'module_key': 'module_manuals',
        'label_key': 'layout.nav.manuals',
        'icon': 'bi-book',
    },
    'contacts': {
        'module_key': 'module_contacts',
        'label_key': 'layout.nav.contacts',
        'icon': 'bi-people',
    },
    'wiki': {
        'module_key': 'module_wiki',
        'label_key': 'layout.nav.wiki',
        'icon': 'bi-journal-text',
    },
    'shortlinks': {
        'module_key': 'module_shortlinks',
        'label_key': 'layout.nav.shortlinks',
        'icon': 'bi-link-45deg',
    },
    'excalidraw': {
        'module_key': 'module_excalidraw',
        'label_key': 'layout.nav.excalidraw',
        'icon': 'bi-pencil-square',
    },
    'canvas': {
        'module_key': 'module_canvas',
        'label_key': 'layout.nav.canvas',
        'icon': 'bi-easel2',
    },
    'surveys': {
        'module_key': 'module_surveys',
        'label_key': 'layout.nav.surveys',
        'icon': 'bi-ui-checks-grid',
    },
    'protocols': {
        'module_key': 'module_protocols',
        'label_key': 'layout.nav.protocols',
        'icon': 'bi-journal-richtext',
    },
}
