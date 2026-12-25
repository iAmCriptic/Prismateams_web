"""Core Flask config and base extensions."""


import logging
import os

from flask import Request, jsonify, request, redirect, url_for

from config import config

from app import csrf, db, login_manager, mail
from app.factory._util import configure_app_logging, is_insecure_secret_key as _is_insecure_secret_key
from app.utils.i18n import register_i18n


class _BackupAwareRequest(Request):
    """Erlaubt große .prismateams-Uploads beim Admin-/Setup-Backup-Import."""

    @property
    def max_content_length(self):
        if self.method == 'POST' and self.path in ('/settings/admin/backup', '/setup/import-backup'):
            return 10 * 1024 * 1024 * 1024
        return super().max_content_length


def configure_core(app, config_name, basedir):
    """Config, logging, CSRF, upload path, reverse-proxy."""
    app.request_class = _BackupAwareRequest
    # Gmail/IMAP-Ordner: Namen mit "/" und "&" (modUTF7) sicher in URLs
    from app.utils.imap_folder_url import ImapFolderConverter
    app.url_map.converters['imap_folder'] = ImapFolderConverter

    app.config.from_object(config[config_name])
    configure_app_logging(app, config_name)
    csrf.init_app(app)

    if config_name in ('production', 'staging') and _is_insecure_secret_key(app.config.get('SECRET_KEY')):
        raise RuntimeError(
            f"{config_name.capitalize()} requires a strong SECRET_KEY via environment variable SECRET_KEY."
        )

    if config_name in ('production', 'staging'):
        totp_key = (app.config.get('TOTP_ENCRYPTION_KEY') or '').strip()
        if not totp_key:
            raise RuntimeError(
                f"{config_name.capitalize()} requires TOTP_ENCRYPTION_KEY in .env "
                "(python scripts/generate_encryption_keys.py). "
                "Kein SECRET_KEY-Fallback für TOTP-at-rest."
            )
        try:
            from cryptography.fernet import Fernet
            Fernet(totp_key.encode('utf-8') if isinstance(totp_key, str) else totp_key)
        except Exception as exc:
            raise RuntimeError(
                f"{config_name.capitalize()}: TOTP_ENCRYPTION_KEY ist kein gültiger Fernet-Key. "
                "Erzeugen mit: python scripts/generate_encryption_keys.py"
            ) from exc

    if config_name == 'development' and _is_insecure_secret_key(app.config.get('SECRET_KEY')):
        logging.getLogger(__name__).warning(
            "Development nutzt den festen Dev-SECRET_KEY — nicht öffentlich betreiben. "
            "Eigenen SECRET_KEY in .env setzen."
        )

    if config_name in ('production', 'staging') and not app.config.get('SESSION_COOKIE_SECURE'):
        logging.getLogger(__name__).warning(
            "%s läuft mit SESSION_COOKIE_SECURE=False — Session-Cookies sind über HTTP lesbar. "
            "Produktion sollte HTTPS nutzen und SESSION_COOKIE_SECURE=True setzen "
            "(nur für bewusstes HTTP-Staging auf False lassen). Siehe docs/WARTUNG.md.",
            config_name.capitalize(),
        )
    if config_name in ('production', 'staging') and not app.config.get('REMEMBER_COOKIE_SECURE'):
        logging.getLogger(__name__).warning(
            "%s: REMEMBER_COOKIE_SECURE=False — Remember-Me-Cookies ohne Secure-Flag.",
            config_name.capitalize(),
        )

    if app.config.get('TWO_FACTOR_EMAIL_RECOVERY_ENABLED'):
        try:
            with app.app_context():
                from app.utils.main_mail_config import is_main_mail_configured
                mail_ok = is_main_mail_configured()
        except Exception:
            mail_ok = all([
                app.config.get('MAIL_SERVER'),
                app.config.get('MAIL_USERNAME'),
                app.config.get('MAIL_PASSWORD'),
            ])
        if not mail_ok:
            logging.getLogger(__name__).warning(
                "2FA-E-Mail-Recovery ist aktiv, aber das Hauptpostfach ist noch nicht "
                "konfiguriert — Wiederherstellungscodes können nicht zugestellt werden. "
                "Hauptpostfach im Setup/Admin-Bereich einrichten oder TWO_FACTOR_EMAIL_RECOVERY_ENABLED=false."
            )

    public_base = (app.config.get('PUBLIC_BASE_URL') or '').strip().lower()
    if (
        config_name in ('production', 'staging')
        and public_base.startswith('https://')
        and not app.config.get('SESSION_COOKIE_SECURE')
    ):
        logging.getLogger(__name__).warning(
            "PUBLIC_BASE_URL ist HTTPS, aber SESSION_COOKIE_SECURE=False — bitte auf True setzen."
        )

    if (
        config_name in ('production', 'staging')
        and app.config.get('ONLYOFFICE_ENABLED')
        and not (app.config.get('ONLYOFFICE_SECRET_KEY') or '').strip()
        and not app.config.get('ONLYOFFICE_ALLOW_UNSIGNED_CALLBACKS')
    ):
        logging.getLogger(__name__).warning(
            "Euro-Office is enabled without ONLYOFFICE_SECRET_KEY in %s. "
            "Callbacks will be rejected until the secret matches Document Server JWT_SECRET "
            "(or set ONLYOFFICE_ALLOW_UNSIGNED_CALLBACKS=true for JWT_ENABLED=false).",
            config_name,
        )

    if config_name in ('production', 'staging'):
        _placeholder_secrets = {
            'ONLYOFFICE_SECRET_KEY': 'changeme-onlyoffice-jwt',
            'HYCANVAS_JWT_SECRET': 'changeme-hycanvas-jwt',
            'MIROTALK_API_KEY': 'changeme-mirotalk-api',
            'MIROTALK_HOST_PASSWORD': 'changeme-mirotalk-pass',
        }
        for env_key, placeholder in _placeholder_secrets.items():
            val = (app.config.get(env_key) or '').strip()
            if val and val == placeholder:
                raise RuntimeError(
                    f"{config_name.capitalize()}: {env_key} uses an insecure default placeholder. "
                    "Set a unique secret in .env."
                )

    # Relative UPLOAD_FOLDER must resolve to project root, not app package
    # (Flask send_file joins relative paths with app.root_path = .../app).
    upload_folder = app.config.get('UPLOAD_FOLDER') or 'uploads'
    if not os.path.isabs(upload_folder):
        project_root = os.path.dirname(basedir)
        upload_folder = os.path.join(project_root, upload_folder)
    app.config['UPLOAD_FOLDER'] = os.path.abspath(upload_folder)
    
    # Reverse-Proxy-Support: X-Forwarded-For als echte IP verwenden
    proxy_count = int(os.getenv('PROXY_COUNT', '1'))
    if proxy_count > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_count, x_proto=proxy_count, x_host=proxy_count, x_prefix=proxy_count)

    init_response_compression(app)


def init_response_compression(app):
    """Gzip/Brotli for python app.py / Gunicorn without Nginx (P05)."""
    if not app.config.get('ENABLE_APP_GZIP'):
        return
    try:
        from flask_compress import Compress
    except ImportError:
        logging.getLogger(__name__).warning(
            "ENABLE_APP_GZIP ist an, aber flask-compress ist nicht installiert."
        )
        return
    app.config.setdefault(
        'COMPRESS_MIMETYPES',
        [
            'text/html',
            'text/plain',
            'text/css',
            'text/xml',
            'text/javascript',
            'application/javascript',
            'application/json',
            'application/xml',
            'image/svg+xml',
        ],
    )
    app.config.setdefault('COMPRESS_LEVEL', 5)
    app.config.setdefault('COMPRESS_MIN_SIZE', 256)
    app.config.setdefault('COMPRESS_STREAMS', False)
    app.config.setdefault('COMPRESS_ALGORITHM', ['br', 'gzip'])
    Compress(app)


def init_base_extensions(app):
    """DB, caches, login, mail, i18n, upload directories."""
    db.init_app(app)
    try:
        from app.utils.system_settings_cache import register_settings_cache_invalidation
        register_settings_cache_invalidation()
        from app.utils.module_roles_cache import register_module_roles_cache_invalidation
        register_module_roles_cache_invalidation()
        from app.utils.file_storage_limits import register_usage_cache_invalidation
        register_usage_cache_invalidation()
    except Exception:
        pass
    login_manager.init_app(app)
    mail.init_app(app)
    register_i18n(app)
    
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Bitte melden Sie sich an, um auf diese Seite zuzugreifen.'
    login_manager.login_message_category = 'info'
    
    @login_manager.unauthorized_handler
    def unauthorized():
        # WICHTIG: Socket.IO-Requests nicht blockieren
        if request.path.startswith('/socket.io/'):
            return None  # Erlaube Socket.IO-Requests, Authentifizierung wird im on_connect Handler geprüft
        
        if request.path.startswith('/api/') or request.path.startswith('/files/api/'):
            return jsonify({'error': 'Authentication required'}), 401
        from flask import redirect, url_for
        return redirect(url_for('auth.login'))
    from app.models.user import User
    from app.models.assessment import AssessmentUser
    
    @login_manager.user_loader
    def load_user(user_id):
        if isinstance(user_id, str) and user_id.startswith('ass:'):
            from app.utils.common import is_module_enabled
            if not is_module_enabled('module_assessment'):
                return None
            raw_id = user_id.split(':', 1)[1]
            if raw_id.isdigit():
                return AssessmentUser.query.get(int(raw_id))
            return None
        return User.query.get(int(user_id))

    upload_dirs = [
        app.config['UPLOAD_FOLDER'],
        os.path.join(app.config['UPLOAD_FOLDER'], 'files'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'chat'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'chat', 'avatars'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'manuals'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'profile_pics'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'inventory', 'product_images'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'inventory', 'product_documents'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'system'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'wiki'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'bookings'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'booking_forms'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'veranstaltungen'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'assessment'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'assessment', 'branding'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'media_downloader'),
        os.path.join(app.config['UPLOAD_FOLDER'], 'file_converter'),
    ]
    for directory in upload_dirs:
        os.makedirs(directory, exist_ok=True)
