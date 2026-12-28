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

@settings_bp.route('/admin/visibility/<module>', methods=['GET', 'POST'])
@login_required
def admin_module_visibility(module):
    """Legacy route — visibility moved to module settings."""
    return redirect(url_for('settings.admin_modules'))


@settings_bp.route('/admin/email-module')
@login_required
def admin_email_module():
    """E-Mail-Moduleinstellungen Übersicht mit Tabs (admin only)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    # Lade Footer-Template
    footer_template = SystemSettings.query.filter_by(key='email_footer_template').first()
    current_footer = footer_template.value if footer_template else ''
    if not current_footer:
        current_footer = """Mit freundlichen Grüßen
Ihr Team

---
Gesendet von <user> (<email>)
<app_name> - <date> um <time>"""
    
    # Lade E-Mail-System-Einstellungen
    storage_setting = SystemSettings.query.filter_by(key='email_storage_days').first()
    storage_days = int(storage_setting.value) if storage_setting and storage_setting.value else 0
    
    sync_setting = SystemSettings.query.filter_by(key='email_sync_interval_minutes').first()
    sync_interval = int(sync_setting.value) if sync_setting and sync_setting.value else 30

    from app.utils.multi_mailboxes import (
        is_email_multi_enabled,
        get_max_private_mailboxes,
        is_email_html_design_default,
    )
    from app.services.company_mail_auth import (
        is_company_email_auth_enabled,
        is_company_email_register_only,
        is_user_offline_login_allowed,
        get_company_mail_server_config,
        _setting_str,
        _setting_bool,
    )
    ar_vars = _auto_reply_template_vars(None)
    company_server_cfg = get_company_mail_server_config()
    from app.utils.main_mail_config import get_main_mail_config, is_main_mail_configured
    from app.utils.rspamd import get_rspamd_config

    now = now_in_portal_timezone()
    return render_template(
        'settings/admin_email_module.html',
        main_mail_cfg=get_main_mail_config(),
        main_mail_configured=is_main_mail_configured(),
        rspamd_cfg=get_rspamd_config(include_secrets=False),
        footer_template=current_footer,
        storage_days=storage_days,
        sync_interval=sync_interval,
        footer_preview_date=now.strftime('%d.%m.%Y'),
        footer_preview_time=now.strftime('%H:%M'),
        email_multi_enabled=is_email_multi_enabled(),
        email_max_private_mailboxes=get_max_private_mailboxes(),
        email_compose_html_design_default=is_email_html_design_default(),
        main_auto_reply=ar_vars['auto_reply'],
        main_auto_reply_start_at=ar_vars['auto_reply_start_at'],
        main_auto_reply_end_at=ar_vars['auto_reply_end_at'],
        company_email_auth_enabled=is_company_email_auth_enabled(),
        company_email_register_only=is_company_email_register_only(),
        company_email_domains=_setting_str('company_email_domains', ''),
        company_email_allow_user_offline_login=is_user_offline_login_allowed(),
        company_mail_imap_server=_setting_str('company_mail_imap_server', ''),
        company_mail_imap_port=_setting_str('company_mail_imap_port', ''),
        company_mail_imap_ssl=_setting_bool('company_mail_imap_ssl', True),
        company_mail_smtp_server=_setting_str('company_mail_smtp_server', ''),
        company_mail_smtp_port=_setting_str('company_mail_smtp_port', ''),
        company_mail_smtp_tls=_setting_bool('company_mail_smtp_tls', True),
        company_mail_resolved_cfg=company_server_cfg,
    )


def _main_mail_wizard_mailbox(cfg: dict):
    """Erstellt ein leichtgewichtiges Mailbox-Objekt für mailbox_wizard.html aus main_mail_config."""
    if not cfg or cfg.get('source') == 'none':
        return None
    from types import SimpleNamespace

    has_pw = bool(cfg.get('has_imap_password') or cfg.get('has_smtp_password'))
    return SimpleNamespace(
        provider=cfg.get('provider') or 'custom',
        auth_type='password',
        display_name=cfg.get('sender_name') or '',
        default_sender=cfg.get('default_sender') or '',
        imap_username=cfg.get('imap_username') or cfg.get('smtp_username') or '',
        smtp_username=cfg.get('smtp_username') or '',
        imap_password_enc=has_pw,
        smtp_server=cfg.get('smtp_server') or '',
        smtp_port=cfg.get('smtp_port') or 587,
        smtp_use_tls=bool(cfg.get('smtp_use_tls', True)),
        smtp_use_ssl=bool(cfg.get('smtp_use_ssl', False)),
        imap_server=cfg.get('imap_server') or '',
        imap_port=cfg.get('imap_port') or 993,
        imap_use_ssl=bool(cfg.get('imap_use_ssl', True)),
        color=None,
        oauth_email='',
        footer_html='',
        logo_filename=None,
        is_active=True,
    )


@settings_bp.route('/admin/main-mailbox', methods=['GET', 'POST'])
@login_required
def admin_main_mailbox():
    """Hauptpostfach (System-E-Mail) im Browser einrichten und bearbeiten (admin only)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    from app.utils.main_mail_config import (
        get_main_mail_config,
        parse_main_mail_form,
        save_main_mail_config,
    )

    def _render_main_wizard(cfg: dict):
        return render_template(
            'settings/mailbox_wizard.html',
            **_mailbox_wizard_context(
                mailbox=_main_mail_wizard_mailbox(cfg),
                mailbox_type='main',
                cancel_url=url_for('settings.admin_system'),
                is_main_mailbox=True,
                google_oauth_ready=False,
                microsoft_oauth_ready=False,
                oauth_result=None,
                autodiscover_url=url_for('settings.admin_main_mailbox_autodiscover'),
                test_smtp_url=url_for('settings.admin_main_mailbox_test_smtp'),
                test_imap_url=url_for('settings.admin_main_mailbox_test_imap'),
            ),
        )

    if request.method == 'POST':
        parsed = parse_main_mail_form(request.form)
        existing = get_main_mail_config()
        has_pw = bool(parsed['smtp_password'] or existing.get('has_smtp_password'))
        if not parsed['smtp_server'] or not parsed['smtp_username'] or not has_pw:
            flash(translate('setup.email.flash_incomplete'), 'danger')
            return _render_main_wizard({**existing, **parsed, 'source': 'db'})

        save_main_mail_config(parsed, commit=True)
        flash(translate('settings.admin.main_mailbox.flash_saved'), 'success')
        return redirect(url_for('settings.admin_system'))

    return _render_main_wizard(get_main_mail_config())


@settings_bp.route('/admin/main-mailbox/autodiscover', methods=['POST'])
@login_required
def admin_main_mailbox_autodiscover():
    """Autodiscover für das Hauptpostfach (admin only, JSON)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403
    from app.utils.main_mail_config import main_mail_autodiscover_response

    data = request.get_json(silent=True) or {}
    return jsonify(main_mail_autodiscover_response(data))


@settings_bp.route('/admin/main-mailbox/test-smtp', methods=['POST'])
@login_required
def admin_main_mailbox_test_smtp():
    """SMTP-Live-Test für das Hauptpostfach-Formular (admin only, JSON)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403
    from app.utils.main_mail_config import main_mail_test_smtp_response

    data = request.get_json(silent=True) or {}
    return jsonify(main_mail_test_smtp_response(data))


@settings_bp.route('/admin/main-mailbox/test-imap', methods=['POST'])
@login_required
def admin_main_mailbox_test_imap():
    """IMAP-Live-Test für das Hauptpostfach-Formular (admin only, JSON)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403
    from app.utils.main_mail_config import main_mail_test_imap_response

    data = request.get_json(silent=True) or {}
    return jsonify(main_mail_test_imap_response(data))


@settings_bp.route('/admin/email-auto-reply', methods=['POST'])
@login_required
def admin_email_auto_reply():
    """Auto-Antwort für das Hauptpostfach (admin only)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))

    _maybe_save_auto_reply(current_user, None, request.form)
    db.session.commit()
    redirect_ep = 'settings.admin_email_module' if request.form.get('return_to') == 'module' else 'settings.admin_email_module'
    return _settings_save_response(
        True,
        translate('settings.mailboxes.auto_reply.flash_saved'),
        redirect_ep,
    )


@settings_bp.route('/admin/email-settings', methods=['GET', 'POST'])
@login_required
def admin_email_settings():
    """E-Mail-System-Einstellungen (admin only)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    
    if request.method == 'POST':
        # Speicherdauer in Tagen (0 = unbegrenzt)
        storage_days = request.form.get('storage_days', '').strip()
        try:
            storage_days = int(storage_days) if storage_days else 0
            if storage_days < 0:
                storage_days = 0
        except ValueError:
            storage_days = 0
        
        # Synchronisationsintervall in Minuten (Default 30; Admin kann 15–60 wählen)
        sync_interval = request.form.get('sync_interval', '').strip()
        try:
            sync_interval = int(sync_interval) if sync_interval else 30
            if sync_interval < 15:
                sync_interval = 15
            elif sync_interval > 60:
                sync_interval = 60
        except ValueError:
            sync_interval = 30
        
        # Speichere Einstellungen in SystemSettings
        storage_setting = SystemSettings.query.filter_by(key='email_storage_days').first()
        if storage_setting:
            storage_setting.value = str(storage_days)
        else:
            storage_setting = SystemSettings(
                key='email_storage_days',
                value=str(storage_days),
                description='Speicherdauer für E-Mails in Tagen (0 = unbegrenzt)'
            )
            db.session.add(storage_setting)
        
        sync_setting = SystemSettings.query.filter_by(key='email_sync_interval_minutes').first()
        if sync_setting:
            sync_setting.value = str(sync_interval)
        else:
            sync_setting = SystemSettings(
                key='email_sync_interval_minutes',
                value=str(sync_interval),
                description='Automatisches Synchronisationsintervall in Minuten'
            )
            db.session.add(sync_setting)

        # Postfach-Optionen (optional im gleichen Formular)
        if 'email_max_private_mailboxes' in request.form or request.form.get('save_multi') == '1':
            max_private_raw = request.form.get('email_max_private_mailboxes', '3').strip()
            try:
                max_private = max(0, int(max_private_raw))
            except ValueError:
                max_private = 3
            html_design_default = request.form.get('email_compose_html_design_default') == 'on'

            def _upsert_setting(key, value, description):
                row = SystemSettings.query.filter_by(key=key).first()
                if row:
                    row.value = str(value)
                else:
                    db.session.add(SystemSettings(key=key, value=str(value), description=description))

            _upsert_setting('email_max_private_mailboxes', str(max_private), 'Max. private Postfächer pro Nutzer')
            _upsert_setting(
                'email_compose_html_design_default',
                'True' if html_design_default else 'False',
                'Standard: HTML-Design beim Verfassen',
            )

        # Unternehmens-E-Mail & Postfach-Kopplung
        if 'company_email_settings' in request.form or request.form.get('save_company_auth') == '1' or request.form.get('save_multi') == '1':
            def _upsert_comp_setting(key, value, description):
                row = SystemSettings.query.filter_by(key=key).first()
                if row:
                    row.value = str(value)
                else:
                    db.session.add(SystemSettings(key=key, value=str(value), description=description))

            _upsert_comp_setting('company_email_auth_enabled', 'True' if request.form.get('company_email_auth_enabled') == 'on' else 'False', 'Live-Login-Prüfung gegen Firmen-Mailserver')
            _upsert_comp_setting('company_email_register_only', 'True' if request.form.get('company_email_register_only') == 'on' else 'False', 'Registrierung nur mit Firmen-E-Mails')
            _upsert_comp_setting('company_email_domains', request.form.get('company_email_domains', '').strip(), 'Erlaubte Unternehmens-Domains für Registrierung')
            _upsert_comp_setting('company_email_allow_user_offline_login', 'True' if request.form.get('company_email_allow_user_offline_login') == 'on' else 'False', 'Offline-Login regulärer Benutzer bei Serverausfall gestatten')
            _upsert_comp_setting('company_mail_imap_server', request.form.get('company_mail_imap_server', '').strip(), 'IMAP-Server für Mitarbeiterpostfächer')
            _upsert_comp_setting('company_mail_imap_port', request.form.get('company_mail_imap_port', '').strip(), 'IMAP-Port für Mitarbeiterpostfächer')
            _upsert_comp_setting('company_mail_imap_ssl', 'True' if request.form.get('company_mail_imap_ssl') == 'on' else 'False', 'IMAP SSL für Mitarbeiterpostfächer')
            _upsert_comp_setting('company_mail_smtp_server', request.form.get('company_mail_smtp_server', '').strip(), 'SMTP-Server für Mitarbeiterpostfächer')
            _upsert_comp_setting('company_mail_smtp_port', request.form.get('company_mail_smtp_port', '').strip(), 'SMTP-Port für Mitarbeiterpostfächer')
            _upsert_comp_setting('company_mail_smtp_tls', 'True' if request.form.get('company_mail_smtp_tls') == 'on' else 'False', 'SMTP TLS für Mitarbeiterpostfächer')

        # Rspamd Spamfilter-Einstellungen
        if 'rspamd_url' in request.form or 'rspamd_enabled' in request.form or request.form.get('save_rspamd') == '1' or request.form.get('save_multi') == '1':
            from app.utils.rspamd import save_rspamd_config_from_form
            save_rspamd_config_from_form(request.form)

        db.session.commit()
        from app.utils.system_settings_cache import invalidate_system_settings_cache
        invalidate_system_settings_cache()
        try:
            from app.blueprints.email.scheduler import start_email_sync, wake_email_sync_scheduler
            start_email_sync(current_app._get_current_object())
            wake_email_sync_scheduler(current_app._get_current_object())
        except Exception:
            pass
        redirect_ep = 'settings.admin_email_module' if request.form.get('return_to') == 'module' else 'settings.admin_email_settings'
        return _settings_save_response(True, translate('settings.admin.email_settings.flash_saved'), redirect_ep)
    
    # Lade aktuelle Einstellungen
    storage_setting = SystemSettings.query.filter_by(key='email_storage_days').first()
    storage_days = int(storage_setting.value) if storage_setting and storage_setting.value else 0
    
    sync_setting = SystemSettings.query.filter_by(key='email_sync_interval_minutes').first()
    sync_interval = int(sync_setting.value) if sync_setting and sync_setting.value else 30
    from app.utils.rspamd import get_rspamd_config

    return render_template('settings/admin_email_settings.html', 
                         storage_days=storage_days, 
                         sync_interval=sync_interval,
                         rspamd_cfg=get_rspamd_config(include_secrets=False))


@settings_bp.route('/admin/email-module/test-rspamd', methods=['POST'])
@login_required
def admin_email_test_rspamd():
    """Rspamd-Verbindungstest (JSON)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403
    from app.utils.rspamd import probe_rspamd_connection
    payload = request.get_json(silent=True) or {}
    url = (payload.get('url') or '').strip() or None
    pw = payload.get('password')
    ok, msg = probe_rspamd_connection(url=url, password=pw if pw else None)
    return jsonify({'success': ok, 'message': msg}), (200 if ok else 400)


@settings_bp.route('/admin/email-module/autodiscover-rspamd', methods=['POST'])
@login_required
def admin_email_autodiscover_rspamd():
    """Rspamd-Endpunkt automatisch erkennen (Docker/Localhost/Env)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403
    from app.utils.rspamd import autodiscover_rspamd
    payload = request.get_json(silent=True) or {}
    pw = payload.get('password')
    res = autodiscover_rspamd(password=pw if pw else None)
    return jsonify(res), (200 if res.get('success') else 404)


rspamd_proxy_bp = Blueprint('rspamd_proxy', __name__)


@rspamd_proxy_bp.route('/rspamd', defaults={'subpath': ''}, methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'])
@rspamd_proxy_bp.route('/rspamd/', defaults={'subpath': ''}, methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'])
@rspamd_proxy_bp.route('/rspamd/<path:subpath>', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'])
@login_required
def proxy_rspamd_ui(subpath: str):
    """Fallback-Reverse-Proxy für das Rspamd Web-Portal, falls Host-Nginx /rspamd/ nicht abfängt."""
    if not has_admin_card_access(current_user, 'admin_email'):
        abort(403)
    if request.path == '/rspamd':
        return redirect('/rspamd/', code=302)

    from flask import Response
    import requests as http_requests
    from app.utils.rspamd import get_rspamd_config

    cfg = get_rspamd_config(include_secrets=True)
    base_url = (cfg.get('url') or '').strip().rstrip('/')
    if not base_url:
        abort(503)

    target_url = f'{base_url}/{subpath}' if subpath else f'{base_url}/'
    if request.query_string:
        target_url = f"{target_url}?{request.query_string.decode('utf-8', errors='replace')}"

    fwd_headers = {}
    for key, val in request.headers.items():
        if key.lower() in ('host', 'cookie', 'content-length', 'connection', 'accept-encoding'):
            continue
        fwd_headers[key] = val
    if cfg.get('password') and 'password' not in {k.lower() for k in fwd_headers}:
        fwd_headers['Password'] = cfg['password']

    try:
        upstream = http_requests.request(
            method=request.method,
            url=target_url,
            headers=fwd_headers,
            data=request.get_data(),
            timeout=15,
            allow_redirects=False,
        )
    except Exception:
        abort(502)

    excluded = {'content-encoding', 'content-length', 'transfer-encoding', 'connection', 'x-frame-options'}
    resp_headers = [(k, v) for k, v in upstream.headers.items() if k.lower() not in excluded]
    return Response(upstream.content, status=upstream.status_code, headers=resp_headers)


@settings_bp.route('/admin/email-module/test-smtp', methods=['POST'])
@login_required
def admin_email_test_smtp():
    """SMTP-Test: sendet eine Test-E-Mail an den Admin (JSON)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403

    from app.utils.email_sender import send_smtp_test_email
    from app.utils.main_mail_config import get_main_mail_config
    import smtplib

    cfg = get_main_mail_config()
    mail_server = cfg.get('smtp_server')
    mail_username = cfg.get('smtp_username')
    mail_password = cfg.get('smtp_password')

    if not mail_server or not mail_username or not mail_password:
        return jsonify({
            'success': False,
            'message': translate('settings.admin.email_module.test.smtp_incomplete'),
        })

    try:
        send_smtp_test_email(current_user.email)
        return jsonify({
            'success': True,
            'message': translate('settings.admin.email_module.test.smtp_ok', email=current_user.email),
        })
    except smtplib.SMTPAuthenticationError as e:
        return jsonify({
            'success': False,
            'message': translate('settings.admin.email_module.test.smtp_fail', error=f'Auth: {e}'),
        })
    except (smtplib.SMTPConnectError, TimeoutError, OSError) as e:
        return jsonify({
            'success': False,
            'message': translate(
                'settings.admin.email_module.test.smtp_fail',
                error=f'Verbindung zu {mail_server}: {e}',
            ),
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': translate('settings.admin.email_module.test.smtp_fail', error=str(e)),
        })


@settings_bp.route('/admin/email-module/test-imap', methods=['POST'])
@login_required
def admin_email_test_imap():
    """IMAP-Test: prüft eingehende Verbindung (JSON)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403

    from flask import current_app
    from app.blueprints.email import (
        _is_placeholder_imap_config,
        probe_imap_connection,
    )
    from app.utils.main_mail_config import get_main_mail_config

    cfg = get_main_mail_config()
    imap_server = cfg.get('imap_server')
    imap_port = int(cfg.get('imap_port') or 993)
    username = cfg.get('imap_username') or cfg.get('smtp_username')
    password = cfg.get('imap_password') or cfg.get('smtp_password')
    imap_timeout = int(current_app.config.get('MAIL_TIMEOUT', 20) or 20)

    if not all([imap_server, username, password]):
        return jsonify({
            'success': False,
            'message': translate('settings.admin.email_module.test.imap_incomplete'),
        })

    if _is_placeholder_imap_config(imap_server, username, password):
        return jsonify({
            'success': False,
            'message': translate('settings.admin.email_module.test.imap_placeholder'),
        })

    try:
        ok, detail, meta = probe_imap_connection(
            timeout=imap_timeout,
            retries=3,
            wait_for_sync_seconds=10,
        )
        if ok:
            server = (meta or {}).get('server', imap_server)
            port = (meta or {}).get('port', imap_port)
            msg = translate(
                'settings.admin.email_module.test.imap_ok',
                server=server,
                port=port,
            )
            if (meta or {}).get('sync_was_busy'):
                msg = f"{msg} (Hinweis: Sync war parallel aktiv)"
            return jsonify({'success': True, 'message': msg})

        return jsonify({
            'success': False,
            'message': translate('settings.admin.email_module.test.imap_fail', error=detail),
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': translate('settings.admin.email_module.test.imap_fail', error=str(e)),
        })


@settings_bp.route('/admin/email-module/test-company-mail', methods=['POST'])
@login_required
def admin_email_test_company_mail():
    """Prüft die IMAP-Verbindung zum Unternehmens-Mailserver."""
    if not has_admin_card_access(current_user, 'admin_email'):
        return jsonify({'success': False, 'message': translate('settings.admin.flash_unauthorized')}), 403

    from app.services.company_mail_auth import get_company_mail_server_config
    import ssl
    import imaplib

    cfg = get_company_mail_server_config()
    server = cfg.get('imap_server')
    port = cfg.get('imap_port', 993)
    use_ssl = cfg.get('imap_use_ssl', True)

    if not server:
        return jsonify({'success': False, 'message': 'Kein Unternehmens-IMAP-Server konfiguriert.'}), 400

    conn = None
    try:
        if use_ssl:
            ctx = ssl.create_default_context()
            conn = imaplib.IMAP4_SSL(server, port, ssl_context=ctx, timeout=10)
        else:
            conn = imaplib.IMAP4(server, port, timeout=10)
        welcome_banner = getattr(conn, 'welcome', b'').decode('latin1', 'ignore').strip()
        return jsonify({
            'success': True,
            'message': f"Erfolgreich mit Unternehmens-Mailserver {server}:{port} verbunden ({welcome_banner or 'Bereit'}).",
        })
    except Exception as e:
        return jsonify({'success': False, 'message': f"Verbindungsfehler zu {server}:{port}: {e}"}), 500
    finally:
        if conn:
            try:
                conn.logout()
            except Exception:
                pass


def _require_email_multi_or_redirect():
    from app.utils.multi_mailboxes import is_email_multi_enabled
    if not is_email_multi_enabled():
        flash(translate('settings.mailboxes.flash_multi_disabled'), 'warning')
        return False
    return True


def _save_mailbox_logo(file_storage, mailbox_id):
    """Validate and save mailbox logo. Returns (filename, error_key_or_None)."""
    from app.utils.multi_mailboxes import mailbox_upload_dir
    if not file_storage or not getattr(file_storage, 'filename', None):
        return None, None
    filename = file_storage.filename
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ('.png', '.jpg', '.jpeg', '.gif', '.webp'):
        return None, 'settings.mailboxes.flash_logo_invalid'
    file_storage.seek(0, os.SEEK_END)
    size = file_storage.tell()
    file_storage.seek(0)
    if size > 2 * 1024 * 1024:
        return None, 'settings.mailboxes.flash_logo_too_large'
    safe_name = f"{mailbox_id}_{secrets.token_hex(6)}{ext}"
    file_storage.save(os.path.join(mailbox_upload_dir(), safe_name))
    return safe_name, None


def _replace_mailbox_logo(mb, file_storage):
    """Save new logo for team mailbox only. Returns error translation key or None."""
    if mb.mailbox_type != 'team':
        return None
    filename, err = _save_mailbox_logo(file_storage, mb.id)
    if err:
        return err
    if not filename:
        return None
    if mb.logo_filename:
        try:
            from app.utils.multi_mailboxes import mailbox_upload_dir
            old = os.path.join(mailbox_upload_dir(), mb.logo_filename)
            if os.path.exists(old):
                os.remove(old)
        except Exception:
            pass
    mb.logo_filename = filename
    return None


def _mailbox_test_payload():
    """Credentials from JSON body or form for connection tests."""
    data = request.get_json(silent=True, force=True)
    if isinstance(data, dict) and data:
        src = data
    else:
        src = request.form

    def _s(key):
        return str(src.get(key) or '').strip()

    def _on(key, default=False):
        raw = src.get(key)
        if raw is None and default:
            return True
        return raw in ('on', 'true', True, '1', 1)

    try:
        smtp_port = int(src.get('smtp_port') or 587)
    except (TypeError, ValueError):
        smtp_port = 587
    try:
        imap_port = int(src.get('imap_port') or 993)
    except (TypeError, ValueError):
        imap_port = 993

    return {
        'smtp_server': _s('smtp_server'),
        'smtp_port': smtp_port,
        'smtp_use_tls': _on('smtp_use_tls'),
        'smtp_use_ssl': _on('smtp_use_ssl'),
        'smtp_username': _s('smtp_username'),
        'smtp_password': _s('smtp_password'),
        'imap_server': _s('imap_server'),
        'imap_port': imap_port,
        'imap_use_ssl': _on('imap_use_ssl', default=True),
        'imap_username': _s('imap_username'),
        'imap_password': _s('imap_password'),
    }


@settings_bp.route('/mailboxes/test-smtp', methods=['POST'])
@login_required
def mailbox_test_smtp():
    """SMTP-Verbindungstest mit Formular-Credentials (JSON)."""
    import smtplib
    import ssl as ssl_mod

    from app.utils.multi_mailboxes import is_email_multi_enabled
    if not is_email_multi_enabled():
        return jsonify({'success': False, 'message': translate('settings.mailboxes.flash_multi_disabled')}), 403

    p = _mailbox_test_payload()
    server = p['smtp_server']
    user = p['smtp_username']
    password = p['smtp_password']
    if not server or not user or not password or password == '••••••••':
        return jsonify({
            'success': False,
            'message': translate('settings.mailboxes.test_smtp_incomplete'),
        })
    from app.utils.mailbox_autodiscover import is_safe_public_mail_host
    if not is_safe_public_mail_host(server):
        return jsonify({
            'success': False,
            'message': translate('settings.mailboxes.test_fail', error='Ungültiger oder interner Host'),
        }), 400

    use_ssl = p['smtp_use_ssl']
    use_tls = p['smtp_use_tls'] and not use_ssl
    port = p['smtp_port'] or (465 if use_ssl else 587)
    try:
        if use_ssl:
            context = ssl_mod.create_default_context()
            with smtplib.SMTP_SSL(server, port, timeout=20, context=context) as smtp:
                smtp.login(user, password)
        else:
            with smtplib.SMTP(server, port, timeout=20) as smtp:
                smtp.ehlo()
                if use_tls:
                    context = ssl_mod.create_default_context()
                    smtp.starttls(context=context)
                    smtp.ehlo()
                smtp.login(user, password)
        return jsonify({
            'success': True,
            'message': translate('settings.mailboxes.test_smtp_ok', server=server, port=port),
        })
    except smtplib.SMTPAuthenticationError as e:
        return jsonify({
            'success': False,
            'message': translate('settings.mailboxes.test_fail', error=f'Auth: {e}'),
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': translate('settings.mailboxes.test_fail', error=str(e)),
        })


@settings_bp.route('/mailboxes/test-imap', methods=['POST'])
@login_required
def mailbox_test_imap():
    """IMAP-Verbindungstest mit Formular-Credentials (JSON)."""
    import imaplib
    import ssl as ssl_mod

    from app.utils.multi_mailboxes import is_email_multi_enabled
    if not is_email_multi_enabled():
        return jsonify({'success': False, 'message': translate('settings.mailboxes.flash_multi_disabled')}), 403

    p = _mailbox_test_payload()
    server = p['imap_server']
    user = p['imap_username'] or p['smtp_username']
    password = p['imap_password'] or p['smtp_password']
    placeholder_pw = password in ('••••••••', '********', '••••••••••••')
    if not server or not user or not password or placeholder_pw:
        missing = []
        if not server:
            missing.append('Server')
        if not user:
            missing.append('Benutzer')
        if not password or placeholder_pw:
            missing.append('Passwort')
        return jsonify({
            'success': False,
            'message': translate(
                'settings.mailboxes.test_imap_incomplete_fields',
                fields=', '.join(missing),
            ) if missing else translate('settings.mailboxes.test_imap_incomplete'),
        })
    from app.utils.mailbox_autodiscover import is_safe_public_mail_host
    if not is_safe_public_mail_host(server):
        return jsonify({
            'success': False,
            'message': translate('settings.mailboxes.test_fail', error='Ungültiger oder interner Host'),
        }), 400

    port = p['imap_port'] or 993
    use_ssl = p['imap_use_ssl']
    try:
        if use_ssl:
            context = ssl_mod.create_default_context()
            try:
                imap = imaplib.IMAP4_SSL(server, port, ssl_context=context, timeout=20)
            except TypeError:
                imap = imaplib.IMAP4_SSL(server, port, ssl_context=context)
                imap.sock.settimeout(20)
        else:
            try:
                imap = imaplib.IMAP4(server, port, timeout=20)
            except TypeError:
                imap = imaplib.IMAP4(server, port)
                imap.sock.settimeout(20)
        try:
            typ, _ = imap.login(user, password)
            if typ != 'OK':
                raise RuntimeError(f'Login fehlgeschlagen: {typ}')
            imap.select('INBOX', readonly=True)
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        return jsonify({
            'success': True,
            'message': translate('settings.mailboxes.test_imap_ok', server=server, port=port),
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': translate('settings.mailboxes.test_fail', error=str(e)),
        })


@settings_bp.route('/mailboxes/autodiscover', methods=['POST'])
@login_required
def mailbox_autodiscover():
    """Automatische Erkennung & Prüfung der IMAP/SMTP-Servereinstellungen (JSON)."""
    from app.utils.multi_mailboxes import is_email_multi_enabled
    from app.utils.mailbox_autodiscover import autodiscover_and_verify

    if not is_email_multi_enabled():
        return jsonify({'success': False, 'message': translate('settings.mailboxes.flash_multi_disabled')}), 403

    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip()
    password = (data.get('password') or '').strip()
    if not email or '@' not in email or not password or password in ('••••••••', '********', '••••••••••••'):
        return jsonify({
            'success': False,
            'message': translate('settings.mailboxes.autodiscover_incomplete'),
        })

    result = autodiscover_and_verify(email, password)
    if result['success']:
        imap_host = (result.get('imap') or {}).get('server', '')
        smtp_host = (result.get('smtp') or {}).get('server', '')
        result['message'] = translate('settings.mailboxes.autodiscover_ok', imap=imap_host, smtp=smtp_host)
    elif result.get('auth_error'):
        result['message'] = translate('settings.mailboxes.autodiscover_auth_failed')
    else:
        result['message'] = translate('settings.mailboxes.autodiscover_failed')
    return jsonify(result)


def _mailbox_wizard_context(**extra):
    from app.utils.mailbox_oauth import (
        peek_oauth_result,
        provider_oauth_ready,
    )
    ctx = {
        'google_oauth_ready': provider_oauth_ready('google'),
        'microsoft_oauth_ready': provider_oauth_ready('microsoft'),
        'oauth_result': peek_oauth_result(),
        'show_logo': False,
        'show_owner': False,
        'show_auto_reply': False,
        'auto_reply': None,
        'auto_reply_start_at': '',
        'auto_reply_end_at': '',
        'team_id': None,
        'users': None,
    }
    ctx.update(extra)
    return ctx


def _auto_reply_template_vars(mailbox=None):
    """Template-Variablen für Auto-Reply-Felder (ohne Rechteprüfung)."""
    from app.blueprints.email.auto_reply import (
        datetime_for_input,
        get_auto_reply_config,
        DEFAULT_SUBJECT,
    )
    cfg = get_auto_reply_config(mailbox)
    return {
        'auto_reply': cfg,
        'auto_reply_start_at': datetime_for_input(cfg.start_at) if cfg else '',
        'auto_reply_end_at': datetime_for_input(cfg.end_at) if cfg else '',
        'auto_reply_default_subject': DEFAULT_SUBJECT,
    }


def _maybe_save_auto_reply(user, mailbox, form) -> bool:
    """Speichert Auto-Reply nur wenn berechtigt. True wenn gespeichert/aktualisiert."""
    from app.utils.multi_mailboxes import can_configure_mailbox_auto_reply
    from app.blueprints.email.auto_reply import (
        apply_auto_reply_from_form,
        get_or_create_auto_reply_config,
    )
    if not can_configure_mailbox_auto_reply(user, mailbox):
        return False
    # Felder nur anwenden wenn Formular-Abschnitt mitgeschickt wurde
    if 'auto_reply_body' not in form and 'auto_reply_enabled' not in form and 'auto_reply_subject' not in form:
        return False
    cfg = get_or_create_auto_reply_config(mailbox)
    apply_auto_reply_from_form(cfg, form)
    return True


@settings_bp.route('/mailboxes/oauth/<provider>/start')
@login_required
def mailbox_oauth_start(provider):
    """Startet Google/Microsoft OAuth (Popup oder Redirect)."""
    from app.utils.mailbox_oauth import build_oauth_authorize_url, provider_oauth_ready
    provider = (provider or '').strip().lower()
    if provider not in ('google', 'microsoft'):
        flash(translate('settings.mailboxes.oauth_unknown_provider'), 'danger')
        return redirect(url_for('settings.my_mailboxes'))
    if not provider_oauth_ready(provider):
        flash(translate('settings.mailboxes.oauth_not_configured'), 'warning')
        if has_admin_card_access(current_user, 'admin_integrations'):
            return redirect(url_for('settings.admin_integrations'))
        return redirect(url_for('settings.my_mailboxes'))
    popup = request.args.get('popup') == '1'
    try:
        return redirect(build_oauth_authorize_url(provider, popup=popup))
    except Exception as e:
        flash(translate('settings.mailboxes.oauth_error', error=str(e)), 'danger')
        return redirect(url_for('settings.my_mailboxes'))


@settings_bp.route('/mailboxes/oauth/<provider>/callback')
@login_required
def mailbox_oauth_callback(provider):
    """OAuth-Callback: Microsoft hier; Google primär über /google/callback (Legacy-URI bleibt kompatibel)."""
    from app.utils.mailbox_oauth import (
        handle_oauth_callback,
        mailbox_oauth_popup_error_html,
        mailbox_oauth_popup_success_html,
    )
    from flask import session
    provider = (provider or '').strip().lower()
    err = request.args.get('error')
    if err:
        msg = request.args.get('error_description') or err
        if session.get('mailbox_oauth_popup'):
            return mailbox_oauth_popup_error_html(msg)
        flash(translate('settings.mailboxes.oauth_error', error=msg), 'danger')
        return redirect(url_for('settings.my_mailbox_new'))

    code = request.args.get('code')
    state = request.args.get('state')
    try:
        # Legacy-Google-URI: Exchange muss dieselbe Redirect-URI wie Authorize nutzen
        legacy_google_uri = None
        if provider == 'google':
            legacy_google_uri = url_for('settings.mailbox_oauth_callback', provider='google', _external=True)
        result = handle_oauth_callback(provider, code, state, redirect_uri=legacy_google_uri)
    except Exception as e:
        if session.get('mailbox_oauth_popup'):
            return mailbox_oauth_popup_error_html(str(e))
        flash(translate('settings.mailboxes.oauth_error', error=str(e)), 'danger')
        return redirect(url_for('settings.my_mailbox_new'))

    if session.get('mailbox_oauth_popup'):
        return mailbox_oauth_popup_success_html(result)
    flash(translate('settings.mailboxes.oauth_connected'), 'success')
    return redirect(url_for('settings.my_mailbox_new'))


@settings_bp.route('/admin/mailboxes')
@login_required
def admin_mailboxes():
    """Alle Multi-Postfächer (Admin)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    if not _require_email_multi_or_redirect():
        return redirect(url_for('settings.admin_email_module'))

    from sqlalchemy.orm import joinedload
    from app.models.email import Mailbox
    mailboxes = (
        Mailbox.query.options(joinedload(Mailbox.team), joinedload(Mailbox.owner))
        .order_by(Mailbox.mailbox_type, Mailbox.display_name)
        .all()
    )
    return render_template('settings/admin_mailboxes.html', mailboxes=mailboxes)


@settings_bp.route('/admin/mailboxes/create', methods=['GET', 'POST'])
@login_required
def admin_mailbox_create():
    """Admin legt nur private Postfächer an (Team nur über Teams-Reiter)."""
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    if not _require_email_multi_or_redirect():
        return redirect(url_for('settings.admin_email_module'))

    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import apply_mailbox_credentials
    from app.utils.mailbox_oauth import pop_oauth_result, apply_oauth_tokens_to_mailbox

    users = User.query.filter(
        User.is_active == True,
        User.email != 'anonymous@system.local',
    ).order_by(User.last_name, User.first_name).all()

    if request.method == 'POST':
        name = (request.form.get('name') or '').strip() or 'Postfach'
        mb = Mailbox(
            name=name,
            display_name=name,
            mailbox_type='private',
            owner_id=request.form.get('owner_id', type=int) or current_user.id,
            team_id=None,
            is_active=True,
        )
        apply_mailbox_credentials(mb, request.form)
        oauth = pop_oauth_result()
        if oauth and (request.form.get('auth_type') == 'oauth' or request.form.get('provider') in ('google', 'microsoft')):
            apply_oauth_tokens_to_mailbox(mb, oauth)
        db.session.add(mb)
        db.session.commit()
        flash(translate('settings.mailboxes.flash_created'), 'success')
        return redirect(url_for('settings.admin_mailboxes'))

    return render_template(
        'settings/mailbox_wizard.html',
        **_mailbox_wizard_context(
            mailbox=None,
            mailbox_type='private',
            cancel_url=url_for('settings.admin_mailboxes'),
            show_owner=True,
            users=users,
        ),
    )


@settings_bp.route('/admin/mailboxes/<int:mailbox_id>/edit', methods=['GET', 'POST'])
@login_required
def admin_mailbox_edit(mailbox_id):
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    if not _require_email_multi_or_redirect():
        return redirect(url_for('settings.admin_email_module'))

    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import apply_mailbox_credentials

    mb = Mailbox.query.get_or_404(mailbox_id)
    users = User.query.filter(
        User.is_active == True,
        User.email != 'anonymous@system.local',
    ).order_by(User.last_name, User.first_name).all()

    if request.method == 'POST':
        apply_mailbox_credentials(mb, request.form)
        mb.is_active = request.form.get('is_active') == 'on'
        if mb.mailbox_type == 'private':
            mb.owner_id = request.form.get('owner_id', type=int) or mb.owner_id
            mb.team_id = None
        # Typ bleibt unverändert
        err = _replace_mailbox_logo(mb, request.files.get('logo'))
        if err:
            flash(translate(err), 'danger')
            return render_template(
                'settings/admin_mailbox_form.html',
                mailbox=mb, users=users,
            )
        db.session.commit()
        flash(translate('settings.mailboxes.flash_saved'), 'success')
        return redirect(url_for('settings.admin_mailboxes'))

    return render_template(
        'settings/admin_mailbox_form.html',
        mailbox=mb, users=users,
    )


@settings_bp.route('/admin/mailboxes/<int:mailbox_id>/delete', methods=['POST'])
@login_required
def admin_mailbox_delete(mailbox_id):
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    from app.models.email import Mailbox
    mb = Mailbox.query.get_or_404(mailbox_id)
    from app.utils.multi_mailboxes import delete_mailbox
    delete_mailbox(mb)
    db.session.commit()
    flash(translate('settings.mailboxes.flash_deleted'), 'success')
    return redirect(url_for('settings.admin_mailboxes'))


@settings_bp.route('/my-mailboxes', methods=['GET', 'POST'])
@login_required
def my_mailboxes():
    """Private Postfächer + Logo-Präferenz für Team-Postfächer."""
    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import (
        is_email_multi_enabled,
        can_add_private_mailbox,
        get_max_private_mailboxes,
        count_private_mailboxes,
        get_accessible_mailboxes,
        get_mailbox_use_logo,
        set_mailbox_use_logo,
        user_has_mailbox_access,
    )

    if not is_email_multi_enabled():
        flash(translate('settings.mailboxes.flash_multi_disabled'), 'warning')
        return redirect(url_for('settings.index'))

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'delete':
            mid = request.form.get('mailbox_id', type=int)
            mb = Mailbox.query.filter_by(id=mid, owner_id=current_user.id, mailbox_type='private').first_or_404()
            from app.utils.multi_mailboxes import delete_mailbox
            delete_mailbox(mb)
            db.session.commit()
            flash(translate('settings.mailboxes.flash_deleted'), 'success')
            return redirect(url_for('settings.my_mailboxes'))

        if action == 'set_use_logo':
            mid = request.form.get('mailbox_id', type=int)
            mb = Mailbox.query.get_or_404(mid)
            if not user_has_mailbox_access(current_user, mb, 'read'):
                flash(translate('settings.admin.flash_unauthorized'), 'danger')
                return redirect(url_for('settings.my_mailboxes'))
            set_mailbox_use_logo(current_user, mb, request.form.get('use_logo') == 'on')
            db.session.commit()
            flash(translate('settings.mailboxes.flash_logo_pref_saved'), 'success')
            return redirect(url_for('settings.my_mailboxes'))

    private = Mailbox.query.filter_by(
        owner_id=current_user.id, mailbox_type='private'
    ).order_by(Mailbox.display_name).all()
    accessible = get_accessible_mailboxes(current_user)
    team_mailboxes_prefs = [
        {
            'mailbox': mb,
            'use_logo': get_mailbox_use_logo(current_user, mb),
        }
        for mb in accessible
        if mb.mailbox_type == 'team'
    ]
    return render_template(
        'settings/my_mailboxes.html',
        private_mailboxes=private,
        accessible_mailboxes=accessible,
        team_mailboxes_prefs=team_mailboxes_prefs,
        can_add=can_add_private_mailbox(current_user),
        max_private=get_max_private_mailboxes(),
        used_private=count_private_mailboxes(current_user.id),
    )


@settings_bp.route('/my-mailboxes/new', methods=['GET', 'POST'])
@login_required
def my_mailbox_new():
    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import (
        is_email_multi_enabled,
        can_add_private_mailbox,
        get_max_private_mailboxes,
        apply_mailbox_credentials,
    )
    from app.utils.mailbox_oauth import pop_oauth_result, apply_oauth_tokens_to_mailbox

    if not is_email_multi_enabled():
        flash(translate('settings.mailboxes.flash_multi_disabled'), 'warning')
        return redirect(url_for('settings.index'))
    if not can_add_private_mailbox(current_user):
        flash(translate('settings.mailboxes.flash_limit_reached', max=get_max_private_mailboxes()), 'danger')
        return redirect(url_for('settings.my_mailboxes'))

    if request.method == 'POST':
        name = (request.form.get('name') or '').strip() or 'Mein Postfach'
        mb = Mailbox(
            name=name,
            display_name=name,
            mailbox_type='private',
            owner_id=current_user.id,
            is_active=True,
        )
        apply_mailbox_credentials(mb, request.form)
        oauth = pop_oauth_result()
        if oauth and (request.form.get('auth_type') == 'oauth' or request.form.get('provider') in ('google', 'microsoft')):
            apply_oauth_tokens_to_mailbox(mb, oauth)
        elif request.form.get('auth_type') == 'oauth' and request.form.get('provider') in ('google', 'microsoft'):
            flash(translate('settings.mailboxes.oauth_required'), 'danger')
            return render_template(
                'settings/mailbox_wizard.html',
                **_mailbox_wizard_context(
                    mailbox=None,
                    mailbox_type='private',
                    cancel_url=url_for('settings.my_mailboxes'),
                ),
            )
        db.session.add(mb)
        db.session.commit()
        flash(translate('settings.mailboxes.flash_created'), 'success')
        return redirect(url_for('settings.my_mailboxes'))

    return render_template(
        'settings/mailbox_wizard.html',
        **_mailbox_wizard_context(
            mailbox=None,
            mailbox_type='private',
            cancel_url=url_for('settings.my_mailboxes'),
        ),
    )


@settings_bp.route('/my-mailboxes/<int:mailbox_id>/edit', methods=['GET', 'POST'])
@login_required
def my_mailbox_edit(mailbox_id):
    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import (
        is_email_multi_enabled,
        apply_mailbox_credentials,
        can_configure_mailbox_auto_reply,
    )
    from app.utils.mailbox_oauth import pop_oauth_result, apply_oauth_tokens_to_mailbox

    if not is_email_multi_enabled():
        flash(translate('settings.mailboxes.flash_multi_disabled'), 'warning')
        return redirect(url_for('settings.index'))

    mb = Mailbox.query.filter_by(
        id=mailbox_id, owner_id=current_user.id, mailbox_type='private'
    ).first_or_404()

    if request.method == 'POST':
        apply_mailbox_credentials(mb, request.form)
        oauth = pop_oauth_result()
        if oauth and (request.form.get('auth_type') == 'oauth' or request.form.get('provider') in ('google', 'microsoft')):
            apply_oauth_tokens_to_mailbox(mb, oauth)
        mb.is_active = request.form.get('is_active') == 'on'
        _maybe_save_auto_reply(current_user, mb, request.form)
        db.session.commit()
        flash(translate('settings.mailboxes.flash_saved'), 'success')
        return redirect(url_for('settings.my_mailboxes'))

    ar = _auto_reply_template_vars(mb) if can_configure_mailbox_auto_reply(current_user, mb) else {}
    return render_template(
        'settings/mailbox_wizard.html',
        **_mailbox_wizard_context(
            mailbox=mb,
            mailbox_type='private',
            cancel_url=url_for('settings.my_mailboxes'),
            show_auto_reply=bool(ar),
            **ar,
        ),
    )


@settings_bp.route('/mailbox-logo/<path:filename>')
@login_required
def mailbox_logo(filename):
    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import mailbox_upload_dir, user_has_mailbox_access
    from flask import send_from_directory

    mb = Mailbox.query.filter_by(logo_filename=filename).first()
    if not mb:
        abort(404)
    if not getattr(current_user, 'is_admin', False) and not user_has_mailbox_access(current_user, mb, 'read'):
        abort(403)
    return send_from_directory(mailbox_upload_dir(), filename)


@settings_bp.route('/admin/teams/<int:team_id>/mailboxes', methods=['GET', 'POST'])
@login_required
def team_mailboxes(team_id):
    """Team-Postfächer: Admin oder Teamleitung (Liste + Löschen)."""
    from app.models.team import Team
    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import can_manage_team, is_email_multi_enabled

    team = Team.query.get_or_404(team_id)
    if not can_manage_team(current_user, team.id):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    from app.utils.team_module_settings import is_team_section_enabled
    if not is_team_section_enabled(team.id, 'email'):
        flash(translate('settings.team_settings.flash_email_disabled'), 'warning')
        return redirect(url_for('settings.admin_team_detail', team_id=team.id))
    if not is_email_multi_enabled():
        flash(translate('settings.mailboxes.flash_multi_disabled'), 'warning')
        return redirect(url_for('settings.admin_team_detail', team_id=team.id))

    if request.method == 'POST' and request.form.get('action') == 'delete':
        mid = request.form.get('mailbox_id', type=int)
        mb = Mailbox.query.filter_by(id=mid, team_id=team.id, mailbox_type='team').first_or_404()
        from app.utils.multi_mailboxes import delete_mailbox
        delete_mailbox(mb)
        db.session.commit()
        flash(translate('settings.mailboxes.flash_deleted'), 'success')
        return redirect(url_for('settings.team_mailboxes', team_id=team.id))

    mailboxes = Mailbox.query.filter_by(
        team_id=team.id, mailbox_type='team'
    ).order_by(Mailbox.display_name).all()
    return render_template('settings/team_mailboxes.html', team=team, mailboxes=mailboxes)


@settings_bp.route('/admin/teams/<int:team_id>/mailboxes/new', methods=['GET', 'POST'])
@login_required
def team_mailbox_new(team_id):
    from app.models.team import Team
    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import (
        can_manage_team,
        is_email_multi_enabled,
        apply_mailbox_credentials,
    )
    from app.utils.mailbox_oauth import pop_oauth_result, apply_oauth_tokens_to_mailbox

    team = Team.query.get_or_404(team_id)
    if not can_manage_team(current_user, team.id):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    if not is_email_multi_enabled():
        flash(translate('settings.mailboxes.flash_multi_disabled'), 'warning')
        return redirect(url_for('settings.admin_team_detail', team_id=team.id))

    wizard_kw = dict(
        mailbox_type='team',
        team_id=team.id,
        cancel_url=url_for('settings.team_mailboxes', team_id=team.id),
        show_logo=True,
    )

    if request.method == 'POST':
        name = (request.form.get('name') or '').strip() or f'{team.name} Postfach'
        mb = Mailbox(
            name=name,
            display_name=name,
            mailbox_type='team',
            team_id=team.id,
            is_active=True,
        )
        apply_mailbox_credentials(mb, request.form)
        oauth = pop_oauth_result()
        if oauth and (request.form.get('auth_type') == 'oauth' or request.form.get('provider') in ('google', 'microsoft')):
            apply_oauth_tokens_to_mailbox(mb, oauth)
        db.session.add(mb)
        db.session.flush()
        err = _replace_mailbox_logo(mb, request.files.get('logo'))
        if err:
            db.session.rollback()
            flash(translate(err), 'danger')
            return render_template(
                'settings/mailbox_wizard.html',
                **_mailbox_wizard_context(mailbox=None, **wizard_kw),
            )
        db.session.commit()
        flash(translate('settings.mailboxes.flash_created'), 'success')
        return redirect(url_for('settings.team_mailboxes', team_id=team.id))

    return render_template(
        'settings/mailbox_wizard.html',
        **_mailbox_wizard_context(mailbox=None, **wizard_kw),
    )


@settings_bp.route('/admin/teams/<int:team_id>/mailboxes/<int:mailbox_id>/edit', methods=['GET', 'POST'])
@login_required
def team_mailbox_edit(team_id, mailbox_id):
    from app.models.team import Team
    from app.models.email import Mailbox
    from app.utils.multi_mailboxes import (
        can_manage_team,
        can_configure_mailbox_auto_reply,
        is_email_multi_enabled,
        apply_mailbox_credentials,
    )
    from app.utils.mailbox_oauth import pop_oauth_result, apply_oauth_tokens_to_mailbox

    team = Team.query.get_or_404(team_id)
    if not can_manage_team(current_user, team.id):
        flash(translate('settings.admin.flash_unauthorized'), 'danger')
        return redirect(url_for('settings.index'))
    if not is_email_multi_enabled():
        flash(translate('settings.mailboxes.flash_multi_disabled'), 'warning')
        return redirect(url_for('settings.admin_team_detail', team_id=team.id))

    mb = Mailbox.query.filter_by(id=mailbox_id, team_id=team.id, mailbox_type='team').first_or_404()
    show_ar = can_configure_mailbox_auto_reply(current_user, mb)
    ar = _auto_reply_template_vars(mb) if show_ar else {}
    wizard_kw = dict(
        mailbox_type='team',
        team_id=team.id,
        cancel_url=url_for('settings.team_mailboxes', team_id=team.id),
        show_logo=True,
        show_auto_reply=show_ar,
        **ar,
    )

    if request.method == 'POST':
        apply_mailbox_credentials(mb, request.form)
        oauth = pop_oauth_result()
        if oauth and (request.form.get('auth_type') == 'oauth' or request.form.get('provider') in ('google', 'microsoft')):
            apply_oauth_tokens_to_mailbox(mb, oauth)
        mb.is_active = request.form.get('is_active') == 'on'
        err = _replace_mailbox_logo(mb, request.files.get('logo'))
        if err:
            flash(translate(err), 'danger')
            return render_template(
                'settings/mailbox_wizard.html',
                **_mailbox_wizard_context(mailbox=mb, **wizard_kw),
            )
        _maybe_save_auto_reply(current_user, mb, request.form)
        db.session.commit()
        flash(translate('settings.mailboxes.flash_saved'), 'success')
        return redirect(url_for('settings.team_mailboxes', team_id=team.id))

    return render_template(
        'settings/mailbox_wizard.html',
        **_mailbox_wizard_context(mailbox=mb, **wizard_kw),
    )
