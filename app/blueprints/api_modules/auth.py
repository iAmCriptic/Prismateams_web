from datetime import datetime, timedelta

from flask import current_app, jsonify, request, session as flask_session, url_for
from flask_login import current_user, login_user

from app import db
from app.models.api_token import ApiToken
from app.models.user import User
from app.utils.common import portal_now_naive
from app.utils.guest_accounts import parse_guest_login_email
from app.utils.session_manager import create_session, rotate_session_on_login
from app.utils.totp import verify_totp


def _user_payload(user):
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_admin": user.is_admin,
        "is_guest": user.is_guest,
        "profile_picture": url_for("settings.profile_picture", filename=user.profile_picture) if user.profile_picture else None,
        "accent_color": user.accent_color,
        "dark_mode": user.dark_mode,
        "totp_enabled": user.totp_enabled,
    }


def register_auth_routes(api_bp, require_api_auth, limiter):
    @api_bp.route("/auth/login", methods=["POST"])
    @limiter.limit("5 per 15 minutes")
    def api_login():
        try:
            data = request.get_json()
            if not data:
                return jsonify({"success": False, "error": "Keine Daten übermittelt"}), 400

            email = data.get("email", "").strip().lower()
            password = data.get("password", "")
            totp_code = data.get("totp_code", "").strip()
            remember = data.get("remember", False)
            return_token = data.get("return_token", False)

            if not email or not password:
                return jsonify({"success": False, "error": "E-Mail und Passwort sind erforderlich"}), 400

            guest_username = parse_guest_login_email(email)
            if guest_username:
                user = User.query.filter_by(guest_username=guest_username, is_guest=True).first()
            else:
                user = User.query.filter_by(email=email).first()

            if user and user.failed_login_until and datetime.utcnow() < user.failed_login_until:
                return jsonify({"success": False, "error": "Ungültige Zugangsdaten"}), 401

            if not user or not user.check_password(password):
                if user:
                    user.failed_login_attempts += 1
                    if user.failed_login_attempts >= 5:
                        user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                        user.failed_login_attempts = 0
                    db.session.commit()
                return jsonify({"success": False, "error": "Ungültige Zugangsdaten"}), 401

            user.failed_login_attempts = 0
            user.failed_login_until = None

            if user.is_guest and user.guest_expires_at and portal_now_naive() > user.guest_expires_at:
                if user.is_active:
                    user.is_active = False
                    db.session.commit()
                return jsonify({"success": False, "error": "Gast-Account ist abgelaufen"}), 401

            if not user.is_super_admin and user.account_active_until and portal_now_naive().date() > user.account_active_until:
                if user.is_active:
                    user.is_active = False
                    user.auto_deactivated_at = datetime.utcnow()
                    db.session.commit()
                return jsonify({"success": False, "error": "Account ist abgelaufen"}), 401

            if not user.is_active:
                return jsonify({"success": False, "error": "Account ist nicht aktiviert"}), 403

            if user.totp_enabled and user.totp_secret:
                if not totp_code:
                    return jsonify({
                        "success": False,
                        "requires_2fa": True,
                        "message": "2FA-Code erforderlich",
                        "error": "Bitte geben Sie den 2FA-Code ein",
                    }), 200
                if not verify_totp(user.totp_secret, totp_code, user=user):
                    user.failed_login_attempts += 1
                    if user.failed_login_attempts >= 5:
                        user.failed_login_until = datetime.utcnow() + timedelta(minutes=15)
                        user.failed_login_attempts = 0
                    db.session.commit()
                    return jsonify({"success": False, "requires_2fa": True, "error": "Ungültiger 2FA-Code"}), 401

            if not user.is_guest and not user.is_email_confirmed and not user.is_admin:
                return jsonify({
                    "success": False,
                    "requires_email_confirmation": True,
                    "error": "E-Mail-Bestätigung erforderlich",
                }), 403

            if user.must_change_password:
                return jsonify({
                    "success": False,
                    "requires_password_change": True,
                    "error": "Passwortänderung erforderlich",
                }), 403

            user.last_login = datetime.utcnow()
            db.session.commit()
            rotate_session_on_login()
            login_user(user, remember=remember)
            flask_session['user_scope'] = 'portal'

            if not return_token:
                create_session(user.id)

            response_data = {"success": True, "user": _user_payload(user)}
            if return_token:
                token, raw_token = ApiToken.create_token(
                    user_id=user.id, name="API Login", expires_in_days=30
                )
                response_data["token"] = raw_token
                response_data["token_prefix"] = token.token_prefix
                response_data["token_expires_at"] = token.expires_at.isoformat() if token.expires_at else None

            return jsonify(response_data), 200
        except Exception:
            return jsonify({"success": False, "error": "Interner Serverfehler"}), 500

    @api_bp.route("/auth/logout", methods=["POST"])
    def api_logout():
        from flask_login import logout_user
        from app.utils.session_manager import revoke_session_by_id, rotate_session_on_login

        if current_user.is_authenticated:
            session_id = flask_session.get("session_id")
            if session_id:
                revoke_session_by_id(session_id)
            logout_user()

        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.replace("Bearer ", "").strip()
            api_token = ApiToken.find_by_raw_token(token)
            if api_token:
                db.session.delete(api_token)
                db.session.commit()

        # Scope/Session-Reste (z. B. assessment) entfernen — verhindert Scope-Mixing
        rotate_session_on_login()

        return jsonify({"success": True, "message": "Erfolgreich abgemeldet"}), 200

    @api_bp.route("/auth/verify-token", methods=["POST"])
    def api_verify_token():
        try:
            data = request.get_json()
            if not data:
                return jsonify({"success": False, "error": "Keine Daten übermittelt"}), 400

            token = data.get("token", "").strip()
            if not token:
                return jsonify({"success": False, "error": "Token erforderlich"}), 400

            api_token = ApiToken.find_by_raw_token(token)
            if not api_token or api_token.is_expired() or api_token.name == '__desktop_sso_code__':
                return jsonify({"success": False, "error": "Ungültiger oder abgelaufener Token"}), 401

            user = api_token.user
            if not user or not user.is_active:
                return jsonify({"success": False, "error": "Benutzer ist nicht aktiv"}), 401

            api_token.mark_as_used()
            return jsonify({"success": True, "user": _user_payload(user)}), 200
        except Exception:
            current_app.logger.exception("API verify-token failed")
            return jsonify({"success": False, "error": "Interner Serverfehler"}), 500

    @api_bp.route("/auth/desktop-sso-code", methods=["POST"])
    @require_api_auth
    @limiter.limit("10 per 15 minutes")
    def api_desktop_sso_code():
        """Erstellt einen kurzlebigen (60s) Einmal-Code für /desktop-login."""
        if current_user.must_change_password:
            return jsonify({"success": False, "error": "Passwortänderung erforderlich"}), 403
        _, raw_code = ApiToken.create_token(
            user_id=current_user.id,
            name="__desktop_sso_code__",
            expires_in_seconds=60,
        )
        return jsonify({"success": True, "code": raw_code, "expires_in": 60}), 200

