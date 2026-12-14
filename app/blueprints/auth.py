from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy.exc import IntegrityError
from app import db, limiter
from app.models.user import User
from app.models.email import EmailPermission
from app.models.chat import Chat, ChatMember
from app.models.whitelist import WhitelistEntry
from app.models.settings import SystemSettings
from app.utils.i18n import translate
from app.utils.session_manager import create_session, rotate_session_on_login, revoke_session_by_id
from app.utils.totp import verify_totp
from app.utils.password_policy import validate_password
from app.utils.bot_protection import get_template_context, validate_bot_protection
from datetime import datetime, timedelta
from urllib.parse import urlparse
import logging
from app.utils.common import portal_now_naive
from app.utils.log_privacy import mask_email

auth_bp = Blueprint('auth', __name__)


def _auth_template_kwargs(**extra):
    """Common template context for auth pages including bot protection."""
    from app.utils.auth_branding import get_auth_branding_context

    kwargs = get_auth_branding_context()
    kwargs['color_gradient'] = kwargs.get('auth_form_gradient') or get_color_gradient()
    try:
        from app.utils.google_login import google_login_ready
        kwargs['google_login_ready'] = google_login_ready()
    except Exception:
        kwargs['google_login_ready'] = False
    try:
        from app.utils.webauthn_helper import passkeys_supported_for_request, localhost_passkey_url
        kwargs['passkeys_supported'] = passkeys_supported_for_request()
        kwargs['passkeys_localhost_url'] = localhost_passkey_url()
    except Exception:
        kwargs['passkeys_supported'] = False
        kwargs['passkeys_localhost_url'] = None
    kwargs.update(get_template_context())
    kwargs.update(extra)
    return kwargs


def get_color_gradient():
    """Holt den Farbverlauf aus den System-Einstellungen."""
    gradient_setting = SystemSettings.query.filter_by(key='color_gradient').first()
    return gradient_setting.value if gradient_setting else None


def _google_register_template_kwargs(**extra):
    """Auth-Template-Kontext inkl. optionalem Google-Registrierungs-Prefill."""
    from app.utils.google_login import get_google_register_prefill
    from app.services.company_mail_auth import (
        is_company_email_register_only,
        get_configured_company_domains,
    )
    kwargs = _auth_template_kwargs(**extra)
    kwargs['google_prefill'] = get_google_register_prefill()
    kwargs['company_email_register_only'] = is_company_email_register_only()
    kwargs['company_email_domains'] = get_configured_company_domains()
    return kwargs


def _flash_existing_registration(existing_user):
    """Einheitliche Meldung bei bereits registrierter E-Mail (vermeidet User-Enumeration)."""
    flash(translate('auth.flash.register_pending_admin'), 'info')
    return redirect(url_for('auth.login'))


def _finish_registration(new_user, email_sent, is_whitelisted, *, google_verified=False, mailbox_verified=False):
    """Erfolgsmeldung + Redirect nach erfolgreicher Registrierung."""
    if mailbox_verified:
        flash(translate('auth.flash.register_success_company_mailbox'), 'success')
        return _finalize_portal_login(new_user, remember=False)

    if is_whitelisted:
        if google_verified:
            flash(translate('auth.flash.register_success_google_whitelisted'), 'success')
            return _finalize_portal_login(new_user, remember=False)
        rotate_session_on_login()
        login_user(new_user, remember=False)
        session['user_scope'] = 'portal'
        if email_sent:
            flash(translate('auth.flash.register_success_whitelisted'), 'success')
        else:
            flash(translate('auth.flash.register_success_whitelisted_no_email'), 'warning')
        return redirect(url_for('auth.confirm_email'))

    # Manuelle Freischaltung bleibt — bei Google entfällt nur der Bestätigungscode
    if google_verified:
        flash(translate('auth.flash.register_pending_admin_google'), 'info')
    else:
        flash(translate('auth.flash.register_pending_admin'), 'info')
    return redirect(url_for('auth.login'))


def _clear_pending_2fa_login():
    """Entfernt zwischengespeicherte 2FA-Login-Daten."""
    session.pop('pending_2fa_user_id', None)
    session.pop('pending_2fa_created_at', None)
    session.pop('pending_2fa_remember', None)
    session.pop('pending_2fa_next', None)
    session.pop('pending_2fa_recovery_sent_at', None)
    session.pop('pending_2fa_recover', None)


_PENDING_2FA_TTL_SECONDS = 600


def _set_pending_2fa_login(user_id, remember=False, next_page=None, recover=False):
    import time
    session['pending_2fa_user_id'] = user_id
    session['pending_2fa_created_at'] = time.time()
    session['pending_2fa_remember'] = remember
    if next_page:
        session['pending_2fa_next'] = next_page
    else:
        session.pop('pending_2fa_next', None)
    if recover:
        session['pending_2fa_recover'] = True


def _get_valid_pending_2fa_user_id():
    import time
    pending_user_id = session.get('pending_2fa_user_id')
    if not pending_user_id:
        return None
    created_at = session.get('pending_2fa_created_at')
    try:
        if created_at is None or (time.time() - float(created_at)) > _PENDING_2FA_TTL_SECONDS:
            _clear_pending_2fa_login()
            return None
    except (TypeError, ValueError):
        _clear_pending_2fa_login()
        return None
    return pending_user_id


def _login_2fa_template_context(user, has_passkeys):
    from flask import current_app

    email_recovery_enabled = bool(
        current_app.config.get('TWO_FACTOR_EMAIL_RECOVERY_ENABLED', True)
    )
    recovery_pending = bool(
        email_recovery_enabled
        and user.totp_recovery_code
        and user.totp_recovery_code_expires
        and portal_now_naive() <= user.totp_recovery_code_expires
    )
    return {
        'has_passkeys': has_passkeys,
        'email_recovery_enabled': email_recovery_enabled,
        'recovery_code_pending': recovery_pending,
        **_auth_template_kwargs(),
    }


def _sanitize_next_page(candidate):
    """Erlaubt nur interne Redirect-Ziele (relative URL oder gleiche Origin)."""
    value = (candidate or "").strip()
    if not value:
        return None

    parsed = urlparse(value)

    # Interne relative Pfade erlauben, aber kein protocol-relative //host.
    if not parsed.scheme and not parsed.netloc:
        if value.startswith('/') and not value.startswith('//'):
            return value
        return None

    # Absolute URL nur erlauben, wenn sie zur aktuellen Origin gehört.
    request_host = request.host.lower()
    target_host = (parsed.netloc or "").lower()
    if parsed.scheme in {"http", "https"} and target_host == request_host:
        return f"{parsed.path or '/'}{('?' + parsed.query) if parsed.query else ''}"

    return None


def _validate_user_for_login(user):
    """Gemeinsame Login-Validierung (Passwort, Passkey, Google)."""
    if user.failed_login_until and datetime.utcnow() < user.failed_login_until:
        remaining_seconds = int((user.failed_login_until - datetime.utcnow()).total_seconds())
        raise ValueError(translate('auth.flash.account_locked', seconds=remaining_seconds))

    if user.is_guest and user.guest_expires_at:
        if portal_now_naive() > user.guest_expires_at:
            if user.is_active:
                user.is_active = False
                db.session.commit()
            raise ValueError(translate('auth.flash.guest_access_expired_contact_admin'))

    if not user.is_super_admin and user.account_active_until and portal_now_naive().date() > user.account_active_until:
        if user.is_active:
            user.is_active = False
            user.auto_deactivated_at = datetime.utcnow()
            db.session.commit()
        raise ValueError(translate('auth.flash.account_expired_contact_admin'))

    if not user.is_active:
        if user.is_guest:
            raise ValueError(translate('auth.flash.guest_access_expired_contact_admin'))
        raise ValueError(translate('auth.flash.account_not_activated'))


def _finalize_portal_login(user, remember=False, next_page=None):
    """Finalisiert den Portal-Login nach erfolgreicher Authentifizierung."""
    # Gast-Accounts benötigen keine E-Mail-Bestätigung
    # Normale Accounts: Check if email confirmation is required (nicht für Admins)
    if not user.is_guest and not user.is_email_confirmed and not user.is_admin:
        rotate_session_on_login()
        login_user(user, remember=remember)
        session['user_scope'] = 'portal'
        create_session(user.id)
        flash(translate('auth.flash.confirm_email_required'), 'info')
        return redirect(url_for('auth.confirm_email'))

    # Update last login
    user.last_login = datetime.utcnow()
    db.session.commit()

    # Session-Fixation-Schutz: Cookie-Session rotieren, dann Auth setzen
    rotate_session_on_login()
    login_user(user, remember=remember)
    session['user_scope'] = 'portal'

    # Erstelle Session für Session-Management
    create_session(user.id)

    # Prüfe ob Passwort geändert werden muss
    if user.must_change_password:
        flash(translate('auth.flash.must_change_password'), 'warning')
        return redirect(url_for('auth.change_password'))

    # Add user to main chat if not already a member and user has chat access.
    # Gast-Accounts werden NICHT automatisch in den Haupt-Chat aufgenommen.
    from app.utils.access_control import has_module_access
    if not user.is_guest and has_module_access(user, 'module_chat'):
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if main_chat:
            existing_membership = ChatMember.query.filter_by(
                chat_id=main_chat.id,
                user_id=user.id
            ).first()

            if not existing_membership:
                chat_member = ChatMember(
                    chat_id=main_chat.id,
                    user_id=user.id
                )
                db.session.add(chat_member)
                db.session.commit()

    # Make session permanent if remember me is checked
    if remember:
        session.permanent = True

    safe_next_page = _sanitize_next_page(next_page)

    from app.blueprints.setup import is_setup_needed
    if is_setup_needed():
        if safe_next_page:
            return redirect(safe_next_page)
        return redirect(url_for('setup.setup'))

    # Redirect to next page or dashboard
    if safe_next_page:
        return redirect(safe_next_page)
    return redirect(url_for('dashboard.index'))


@auth_bp.route('/')
def index():
    """Redirect to login, dashboard, or setup."""
    # Prüfe ob Setup nötig ist
    from app.blueprints.setup import is_setup_needed
    if is_setup_needed():
        return redirect(url_for('setup.setup'))
    
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))
    return redirect(url_for('auth.login'))


@auth_bp.route('/register', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def register():
    """User registration."""
    # Prüfe ob Setup nötig ist
    from app.blueprints.setup import is_setup_needed
    from app.utils.google_login import (
        clear_google_register_prefill,
        get_google_register_prefill,
        save_google_profile_picture,
    )
    if is_setup_needed():
        return redirect(url_for('setup.setup'))
    
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))

    if request.args.get('clear_google') == '1':
        clear_google_register_prefill()
        return redirect(url_for('auth.register'))

    google_prefill = get_google_register_prefill()
    
    if request.method == 'POST':
        bot_ok, _ = validate_bot_protection(request, 'register')
        if not bot_ok:
            flash(translate('auth.flash.bot_protection_failed'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())

        # Bei Google-Prefill ist die E-Mail fest (verifiziert) und darf nicht geändert werden
        if google_prefill:
            email = (google_prefill.get('email') or '').strip().lower()
            google_sub = google_prefill.get('sub') or ''
        else:
            email = request.form.get('email', '').strip().lower()
            google_sub = None

        password = request.form.get('password', '')
        password_confirm = request.form.get('password_confirm', '')
        first_name = request.form.get('first_name', '').strip()
        last_name = request.form.get('last_name', '').strip()
        phone = request.form.get('phone', '').strip()
        dark_mode = request.form.get('dark_mode') == 'on'
        from app.utils.profile_pictures import (
            get_uploaded_profile_picture,
            save_uploaded_profile_picture,
            validate_profile_picture_file,
        )
        profile_file = get_uploaded_profile_picture(request.files)
        
        # Validation
        if not all([email, password, first_name, last_name]):
            flash(translate('auth.flash.fill_all_fields'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())

        if request.form.get('privacy_accepted') not in ('on', '1', 'true', 'yes'):
            flash(translate('auth.register_privacy.required_error'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())
        
        if password != password_confirm:
            flash(translate('auth.flash.passwords_dont_match'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())

        # Registrierung: mind. 12 Zeichen + Groß-/Kleinbuchstaben, Zahl, Sonderzeichen
        is_valid, _ = validate_password(
            password, user_inputs=[email.split('@')[0], first_name, last_name]
        )
        if not is_valid:
            flash(translate('auth.flash.password_requirements'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())

        picture_error = validate_profile_picture_file(profile_file)
        if picture_error == 'type':
            flash(translate('auth.flash.picture_invalid_type'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())
        if picture_error == 'size':
            flash(translate('auth.flash.picture_too_large'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())
        
        # Check if user already exists
        existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            # Pending-User: Freigabe-Hinweis statt irreführender "bereits registriert"-Fehler
            return _flash_existing_registration(existing_user)

        if google_sub:
            existing_google = User.query.filter_by(google_sub=google_sub).first()
            if existing_google:
                clear_google_register_prefill()
                flash(translate('auth.google.already_registered'), 'info')
                return redirect(url_for('auth.login'))
        
        # Check company email restriction & mailbox validation
        from app.services.company_mail_auth import (
            is_company_email,
            is_company_email_auth_enabled,
            is_company_email_register_only,
            get_configured_company_domains,
            verify_mailbox_credentials,
            provision_user_company_mailbox,
        )

        is_comp_mail = is_company_email(email)
        register_only = is_company_email_register_only()
        if register_only and not is_comp_mail:
            domains_str = ", ".join(get_configured_company_domains())
            flash(translate('auth.flash.only_company_email_allowed', domains=domains_str), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())

        mailbox_verified = False
        if (is_company_email_auth_enabled() or register_only) and is_comp_mail:
            mail_ok, err_code, _ = verify_mailbox_credentials(email, password)
            if not mail_ok:
                if err_code == 'AUTH_FAILED':
                    flash(translate('auth.flash.mailbox_login_failed'), 'danger')
                elif err_code == 'CONNECTION_ERROR':
                    flash(translate('auth.flash.mailbox_server_unreachable'), 'danger')
                elif err_code == 'CONFIG_MISSING':
                    flash(translate('auth.flash.mailbox_config_missing'), 'danger')
                else:
                    flash(translate('auth.flash.mailbox_verification_failed'), 'danger')
                return render_template('auth/register.html', **_google_register_template_kwargs())
            mailbox_verified = True

        # Check if email is whitelisted
        is_whitelisted = WhitelistEntry.is_email_whitelisted(email) or mailbox_verified
        google_verified = bool(google_sub)
        
        # Get default accent color from system settings
        from app.models.settings import SystemSettings
        default_accent_color_setting = SystemSettings.query.filter_by(key='default_accent_color').first()
        default_accent_color = default_accent_color_setting.value if default_accent_color_setting else '#0d6efd'
        
        # Create new user (active if whitelisted/mailbox_verified, inactive otherwise)
        new_user = User(
            email=email,
            first_name=first_name,
            last_name=last_name,
            phone=phone,
            is_active=is_whitelisted or mailbox_verified,
            is_admin=False,
            dark_mode=dark_mode,
            accent_color=default_accent_color,
            is_email_confirmed=google_verified or mailbox_verified,
        )
        if google_verified:
            new_user.google_sub = google_sub
            new_user.google_email = email
            new_user.google_linked_at = datetime.utcnow()
        new_user.set_password(password)
        
        email_sent = False
        try:
            db.session.add(new_user)
            db.session.flush()

            if profile_file:
                save_uploaded_profile_picture(new_user, profile_file)
            elif google_verified and google_prefill.get('picture'):
                save_google_profile_picture(new_user, google_prefill.get('picture'))

            # Standardrollen + E-Mail-Rechte vor dem Commit — unabhängig vom Mailversand
            from app.utils.access_control import apply_default_roles_to_user
            apply_default_roles_to_user(new_user)

            email_perm = EmailPermission(
                user_id=new_user.id,
                can_read=True,
                can_send=True
            )
            db.session.add(email_perm)

            if mailbox_verified:
                provision_user_company_mailbox(new_user, password)

            db.session.commit()
        except IntegrityError:
            # Doppel-Submit / Race: User wurde parallel angelegt
            db.session.rollback()
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                return _flash_existing_registration(existing_user)
            flash(translate('auth.flash.email_already_registered'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())
        except Exception as e:
            db.session.rollback()
            logging.exception('User create failed during registration for %s: %s', mask_email(email), e)
            flash(translate('auth.flash.fill_all_fields'), 'danger')
            return render_template('auth/register.html', **_google_register_template_kwargs())

        clear_google_register_prefill()

        try:
            # Bestätigungscode erst nach Freischaltung:
            # Whitelist = sofort aktiv → Code jetzt; sonst erst bei Admin-Freischaltung.
            # Google- oder Postfach-verifiziert: kein Bestätigungscode erforderlich.
            if is_whitelisted and not google_verified and not mailbox_verified:
                from app.utils.email_sender import send_confirmation_email
                email_sent = send_confirmation_email(new_user)

            # Add user to main chat if it exists
            # Alle aktiven Benutzer werden zum Haupt-Chat hinzugefügt (vollwertige Accounts)
            if new_user.is_active and not new_user.is_guest:
                main_chat = Chat.query.filter_by(is_main_chat=True).first()
                if main_chat:
                    # Prüfe ob Benutzer bereits Mitglied ist
                    existing_member = ChatMember.query.filter_by(
                        chat_id=main_chat.id,
                        user_id=new_user.id
                    ).first()
                    if not existing_member:
                        member = ChatMember(
                            chat_id=main_chat.id,
                            user_id=new_user.id
                        )
                        db.session.add(member)
                        db.session.commit()
        except Exception as e:
            logging.exception('Post-create steps failed during registration for %s: %s', mask_email(email), e)
        
        return _finish_registration(
            new_user, email_sent, is_whitelisted, google_verified=google_verified, mailbox_verified=mailbox_verified
        )
    
    return render_template('auth/register.html', **_google_register_template_kwargs())


def _resolve_invite_code(raw_code):
    """Return (invite, team, error_key) for a registration invite code."""
    from app.models.team import TeamInviteCode, Team

    code = (raw_code or '').strip()
    if not code:
        return None, None, 'auth.coderegister.flash_code_required'
    invite = TeamInviteCode.query.filter_by(code=code).first()
    if not invite or not invite.is_valid():
        return None, None, 'auth.coderegister.flash_code_invalid'
    team = Team.query.get(invite.team_id)
    if not team:
        return None, None, 'auth.coderegister.flash_code_invalid'
    return invite, team, None


@auth_bp.route('/coderegister', methods=['GET', 'POST'])
@auth_bp.route('/coderegister/<code>', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def coderegister(code=None):
    """Team invite registration — linked from /register; optionally indexed."""
    from app.blueprints.setup import is_setup_needed
    from app.models.team import TeamMember

    if is_setup_needed():
        return redirect(url_for('setup.setup'))

    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))

    prefill_code = code or request.args.get('code') or ''
    invite_preview = None
    team_preview = None
    if prefill_code:
        invite_preview, team_preview, _ = _resolve_invite_code(prefill_code)

    def _tpl(**extra):
        ctx = _auth_template_kwargs(
            invite_code=prefill_code,
            invite_team=team_preview,
            invite_valid=bool(invite_preview and team_preview),
            invite_is_portal=bool(invite_preview and invite_preview.is_portal_user),
            invite_account_active_until=(
                invite_preview.account_active_until if (invite_preview and team_preview) else None
            ),
        )
        ctx.update(extra)
        return ctx

    if request.method == 'POST':
        bot_ok, _ = validate_bot_protection(request, 'register')
        if not bot_ok:
            flash(translate('auth.flash.bot_protection_failed'), 'danger')
            return render_template('auth/coderegister.html', **_tpl())

        form_code = request.form.get('invite_code', '').strip() or prefill_code
        invite, team, err = _resolve_invite_code(form_code)
        if err:
            flash(translate(err), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code))

        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        password_confirm = request.form.get('password_confirm', '')
        first_name = request.form.get('first_name', '').strip()
        last_name = request.form.get('last_name', '').strip()
        phone = request.form.get('phone', '').strip()
        dark_mode = request.form.get('dark_mode') == 'on'
        from app.utils.profile_pictures import (
            get_uploaded_profile_picture,
            save_uploaded_profile_picture,
            validate_profile_picture_file,
        )
        profile_file = get_uploaded_profile_picture(request.files)

        if not all([email, password, first_name, last_name]):
            flash(translate('auth.flash.fill_all_fields'), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code, invite_team=team, invite_valid=True))

        if password != password_confirm:
            flash(translate('auth.flash.passwords_dont_match'), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code, invite_team=team, invite_valid=True))

        is_valid, _ = validate_password(
            password, user_inputs=[email.split('@')[0], first_name, last_name]
        )
        if not is_valid:
            flash(translate('auth.flash.password_requirements'), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code, invite_team=team, invite_valid=True))

        picture_error = validate_profile_picture_file(profile_file)
        if picture_error == 'type':
            flash(translate('auth.flash.picture_invalid_type'), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code, invite_team=team, invite_valid=True))
        if picture_error == 'size':
            flash(translate('auth.flash.picture_too_large'), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code, invite_team=team, invite_valid=True))

        existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            return _flash_existing_registration(existing_user)

        default_accent_color_setting = SystemSettings.query.filter_by(key='default_accent_color').first()
        default_accent_color = default_accent_color_setting.value if default_accent_color_setting else '#0d6efd'

        is_portal_user = bool(invite and invite.is_portal_user)
        new_user = User(
            email=email,
            first_name=first_name,
            last_name=last_name,
            phone=phone,
            is_active=True,
            is_admin=False,
            dark_mode=dark_mode,
            accent_color=default_accent_color,
            is_email_confirmed=False,
            can_access_public=is_portal_user,
            can_access_private=is_portal_user,
            can_access_team=True,
            account_active_until=invite.account_active_until if invite else None,
        )
        new_user.set_password(password)

        email_sent = False
        try:
            db.session.add(new_user)
            db.session.flush()

            if profile_file:
                save_uploaded_profile_picture(new_user, profile_file)

            from app.utils.access_control import apply_default_roles_to_user
            apply_default_roles_to_user(new_user)

            if not is_portal_user:
                new_user.can_access_public = False
                new_user.can_access_private = False
                new_user.can_access_team = True

            db.session.add(EmailPermission(user_id=new_user.id, can_read=True, can_send=True))
            db.session.add(TeamMember(team_id=team.id, user_id=new_user.id))

            invite.uses_count = (invite.uses_count or 0) + 1
            if invite.max_uses is not None and invite.uses_count >= invite.max_uses:
                invite.is_active = False

            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                return _flash_existing_registration(existing_user)
            flash(translate('auth.flash.email_already_registered'), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code, invite_team=team, invite_valid=True))
        except Exception as e:
            db.session.rollback()
            logging.exception('User create failed during code registration for %s: %s', mask_email(email), e)
            flash(translate('auth.flash.fill_all_fields'), 'danger')
            return render_template('auth/coderegister.html', **_tpl(invite_code=form_code, invite_team=team, invite_valid=True))

        try:
            from app.utils.email_sender import send_confirmation_email
            email_sent = send_confirmation_email(new_user)

            if new_user.is_active and not new_user.is_guest:
                main_chat = Chat.query.filter_by(is_main_chat=True).first()
                if main_chat:
                    existing_member = ChatMember.query.filter_by(
                        chat_id=main_chat.id,
                        user_id=new_user.id
                    ).first()
                    if not existing_member:
                        db.session.add(ChatMember(chat_id=main_chat.id, user_id=new_user.id))
                        db.session.commit()
            from app.utils.team_chat import ensure_team_chat
            ensure_team_chat(team, created_by=new_user.id)
            db.session.commit()
        except Exception as e:
            logging.exception('Post-create steps failed during code registration for %s: %s', mask_email(email), e)

        return _finish_registration(
            new_user, email_sent, True, google_verified=False
        )

    return render_template('auth/coderegister.html', **_tpl())


@auth_bp.route('/desktop-login', methods=['GET'])
@auth_bp.route('/auth/desktop-login', methods=['GET'])
@limiter.limit("10 per 15 minutes")
def desktop_login():
    """Desktop app SSO entry: consumes a short-lived single-use exchange code."""
    raw_code = request.args.get('code', '').strip()
    next_page = _sanitize_next_page(request.args.get('next')) or url_for('dashboard.index')

    if not raw_code:
        return redirect(url_for('auth.login'))

    from app.models.api_token import ApiToken
    code_row = ApiToken.find_by_raw_token(raw_code)
    if not code_row or code_row.name != '__desktop_sso_code__' or code_row.is_expired():
        return redirect(url_for('auth.login'))

    user = code_row.user
    db.session.delete(code_row)
    db.session.commit()

    if not user:
        return redirect(url_for('auth.login'))
    try:
        _validate_user_for_login(user)
    except ValueError:
        return redirect(url_for('auth.login'))

    resp = _finalize_portal_login(user, remember=True, next_page=next_page)
    resp.headers['Referrer-Policy'] = 'no-referrer'
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit("5 per 15 minutes", methods=["POST"])
def login():
    """User login mit Rate Limiting (nur POST — GET-/Redirect-Views zählen nicht)."""
    # Prüfe ob Setup nötig ist (ohne bestehenden Admin → Setup; mit Admin → Login erlauben)
    from app.blueprints.setup import is_setup_needed
    from app.models.user import User
    if is_setup_needed() and User.query.count() == 0:
        return redirect(url_for('setup.setup'))
    
    if current_user.is_authenticated:
        if is_setup_needed():
            next_page = _sanitize_next_page(request.args.get('next'))
            if next_page:
                return redirect(next_page)
            return redirect(url_for('setup.setup'))
        return redirect(url_for('dashboard.index'))
    
    # Alte 2FA-Pending-Session bereinigen, wenn der Login neu gestartet wird
    if request.method == 'GET':
        _clear_pending_2fa_login()

    if request.method == 'POST':
        bot_ok, _ = validate_bot_protection(request, 'login')
        if not bot_ok:
            flash(translate('auth.flash.bot_protection_failed'), 'danger')
            return render_template('auth/login.html', **_auth_template_kwargs())

        login_input = request.form.get('email', '').strip()
        email = login_input.lower()
        password = request.form.get('password', '')
        remember = request.form.get('remember', False) == 'on'
        next_page = _sanitize_next_page(request.form.get('next') or request.args.get('next'))
        
        if not email or not password:
            flash(translate('auth.flash.enter_email_password'), 'danger')
            return render_template('auth/login.html', **_auth_template_kwargs())
        
        # Assessment-Login: gleicher Login-Endpunkt, aber Username statt E-Mail.
        if '@' not in login_input:
            from app.utils.common import is_module_enabled
            if not is_module_enabled('module_assessment'):
                flash('Ungültiger Benutzername oder Passwort.', 'danger')
                return render_template('auth/login.html', **_auth_template_kwargs())

            from app.models.assessment import AssessmentUser

            assessment_user = AssessmentUser.query.filter_by(username=login_input.lower()).first()

            if assessment_user and assessment_user.failed_login_until and datetime.utcnow() < assessment_user.failed_login_until:
                flash('Ungültiger Benutzername oder Passwort.', 'danger')
                return render_template('auth/login.html', **_auth_template_kwargs())

            if not assessment_user or not assessment_user.check_password(password):
                if assessment_user:
                    assessment_user.failed_login_attempts = (
                        assessment_user.failed_login_attempts or 0
                    ) + 1
                    if assessment_user.failed_login_attempts >= 5:
                        assessment_user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                        assessment_user.failed_login_attempts = 0
                    db.session.commit()
                flash('Ungültiger Benutzername oder Passwort.', 'danger')
                return render_template('auth/login.html', **_auth_template_kwargs())

            if not assessment_user.is_active:
                flash('Konto ist deaktiviert.', 'warning')
                return render_template('auth/login.html', **_auth_template_kwargs())

            assessment_user.failed_login_attempts = 0
            assessment_user.failed_login_until = None
            assessment_user.last_login = datetime.utcnow()
            db.session.commit()
            from app.utils.session_manager import start_assessment_session
            rotate_session_on_login()
            # Kein Remember-Me: Assessment nutzt kurze Session-Lifetime statt user_sessions.
            login_user(assessment_user, remember=False)
            start_assessment_session()
            if assessment_user.must_change_password:
                return redirect(url_for('assessment.auth.admin_setup'))
            return redirect(url_for('assessment.general.home'))

        # Unterstütze konfigurierte Gast-Domain für Gast-Accounts
        from app.utils.guest_accounts import parse_guest_login_email
        user = None
        guest_username = parse_guest_login_email(email)
        if guest_username:
            user = User.query.filter_by(guest_username=guest_username, is_guest=True).first()
        else:
            # Standard-Login für normale Accounts
            user = User.query.filter_by(email=email).first()
        
        # Prüfe ob Account gesperrt ist (Rate Limiting, ohne User-Enumeration)
        if user and user.failed_login_until and datetime.utcnow() < user.failed_login_until:
            flash(translate('auth.flash.invalid_credentials'), 'danger')
            return render_template('auth/login.html', **_auth_template_kwargs())
        
        # Prüfe Credentials
        from app.services.company_mail_auth import (
            is_company_email,
            is_company_email_auth_enabled,
            is_user_offline_login_allowed,
            verify_mailbox_credentials,
            sync_credentials_if_needed,
        )

        is_comp = is_company_email_auth_enabled() and is_company_email(email)

        if is_comp:
            mail_ok, err_code, _ = verify_mailbox_credentials(email, password)
            if mail_ok:
                if not user:
                    flash(translate('auth.flash.invalid_credentials'), 'danger')
                    return render_template('auth/login.html', **_auth_template_kwargs())
                # Synchronisiere Kennwortänderungen (Hash und verschlüsseltes Mailbox-Passwort)
                sync_credentials_if_needed(user, password)
            else:
                if err_code == 'CONNECTION_ERROR':
                    # Mailserver nicht erreichbar: Admin darf immer rein, normale User je nach Toggle
                    allow_offline = user and (user.is_admin or is_user_offline_login_allowed())
                    if allow_offline and user and user.check_password(password):
                        if user.is_admin:
                            flash(translate('auth.flash.admin_mailserver_down_login_notice'), 'warning')
                        else:
                            flash(translate('auth.flash.user_mailserver_down_login_notice'), 'warning')
                    else:
                        if user:
                            user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
                            if user.failed_login_attempts >= 5:
                                user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                                user.failed_login_attempts = 0
                            db.session.commit()
                        flash(translate('auth.flash.mailserver_unreachable_login_blocked'), 'danger')
                        return render_template('auth/login.html', **_auth_template_kwargs())
                else:
                    # AUTH_FAILED / Mailbox gesperrt / Kennwort ungültig
                    if user:
                        user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
                        if user.failed_login_attempts >= 5:
                            user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                            user.failed_login_attempts = 0
                        db.session.commit()
                    flash(translate('auth.flash.company_mailbox_blocked_or_invalid'), 'danger')
                    return render_template('auth/login.html', **_auth_template_kwargs())
        else:
            if not user or not user.check_password(password):
                # Erhöhe fehlgeschlagene Versuche
                if user:
                    user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
                    if user.failed_login_attempts >= 5:
                        user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                        user.failed_login_attempts = 0
                    db.session.commit()
                flash(translate('auth.flash.invalid_credentials'), 'danger')
                return render_template('auth/login.html', **_auth_template_kwargs())
        
        # Reset fehlgeschlagene Versuche bei erfolgreichem Passwort-Check
        user.failed_login_attempts = 0
        user.failed_login_until = None
        db.session.commit()
        
        # Prüfe Ablaufzeit für Gast-Accounts.
        # Abgelaufene Gäste werden deaktiviert (nicht sofort gelöscht), damit sie
        # für eine kurze Zeit durch Admins reaktiviert werden können.
        # guest_expires_at ist Portal-Wandzeit (naive) — mit portal_now_naive vergleichen.
        if user.is_guest and user.guest_expires_at:
            if portal_now_naive() > user.guest_expires_at:
                if user.is_active:
                    user.is_active = False
                    db.session.commit()
                flash(translate('auth.flash.guest_access_expired_contact_admin'), 'warning')
                return render_template('auth/login.html', **_auth_template_kwargs())

        if not user.is_super_admin and user.account_active_until and portal_now_naive().date() > user.account_active_until:
            if user.is_active:
                user.is_active = False
                user.auto_deactivated_at = datetime.utcnow()
                db.session.commit()
            flash(translate('auth.flash.account_expired_contact_admin'), 'warning')
            return render_template('auth/login.html', **_auth_template_kwargs())
        
        if not user.is_active:
            if user.is_guest:
                flash(translate('auth.flash.guest_access_expired_contact_admin'), 'warning')
                return render_template('auth/login.html', **_auth_template_kwargs())
            flash(translate('auth.flash.account_not_activated'), 'warning')
            return render_template('auth/login.html', **_auth_template_kwargs())
        
        # 2FA-Verifizierung in separatem Schritt
        if user.totp_enabled and user.totp_secret:
            _set_pending_2fa_login(user.id, remember=remember, next_page=next_page)
            flash(translate('auth.flash.enter_2fa_code'), 'info')
            return redirect(url_for('auth.login_2fa'))

        return _finalize_portal_login(user, remember=remember, next_page=next_page)
    
    return render_template('auth/login.html', **_auth_template_kwargs())


@auth_bp.route('/recover', methods=['GET', 'POST'])
@limiter.limit("5 per 15 minutes", methods=["POST"])
def recover():
    """Admin-Wiederherstellungs-Login und Beenden des Offline-Modus (/recover)."""
    from app.utils.offline_mode import is_offline_mode_enabled

    offline_enabled = is_offline_mode_enabled()

    if current_user.is_authenticated:
        is_portal_admin = (
            getattr(current_user, 'is_admin', False)
            and session.get('user_scope') != 'assessment'
        )
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(
                offline_mode_enabled=offline_enabled,
                non_admin_authenticated=not is_portal_admin,
            ),
        )

    if request.method == 'GET':
        _clear_pending_2fa_login()
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(offline_mode_enabled=offline_enabled),
        )

    bot_ok, _ = validate_bot_protection(request, 'login')
    if not bot_ok:
        flash(translate('auth.flash.bot_protection_failed'), 'danger')
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(offline_mode_enabled=offline_enabled),
        )

    login_input = request.form.get('email', '').strip()
    email = login_input.lower()
    password = request.form.get('password', '')
    remember = request.form.get('remember', False) == 'on'

    if not email or not password:
        flash(translate('auth.flash.enter_email_password'), 'danger')
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(offline_mode_enabled=offline_enabled),
        )

    user = User.query.filter_by(email=email).first()

    if user and user.failed_login_until and datetime.utcnow() < user.failed_login_until:
        remaining_seconds = int((user.failed_login_until - datetime.utcnow()).total_seconds())
        flash(translate('auth.flash.account_locked', seconds=remaining_seconds), 'danger')
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(offline_mode_enabled=offline_enabled),
        )

    from app.services.company_mail_auth import (
        is_company_email,
        is_company_email_auth_enabled,
        verify_mailbox_credentials,
        sync_credentials_if_needed,
    )

    is_comp = is_company_email_auth_enabled() and is_company_email(email)
    credentials_ok = False
    if is_comp:
        mail_ok, err_code, _ = verify_mailbox_credentials(email, password)
        if mail_ok and user:
            sync_credentials_if_needed(user, password)
            credentials_ok = True
        elif err_code == 'CONNECTION_ERROR' and user and user.is_admin and user.check_password(password):
            credentials_ok = True
    elif user and user.check_password(password):
        credentials_ok = True

    if not credentials_ok:
        if user:
            user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
            if user.failed_login_attempts >= 5:
                user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                user.failed_login_attempts = 0
            db.session.commit()
        flash(translate('auth.flash.invalid_credentials'), 'danger')
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(offline_mode_enabled=offline_enabled),
        )

    user.failed_login_attempts = 0
    user.failed_login_until = None
    db.session.commit()

    if not user.is_active:
        flash(translate('auth.flash.account_not_activated'), 'warning')
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(offline_mode_enabled=offline_enabled),
        )

    if not getattr(user, 'is_admin', False):
        flash(translate('auth.recover.admin_only_error'), 'danger')
        return render_template(
            'auth/recover.html',
            **_auth_template_kwargs(offline_mode_enabled=offline_enabled),
        )

    if user.totp_enabled and user.totp_secret:
        _set_pending_2fa_login(user.id, remember=remember, next_page=url_for('auth.recover'), recover=True)
        flash(translate('auth.flash.enter_2fa_code'), 'info')
        return redirect(url_for('auth.login_2fa'))

    return _finalize_portal_login(user, remember=remember, next_page=url_for('auth.recover'))


@auth_bp.route('/recover/disable', methods=['POST'])
@login_required
def recover_disable():
    """Beendet den Offline-Modus (nur Administratoren)."""
    if not getattr(current_user, 'is_admin', False) or session.get('user_scope') == 'assessment':
        flash(translate('auth.recover.admin_only_error'), 'danger')
        return redirect(url_for('auth.recover'))

    from app.utils.offline_mode import disable_offline_mode
    disable_offline_mode()
    flash(translate('auth.recover.lockdown_ended'), 'success')
    return redirect(url_for('dashboard.index'))


@auth_bp.route('/google/login')
@limiter.limit("20 per 15 minutes")
def google_login_start():
    """Startet Google-OAuth für Login (verknüpfte Accounts)."""
    from app.utils.google_login import google_login_ready, build_google_login_url
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))
    if not google_login_ready():
        flash(translate('auth.google.not_configured'), 'warning')
        return redirect(url_for('auth.login'))
    try:
        next_page = _sanitize_next_page(request.args.get('next'))
        if next_page:
            session['google_login_next'] = next_page
        return redirect(build_google_login_url(purpose='login'))
    except Exception as exc:
        flash(translate('auth.google.error', error=str(exc)), 'danger')
        return redirect(url_for('auth.login'))


@auth_bp.route('/google/register')
@limiter.limit("20 per 15 minutes")
def google_register_start():
    """Startet Google-OAuth für die Registrierung (Prefill + E-Mail verifiziert)."""
    from app.utils.google_login import google_login_ready, build_google_login_url
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))
    if not google_login_ready():
        flash(translate('auth.google.not_configured'), 'warning')
        return redirect(url_for('auth.register'))
    try:
        return redirect(build_google_login_url(purpose='register'))
    except Exception as exc:
        flash(translate('auth.google.error', error=str(exc)), 'danger')
        return redirect(url_for('auth.register'))


@auth_bp.route('/google/callback')
@limiter.limit("30 per 15 minutes")
def google_callback():
    """Einheitlicher Google-OAuth-Callback: Login, Register, Link, Postfach, YouTube."""
    state = request.args.get('state')
    code = request.args.get('code')
    err = request.args.get('error')

    # 1) Postfach-Wizard (Google)
    if (
        state
        and state == session.get('mailbox_oauth_state')
        and session.get('mailbox_oauth_provider') == 'google'
    ):
        return _google_callback_mailbox(code, state, err)

    # 2) YouTube Musik
    if state and state == session.get('youtube_oauth_state'):
        return _google_callback_youtube(code, state, err)

    # 2b) Cloud-Import Google Drive
    if state and state == session.get('cloud_import_google_oauth_state'):
        return _google_callback_cloud_import(code, state, err)

    # 2c) Kalender-Synchronisation (Google Calendar readonly)
    if state and state == session.get('calendar_google_oauth_state'):
        return _google_callback_calendar(code, state, err)

    # 3) Login / Registrierung / Account-Verknüpfung
    return _google_callback_auth(code, state, err)


def _google_callback_calendar(code, state, err):
    """Beendet Google-OAuth für die Kalender-Synchronisation."""
    from flask_login import current_user
    from app.utils.google_calendar_sync import handle_google_calendar_callback

    if not current_user.is_authenticated:
        flash(translate('calendar.import.google_oauth_error', error='login_required'), 'danger')
        return redirect(url_for('auth.login'))

    if err:
        msg = request.args.get('error_description') or err
        flash(translate('calendar.import.google_oauth_error', error=msg), 'danger')
        return redirect(url_for('calendar.import_calendar'))
    if not code:
        flash(translate('calendar.import.google_oauth_error', error='no_code'), 'danger')
        return redirect(url_for('calendar.import_calendar'))
    try:
        handle_google_calendar_callback(code, state)
        flash(translate('calendar.import.google_connected'), 'success')
    except Exception as e:
        flash(translate('calendar.import.google_oauth_error', error=str(e)), 'danger')
    return redirect(url_for('calendar.import_calendar'))


def _google_callback_cloud_import(code, state, err):
    """Beendet Google-OAuth für Cloud-Import (Drive readonly)."""
    from flask_login import current_user
    from app.utils.cloud_import.oauth import handle_google_drive_callback

    if not current_user.is_authenticated:
        flash(translate('settings.cloud_import.flash.google_oauth_error', error='login_required'), 'danger')
        return redirect(url_for('auth.login'))

    if err:
        msg = request.args.get('error_description') or err
        flash(translate('settings.cloud_import.flash.google_oauth_error', error=msg), 'danger')
        return redirect(url_for('settings.imports', source='google_drive'))
    if not code:
        flash(translate('settings.cloud_import.flash.google_oauth_error', error='no_code'), 'danger')
        return redirect(url_for('settings.imports', source='google_drive'))
    try:
        handle_google_drive_callback(code, state)
        flash(translate('settings.cloud_import.flash.google_connected'), 'success')
    except Exception as e:
        flash(translate('settings.cloud_import.flash.google_oauth_error', error=str(e)), 'danger')
    return redirect(url_for('settings.imports', source='google_drive'))


def _google_callback_mailbox(code, state, err):
    """Beendet Google-OAuth für den Postfach-Wizard (inkl. Popup)."""
    from app.utils.mailbox_oauth import (
        handle_oauth_callback,
        mailbox_oauth_popup_error_html,
        mailbox_oauth_popup_success_html,
    )

    if err:
        msg = request.args.get('error_description') or err
        if session.get('mailbox_oauth_popup'):
            return mailbox_oauth_popup_error_html(msg)
        flash(translate('settings.mailboxes.oauth_error', error=msg), 'danger')
        return redirect(url_for('settings.my_mailbox_new'))

    try:
        result = handle_oauth_callback('google', code, state)
    except Exception as e:
        if session.get('mailbox_oauth_popup'):
            return mailbox_oauth_popup_error_html(str(e))
        flash(translate('settings.mailboxes.oauth_error', error=str(e)), 'danger')
        return redirect(url_for('settings.my_mailbox_new'))

    if session.get('mailbox_oauth_popup'):
        return mailbox_oauth_popup_success_html(result)
    flash(translate('settings.mailboxes.oauth_connected'), 'success')
    return redirect(url_for('settings.my_mailbox_new'))


def _google_callback_youtube(code, state, err):
    """Beendet Google-OAuth für YouTube Music."""
    from app.utils.music_oauth import handle_youtube_callback

    if err:
        flash(translate('music.flash.oauth_error', provider='YouTube', error=err), 'danger')
        return redirect(url_for('music.index'))
    if not code:
        flash(translate('music.flash.no_auth_code'), 'danger')
        return redirect(url_for('music.index'))
    if not current_user.is_authenticated:
        flash(translate('auth.google.link_requires_login'), 'warning')
        return redirect(url_for('auth.login'))
    try:
        handle_youtube_callback(code, state)
        flash(translate('music.flash.youtube_connected'), 'success')
    except Exception as e:
        flash(translate('music.flash.connect_error', provider='YouTube', error=str(e)), 'danger')
    return redirect(url_for('music.index'))


def _google_callback_auth(code, state, err):
    """Beendet Google-OAuth für Login / Register / Link."""
    from app.utils.google_login import (
        exchange_google_login_code,
        ensure_gmail_mailbox_for_user,
        ensure_google_drive_connection_for_user,
        ensure_google_calendar_connection_for_user,
        store_google_register_prefill,
        clear_google_register_prefill,
        save_google_profile_picture,
    )

    if err:
        flash(translate('auth.google.error', error=request.args.get('error_description') or err), 'danger')
        if current_user.is_authenticated:
            return redirect(url_for('settings.security'))
        return redirect(url_for('auth.login'))

    try:
        result = exchange_google_login_code(code, state)
    except Exception as exc:
        flash(translate('auth.google.error', error=str(exc)), 'danger')
        if current_user.is_authenticated:
            return redirect(url_for('settings.security'))
        return redirect(url_for('auth.login'))

    purpose = result.get('purpose') or 'login'
    sub = result['sub']
    google_email = result.get('email') or ''

    if purpose == 'link':
        if not current_user.is_authenticated:
            flash(translate('auth.google.link_requires_login'), 'warning')
            return redirect(url_for('auth.login'))
        if current_user.is_guest:
            flash(translate('auth.google.link_guest_forbidden'), 'danger')
            return redirect(url_for('settings.security'))

        other = User.query.filter(User.google_sub == sub, User.id != current_user.id).first()
        if other:
            flash(translate('auth.google.already_linked_other'), 'danger')
            return redirect(url_for('settings.security'))

        current_user.google_sub = sub
        current_user.google_email = google_email or None
        current_user.google_linked_at = datetime.utcnow()
        try:
            # Nur übernehmen, wenn der User noch kein eigenes Profilbild hat
            picture_url = (result.get('picture') or '').strip()
            if picture_url and not current_user.profile_picture:
                save_google_profile_picture(current_user, picture_url)
            ensure_gmail_mailbox_for_user(current_user, result)
            ensure_google_drive_connection_for_user(current_user, result)
            ensure_google_calendar_connection_for_user(current_user, result)
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            flash(translate('auth.google.error', error=str(exc)), 'danger')
            return redirect(url_for('settings.security'))
        flash(translate('auth.google.link_success'), 'success')
        return redirect(url_for('settings.security'))

    if purpose == 'register':
        existing_by_sub = User.query.filter_by(google_sub=sub).first()
        if existing_by_sub:
            flash(translate('auth.google.already_registered'), 'info')
            return redirect(url_for('auth.login'))
        if google_email:
            existing_by_email = User.query.filter_by(email=google_email).first()
            if existing_by_email:
                flash(translate('auth.google.email_exists_link_instead'), 'warning')
                return redirect(url_for('auth.login'))
        try:
            store_google_register_prefill(result)
        except Exception as exc:
            flash(translate('auth.google.error', error=str(exc)), 'danger')
            return redirect(url_for('auth.register'))
        flash(translate('auth.google.register_prefill_ready'), 'success')
        return redirect(url_for('auth.register'))

    # purpose == login
    user = User.query.filter_by(google_sub=sub).first()
    if not user:
        if google_email:
            existing_by_email = User.query.filter_by(email=google_email).first()
            if existing_by_email:
                flash(translate('auth.google.not_linked'), 'warning')
                return redirect(url_for('auth.login'))
        try:
            store_google_register_prefill(result)
            flash(translate('auth.google.register_via_login'), 'info')
            return redirect(url_for('auth.register'))
        except Exception:
            clear_google_register_prefill()
            flash(translate('auth.google.not_linked'), 'warning')
            return redirect(url_for('auth.login'))

    try:
        _validate_user_for_login(user)
    except ValueError as exc:
        flash(str(exc), 'warning')
        return redirect(url_for('auth.login'))

    try:
        ensure_gmail_mailbox_for_user(user, result)
        ensure_google_drive_connection_for_user(user, result)
        ensure_google_calendar_connection_for_user(user, result)
        if google_email:
            user.google_email = google_email
        db.session.commit()
    except Exception:
        db.session.rollback()

    user.failed_login_attempts = 0
    user.failed_login_until = None
    db.session.commit()

    next_page = _sanitize_next_page(session.pop('google_login_next', None))
    remember = False

    if user.totp_enabled and user.totp_secret:
        _set_pending_2fa_login(user.id, remember=remember, next_page=next_page)
        flash(translate('auth.flash.enter_2fa_code'), 'info')
        return redirect(url_for('auth.login_2fa'))

    return _finalize_portal_login(user, remember=remember, next_page=next_page)


@auth_bp.route('/login/2fa', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def login_2fa():
    """Zweiter Login-Schritt für 2FA."""
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))

    pending_user_id = _get_valid_pending_2fa_user_id()
    remember = bool(session.get('pending_2fa_remember', False))
    next_page = _sanitize_next_page(session.get('pending_2fa_next'))

    if not pending_user_id:
        flash(translate('auth.flash.enter_email_password'), 'warning')
        return redirect(url_for('auth.login'))

    user = User.query.get(pending_user_id)
    if not user or not user.totp_enabled or not user.totp_secret:
        _clear_pending_2fa_login()
        flash(translate('auth.flash.enter_email_password'), 'warning')
        return redirect(url_for('auth.login'))

    from app.models.passkey import UserPasskey
    has_passkeys = (
        UserPasskey.query.filter_by(user_id=user.id).count() > 0
    )

    if user.failed_login_until and datetime.utcnow() < user.failed_login_until:
        _clear_pending_2fa_login()
        remaining_seconds = int((user.failed_login_until - datetime.utcnow()).total_seconds())
        flash(translate('auth.flash.account_locked', seconds=remaining_seconds), 'danger')
        return redirect(url_for('auth.login'))

    if request.method == 'POST':
        totp_code = request.form.get('totp_code', '').strip()
        if not totp_code:
            flash(translate('auth.flash.enter_2fa_code'), 'danger')
            return render_template(
                'auth/login_2fa.html',
                **_login_2fa_template_context(user, has_passkeys),
            )

        # TOTP nur bei 6 Ziffern; sonst E-Mail-Recovery-Code (10 Zeichen)
        verified = False
        if totp_code.isdigit() and len(totp_code) == 6:
            verified = verify_totp(user.totp_secret, totp_code, user=user)
        if not verified:
            from app.utils.email_sender import (
                is_2fa_email_recovery_enabled,
                verify_and_consume_2fa_recovery_code,
            )
            if is_2fa_email_recovery_enabled():
                verified = verify_and_consume_2fa_recovery_code(user, totp_code)

        if not verified:
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= 5:
                user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                user.failed_login_attempts = 0
            db.session.commit()
            flash(translate('auth.flash.invalid_2fa_code'), 'danger')
            return render_template(
                'auth/login_2fa.html',
                **_login_2fa_template_context(user, has_passkeys),
            )

        # Erfolgreicher 2FA-Schritt
        _clear_pending_2fa_login()
        return _finalize_portal_login(user, remember=remember, next_page=next_page)

    return render_template(
        'auth/login_2fa.html',
        **_login_2fa_template_context(user, has_passkeys),
    )


@auth_bp.route('/login/2fa/recovery', methods=['POST'])
@limiter.limit("5 per 15 minutes")
def login_2fa_recovery():
    """Sendet einen 2FA-Wiederherstellungscode per E-Mail (5 Min. gültig)."""
    import time
    from app.utils.email_sender import (
        send_2fa_recovery_email,
        _mail_configured,
        is_2fa_email_recovery_enabled,
    )

    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))

    if not is_2fa_email_recovery_enabled():
        flash(translate('auth.flash.2fa_recovery_disabled'), 'warning')
        return redirect(url_for('auth.login_2fa'))

    pending_user_id = _get_valid_pending_2fa_user_id()
    if not pending_user_id:
        flash(translate('auth.flash.enter_email_password'), 'warning')
        return redirect(url_for('auth.login'))

    user = User.query.get(pending_user_id)
    if not user or not user.totp_enabled or user.is_guest:
        _clear_pending_2fa_login()
        flash(translate('auth.flash.enter_email_password'), 'warning')
        return redirect(url_for('auth.login'))

    if not _mail_configured():
        flash(translate('auth.flash.2fa_recovery_mail_not_configured'), 'danger')
        return redirect(url_for('auth.login_2fa'))

    last_sent = session.get('pending_2fa_recovery_sent_at')
    if last_sent and (time.time() - float(last_sent)) < 120:
        flash(translate('auth.flash.2fa_recovery_rate_limited'), 'warning')
        return redirect(url_for('auth.login_2fa'))

    if send_2fa_recovery_email(user):
        session['pending_2fa_recovery_sent_at'] = time.time()
        flash(translate('auth.flash.2fa_recovery_email_sent', email=user.email), 'success')
    else:
        flash(translate('auth.flash.2fa_recovery_email_failed'), 'danger')

    return redirect(url_for('auth.login_2fa'))


@auth_bp.route('/passkey/login/options', methods=['POST'])
@limiter.limit("20 per 15 minutes")
def passkey_login_options():
    """WebAuthn-Optionen für passwordlosen Passkey-Login."""
    from app.utils.webauthn_helper import WebAuthnError, build_login_options, passkeys_supported_for_request

    if not passkeys_supported_for_request():
        return jsonify({'success': False, 'error': translate('auth.passkey.https_required')}), 400

    try:
        options = build_login_options()
        return jsonify({'success': True, 'options': options})
    except WebAuthnError as exc:
        return jsonify({'success': False, 'error': str(exc)}), exc.status_code
    except Exception:
        logging.exception('Passkey login options failed')
        return jsonify({'success': False, 'error': translate('auth.passkey.login_failed')}), 500


@auth_bp.route('/passkey/login/verify', methods=['POST'])
@limiter.limit("20 per 15 minutes")
def passkey_login_verify():
    """Passkey-Login abschließen (passwordless)."""
    from app.utils.webauthn_helper import (
        WebAuthnError,
        apply_verification_result,
        passkeys_supported_for_request,
        verify_login,
    )

    if current_user.is_authenticated:
        return jsonify({'success': True, 'redirect': url_for('dashboard.index')})

    if not passkeys_supported_for_request():
        return jsonify({'success': False, 'error': translate('auth.passkey.https_required')}), 400

    data = request.get_json(silent=True) or {}
    credential = data.get('credential')
    if not credential:
        return jsonify({'success': False, 'error': translate('auth.passkey.invalid_response')}), 400

    try:
        passkey, verification = verify_login(credential)
        user = passkey.user
        _validate_user_for_login(user)

        user.failed_login_attempts = 0
        user.failed_login_until = None
        apply_verification_result(passkey, verification)
        db.session.commit()

        _clear_pending_2fa_login()
        response = _finalize_portal_login(user, remember=False, next_page=None)
        return jsonify({'success': True, 'redirect': response.location})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 403
    except WebAuthnError as exc:
        return jsonify({'success': False, 'error': str(exc)}), exc.status_code
    except Exception:
        logging.exception('Passkey login verify failed')
        db.session.rollback()
        return jsonify({'success': False, 'error': translate('auth.passkey.login_failed')}), 500


@auth_bp.route('/passkey/2fa/options', methods=['POST'])
@limiter.limit("20 per 15 minutes")
def passkey_2fa_options():
    """WebAuthn-Optionen als 2FA-Alternative."""
    from app.models.passkey import UserPasskey
    from app.utils.webauthn_helper import WebAuthnError, build_2fa_options, passkeys_supported_for_request

    pending_user_id = _get_valid_pending_2fa_user_id()
    if not pending_user_id:
        return jsonify({'success': False, 'error': translate('auth.flash.enter_email_password')}), 400

    if not passkeys_supported_for_request():
        return jsonify({'success': False, 'error': translate('auth.passkey.https_required')}), 400

    passkeys = UserPasskey.query.filter_by(user_id=pending_user_id).all()
    try:
        options = build_2fa_options(passkeys)
        return jsonify({'success': True, 'options': options})
    except WebAuthnError as exc:
        return jsonify({'success': False, 'error': str(exc)}), exc.status_code
    except Exception:
        logging.exception('Passkey 2FA options failed')
        return jsonify({'success': False, 'error': translate('auth.passkey.verify_failed')}), 500


@auth_bp.route('/passkey/2fa/verify', methods=['POST'])
@limiter.limit("20 per 15 minutes")
def passkey_2fa_verify():
    """Passkey als 2FA-Schritt abschließen."""
    from app.models.passkey import UserPasskey
    from app.utils.webauthn_helper import (
        WebAuthnError,
        apply_verification_result,
        passkeys_supported_for_request,
        verify_2fa,
    )

    pending_user_id = _get_valid_pending_2fa_user_id()
    remember = bool(session.get('pending_2fa_remember', False))
    next_page = _sanitize_next_page(session.get('pending_2fa_next'))

    if not pending_user_id:
        return jsonify({'success': False, 'error': translate('auth.flash.enter_email_password')}), 400

    user = User.query.get(pending_user_id)
    if not user or not user.totp_enabled:
        _clear_pending_2fa_login()
        return jsonify({'success': False, 'error': translate('auth.flash.enter_email_password')}), 400

    if not passkeys_supported_for_request():
        return jsonify({'success': False, 'error': translate('auth.passkey.https_required')}), 400

    data = request.get_json(silent=True) or {}
    credential = data.get('credential')
    if not credential:
        return jsonify({'success': False, 'error': translate('auth.passkey.invalid_response')}), 400

    passkeys = UserPasskey.query.filter_by(user_id=user.id).all()
    try:
        passkey, verification = verify_2fa(passkeys, credential)
        apply_verification_result(passkey, verification)
        user.failed_login_attempts = 0
        user.failed_login_until = None
        db.session.commit()

        _clear_pending_2fa_login()
        result = _finalize_portal_login(user, remember=remember, next_page=next_page)
        if hasattr(result, 'location'):
            return jsonify({'success': True, 'redirect': result.location})
        return jsonify({'success': True, 'redirect': url_for('dashboard.index')})
    except WebAuthnError as exc:
        user.failed_login_attempts += 1
        if user.failed_login_attempts >= 5:
            user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
            user.failed_login_attempts = 0
        db.session.commit()
        return jsonify({'success': False, 'error': str(exc)}), exc.status_code
    except Exception:
        logging.exception('Passkey 2FA verify failed')
        db.session.rollback()
        return jsonify({'success': False, 'error': translate('auth.passkey.verify_failed')}), 500


@auth_bp.route('/confirm-email', methods=['GET', 'POST'])
@login_required
@limiter.limit("10 per 15 minutes", methods=["POST"])
def confirm_email():
    """E-Mail-Bestätigung."""
    if current_user.is_email_confirmed:
        flash(translate('auth.flash.email_already_confirmed'), 'info')
        return redirect(url_for('dashboard.index'))
    
    if request.method == 'POST':
        confirmation_code = request.form.get('confirmation_code', '').strip()
        
        if not confirmation_code:
            flash(translate('auth.flash.enter_confirmation_code'), 'danger')
            return render_template('auth/confirm_email.html', color_gradient=get_color_gradient())
        
        from app.utils.email_sender import verify_confirmation_code
        fail_key = f'_confirm_email_fails_{int(current_user.id)}'

        if verify_confirmation_code(current_user, confirmation_code):
            session.pop(fail_key, None)
            flash(translate('auth.flash.email_confirmed_success'), 'success')
            return redirect(url_for('dashboard.index'))
        else:
            fails = int(session.get(fail_key) or 0) + 1
            session[fail_key] = fails
            if fails >= 5:
                current_user.confirmation_code = None
                current_user.confirmation_code_expires = None
                db.session.commit()
                session.pop(fail_key, None)
            flash(translate('auth.flash.invalid_confirmation_code'), 'danger')
            return render_template('auth/confirm_email.html', color_gradient=get_color_gradient())
    
    return render_template('auth/confirm_email.html', color_gradient=get_color_gradient())


@auth_bp.route('/resend-confirmation')
@login_required
@limiter.limit("3 per 15 minutes")
def resend_confirmation():
    """Bestätigungs-E-Mail erneut senden."""
    import time

    if current_user.is_email_confirmed:
        flash(translate('auth.flash.email_already_confirmed'), 'info')
        return redirect(url_for('dashboard.index'))

    if not current_user.is_active:
        flash(translate('auth.flash.account_not_activated'), 'warning')
        return redirect(url_for('auth.login'))

    last_sent = session.get('_confirm_resend_at')
    if last_sent and (time.time() - float(last_sent)) < 120:
        flash(translate('auth.flash.confirmation_email_failed'), 'warning')
        return redirect(url_for('auth.confirm_email'))
    
    from app.utils.email_sender import resend_confirmation_email
    
    if resend_confirmation_email(current_user):
        session['_confirm_resend_at'] = time.time()
        session.pop(f'_confirm_email_fails_{int(current_user.id)}', None)
        flash(translate('auth.flash.confirmation_email_resent'), 'success')
    else:
        flash(translate('auth.flash.confirmation_email_failed'), 'warning')
    
    return redirect(url_for('auth.confirm_email'))


@auth_bp.route('/admin/show-confirmation-codes')
@login_required
def show_confirmation_codes():
    """Legacy: Bestätigungscodes sind in der Benutzerverwaltung."""
    from app.utils.admin_cards import has_admin_card_access
    if not has_admin_card_access(current_user, 'admin_users'):
        flash(translate('auth.flash.admin_only'), 'danger')
        return redirect(url_for('dashboard.index'))
    return redirect(url_for('settings.admin_users') + '#confirmation-codes')


@auth_bp.route('/admin/test-email', methods=['POST'])
@login_required
def test_email():
    """Testet die E-Mail-Konfiguration (Admin only, POST-only — kein GET-Side-Effect)."""
    from app.utils.admin_cards import has_admin_card_access
    if not has_admin_card_access(current_user, 'admin_email'):
        flash(translate('auth.flash.admin_only'), 'danger')
        return redirect(url_for('dashboard.index'))
    
    from app.utils.email_sender import send_smtp_test_email
    from app.utils.main_mail_config import get_main_mail_config

    cfg = get_main_mail_config()
    mail_server = cfg.get('smtp_server')
    mail_username = cfg.get('smtp_username')
    mail_password = cfg.get('smtp_password')
    mail_port = cfg.get('smtp_port', 587)
    mail_use_tls = cfg.get('smtp_use_tls', True)

    config_info = {
        'MAIL_SERVER': mail_server,
        'MAIL_USERNAME': mail_username,
        'MAIL_PASSWORD': '***' if mail_password else None,
        'MAIL_PORT': mail_port,
        'MAIL_USE_TLS': mail_use_tls
    }

    try:
        send_smtp_test_email(current_user.email)
        
        flash(translate('auth.flash.test_email_sent'), 'success')
        return render_template('auth/email_test_result.html', 
                             success=True, 
                             config=config_info,
                             message=translate('auth.flash.test_email_success_message'))
        
    except Exception as e:
        flash(translate('auth.flash.test_email_error', error=str(e)), 'danger')
        return render_template('auth/email_test_result.html', 
                             success=False, 
                             config=config_info,
                             error=str(e))


@auth_bp.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    """Change password (required for admin-created users on first login)."""
    color_gradient = get_color_gradient()
    
    if request.method == 'POST':
        current_password = request.form.get('current_password', '')
        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')
        
        # Validierung
        if not current_password or not new_password or not confirm_password:
            flash(translate('auth.flash.fill_all_fields_password'), 'danger')
            return render_template('auth/change_password.html', must_change=current_user.must_change_password, color_gradient=color_gradient)
        
        # Prüfe aktuelles Passwort
        if not current_user.check_password(current_password):
            flash(translate('auth.flash.current_password_wrong'), 'danger')
            return render_template('auth/change_password.html', must_change=current_user.must_change_password, color_gradient=color_gradient)
        
        # Prüfe ob neues Passwort gleich dem aktuellen ist
        if current_user.check_password(new_password):
            flash(translate('auth.flash.password_must_differ'), 'danger')
            return render_template('auth/change_password.html', must_change=current_user.must_change_password, color_gradient=color_gradient)
        
        # Prüfe Passwort-Bestätigung
        if new_password != confirm_password:
            flash(translate('auth.flash.passwords_dont_match'), 'danger')
            return render_template('auth/change_password.html', must_change=current_user.must_change_password, color_gradient=color_gradient)
        
        # Prüfe Passwort-Policy (einheitlich mit Register)
        is_valid, error_msg = validate_password(
            new_password,
            user_inputs=[current_user.email.split('@')[0], current_user.first_name, current_user.last_name],
        )
        if not is_valid:
            flash(error_msg or translate('auth.flash.password_too_short'), 'danger')
            return render_template('auth/change_password.html', must_change=current_user.must_change_password, color_gradient=color_gradient)
        
        # Passwort ändern
        current_user.set_password(new_password)
        current_user.must_change_password = False
        from app.utils.session_manager import revoke_all_sessions
        revoke_all_sessions(current_user.id, exclude_current=True)
        db.session.commit()
        
        flash(translate('auth.flash.password_changed_success'), 'success')
        return redirect(url_for('dashboard.index'))
    
    return render_template('auth/change_password.html', must_change=current_user.must_change_password, color_gradient=color_gradient)


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit("5 per 15 minutes", methods=["POST"])
def forgot_password():
    """Passwort vergessen - E-Mail eingeben."""
    # Prüfe ob Setup nötig ist
    from app.blueprints.setup import is_setup_needed
    if is_setup_needed():
        return redirect(url_for('setup.setup'))
    
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))
    
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        
        if not email:
            flash(translate('auth.flash.enter_email'), 'danger')
            return render_template('auth/forgot_password.html', **_auth_template_kwargs())
        
        user = User.query.filter_by(email=email).first()
        if user and not user.is_guest:
            from app.utils.email_sender import send_password_reset_email
            send_password_reset_email(user)

        # Immer gleiche Antwort (keine User-Enumeration)
        flash(translate('auth.flash.password_reset_email_sent'), 'success')
        return render_template('auth/forgot_password.html', **_auth_template_kwargs())
    
    return render_template('auth/forgot_password.html', **_auth_template_kwargs())


@auth_bp.route('/reset-password', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def reset_password():
    """Passwort zurücksetzen mit Token."""
    # Prüfe ob Setup nötig ist
    from app.blueprints.setup import is_setup_needed
    if is_setup_needed():
        return redirect(url_for('setup.setup'))
    
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))
    
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        reset_code = request.form.get('reset_code', '').strip()
        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')
        
        # Validierung
        if not all([email, reset_code, new_password, confirm_password]):
            flash(translate('auth.flash.fill_all_fields'), 'danger')
            return render_template('auth/reset_password.html', email=email, reset_code=reset_code, **_auth_template_kwargs())
        
        # Finde User
        user = User.query.filter_by(email=email).first()
        if not user or user.is_guest:
            flash(translate('auth.flash.invalid_reset_code'), 'danger')
            return render_template('auth/reset_password.html', email=email, **_auth_template_kwargs())
        
        from app.utils.email_sender import (
            clear_password_reset_failure_counter,
            register_password_reset_failure,
            verify_password_reset_code,
        )
        if not verify_password_reset_code(user, reset_code):
            burned = register_password_reset_failure(user)
            if burned:
                flash(translate('auth.flash.invalid_reset_code'), 'danger')
            else:
                flash(translate('auth.flash.invalid_reset_code'), 'danger')
            return render_template('auth/reset_password.html', email=email, **_auth_template_kwargs())
        
        # Prüfe Passwort-Bestätigung
        if new_password != confirm_password:
            flash(translate('auth.flash.passwords_dont_match'), 'danger')
            return render_template(
                'auth/reset_password.html',
                email=email,
                reset_code=reset_code,
                **_auth_template_kwargs(),
            )
        
        # Prüfe Passwort-Policy (einheitlich mit Register)
        is_valid, error_msg = validate_password(
            new_password,
            user_inputs=[user.email.split('@')[0], user.first_name, user.last_name],
        )
        if not is_valid:
            flash(error_msg or translate('auth.flash.password_too_short'), 'danger')
            return render_template(
                'auth/reset_password.html',
                email=email,
                reset_code=reset_code,
                **_auth_template_kwargs(),
            )
        
        # Setze neues Passwort
        user.set_password(new_password)
        # Lösche Reset-Token
        user.password_reset_code = None
        user.password_reset_code_expires = None
        clear_password_reset_failure_counter(user)
        from app.utils.session_manager import revoke_all_sessions
        revoke_all_sessions(user.id, exclude_current=False)
        db.session.commit()
        
        flash(translate('auth.flash.password_reset_success'), 'success')
        return redirect(url_for('auth.login'))
    
    # GET: Zeige Formular (Token aus E-Mail-Link vorbefüllen)
    email = request.args.get('email', '')
    reset_code = request.args.get('token', '') or request.args.get('reset_code', '')
    return render_template(
        'auth/reset_password.html',
        email=email,
        reset_code=reset_code,
        **_auth_template_kwargs(),
    )


@auth_bp.route('/logout', methods=['POST'])
@login_required
def logout():
    """User logout (nur POST + CSRF — kein Logout per GET)."""
    session_id = session.get('session_id')
    if session_id:
        revoke_session_by_id(session_id)

    logout_user()
    rotate_session_on_login()
    flash(translate('auth.flash.logout_success'), 'success')
    return redirect(url_for('auth.login'))


@auth_bp.route('/cookie-consent', methods=['POST'])
@limiter.limit('60 per hour')
def cookie_consent_record():
    """Serverseitiger Nachweis von Cookie-Einwilligung / Widerruf (Kategorien)."""
    import secrets
    from datetime import timedelta
    from flask import make_response
    from app.models.cookie_consent import CookieConsentLog

    payload = request.get_json(silent=True) or {}
    try:
        version = int(payload.get('version') or 1)
    except (TypeError, ValueError):
        version = 1
    functional = bool(payload.get('functional'))
    analytics = bool(payload.get('analytics'))

    cookie_name = 'prismateams_consent_id'
    anon_id = (request.cookies.get(cookie_name) or '').strip()
    if not anon_id or len(anon_id) > 64:
        anon_id = secrets.token_urlsafe(24)

    user_id = current_user.id if current_user.is_authenticated else None
    row = CookieConsentLog(
        user_id=user_id,
        anon_id=anon_id,
        consent_version=version,
        necessary=True,
        functional=functional,
        analytics=analytics,
    )
    db.session.add(row)
    db.session.commit()

    resp = make_response(jsonify({
        'ok': True,
        'id': row.id,
        'anon_id': anon_id,
        'created_at': row.created_at.isoformat() + 'Z' if row.created_at else None,
    }))
    resp.set_cookie(
        cookie_name,
        anon_id,
        max_age=int(timedelta(days=400).total_seconds()),
        httponly=True,
        samesite='Lax',
        secure=bool(request.is_secure),
    )
    return resp


@auth_bp.route('/datenschutz')
def privacy():
    """Öffentliche Datenschutzerklärung."""
    from app.utils.legal_pages import get_legal_content
    return render_template(
        'auth/legal_page.html',
        page_title=translate('auth.legal.privacy_title'),
        page_heading=translate('auth.legal.privacy_heading'),
        content=get_legal_content('privacy'),
        **_auth_template_kwargs(),
    )


@auth_bp.route('/impressum')
def imprint():
    """Öffentliches Impressum."""
    from app.utils.legal_pages import get_legal_content
    return render_template(
        'auth/legal_page.html',
        page_title=translate('auth.legal.imprint_title'),
        page_heading=translate('auth.legal.imprint_heading'),
        content=get_legal_content('imprint'),
        **_auth_template_kwargs(),
    )


@auth_bp.route('/nutzungsbedingungen')
@auth_bp.route('/terms')
def terms():
    """Öffentliche Nutzungsbedingungen."""
    from app.utils.legal_pages import get_legal_content
    return render_template(
        'auth/legal_page.html',
        page_title=translate('auth.legal.terms_title'),
        page_heading=translate('auth.legal.terms_heading'),
        content=get_legal_content('terms'),
        **_auth_template_kwargs(),
    )




