import os
from datetime import timedelta
from dotenv import load_dotenv

# About-Seite (Release / Build)
ABOUT_RELEASE_VERSION = 'V3.5.19'
ABOUT_BUILD_NUMBER = 'B3519.25122026.03'
WHATS_NEW_KEY = '3.5'

load_dotenv()

class Config:
    """Base configuration."""

    ABOUT_RELEASE_VERSION = ABOUT_RELEASE_VERSION
    ABOUT_BUILD_NUMBER = ABOUT_BUILD_NUMBER
    WHATS_NEW_KEY = WHATS_NEW_KEY

    # Kein Dev-Fallback hier (S14) — nur DevelopmentConfig/TestingConfig setzen Default.
    SECRET_KEY = os.environ.get('SECRET_KEY')
    
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URI') or 'sqlite:///teamportal.db'
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Pool pro Gunicorn-Worker (eigener Prozess). Default ≥ GUNICORN_THREADS (8):
    # pool_size+overflow ≥ Threads/Worker, sonst warten Request-Slots auf Connections (QA G07).
    # Small-VPS: DB_POOL_SIZE=5 bei --threads 4 (Installer --profile small).
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_recycle': 280,
        'pool_pre_ping': True,  # Prüft Verbindungen vor Verwendung, verhindert "Connection lost" Fehler
        'pool_timeout': 10,  # Reduziert von 20 auf 10 Sekunden für schnellere Fehlerbehandlung
        'pool_size': int(os.environ.get('DB_POOL_SIZE', '8')),
        'max_overflow': int(os.environ.get('DB_MAX_OVERFLOW', '4')),
        'connect_args': {
            'connect_timeout': 5,  # Reduziert von 10 auf 5 Sekunden für schnellere Timeouts
            'read_timeout': 30,  # Reduziert von 300 auf 30 Sekunden (ausreichend für normale Abfragen)
            'write_timeout': 30,  # Reduziert von 300 auf 30 Sekunden
            'charset': 'utf8mb4',  # Volle 4-Byte-UTF-8-Unterstützung (Emojis, Umlaute)
        }
    }
    
    # Session-Timeouts (S09): Idle + Absolut getrennt von Remember-Me
    # Ohne „Angemeldet bleiben“: Idle 12h, Absolut 7 Tage
    SESSION_INACTIVITY_HOURS = float(os.environ.get('SESSION_INACTIVITY_HOURS', '12'))
    SESSION_ABSOLUTE_DAYS = float(os.environ.get('SESSION_ABSOLUTE_DAYS', '7'))
    # Mit „Angemeldet bleiben“: längere Idle/Absolut-Fenster + Remember-Cookie
    REMEMBER_COOKIE_DAYS = int(os.environ.get('REMEMBER_COOKIE_DAYS', '30'))
    REMEMBER_SESSION_INACTIVITY_DAYS = float(
        os.environ.get('REMEMBER_SESSION_INACTIVITY_DAYS', '14')
    )
    REMEMBER_SESSION_ABSOLUTE_DAYS = float(
        os.environ.get('REMEMBER_SESSION_ABSOLUTE_DAYS', '30')
    )
    REMEMBER_COOKIE_DURATION = timedelta(days=REMEMBER_COOKIE_DAYS)
    # Flask permanent-Session-Cookie = Remember-Fenster (nicht-permanent = Browser-Session)
    PERMANENT_SESSION_LIFETIME = REMEMBER_COOKIE_DURATION
    # Default False für lokales HTTP; Staging/Prod überschreiben (siehe ProductionConfig).
    # Überall per .env überschreibbar: SESSION_COOKIE_SECURE=True
    SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'False').lower() == 'true'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    # Remember-Me (Flask-Login) — gleiche Härtung wie Session-Cookies
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = 'Lax'
    _remember_secure = os.environ.get('REMEMBER_COOKIE_SECURE')
    if _remember_secure is None or str(_remember_secure).strip() == '':
        REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    else:
        REMEMBER_COOKIE_SECURE = str(_remember_secure).strip().lower() == 'true'

    # Absichtliche /test/* Error-Seiten — nur Dev (oder explizit per Env)
    ENABLE_ERROR_TEST_ROUTES = False

    # App-Gzip (Flask-Compress). Production/Staging: Nginx/Apache übernehmen;
    # per ENABLE_APP_GZIP überschreibbar (z. B. Gunicorn ohne Reverse-Proxy).
    ENABLE_APP_GZIP = os.environ.get('ENABLE_APP_GZIP', 'False').lower() in (
        '1', 'true', 'yes', 'on',
    )

    # CSRF (Flask-WTF)
    WTF_CSRF_ENABLED = True
    # Gestohlene CSRF-Tokens nicht bis Session-Ende gültig lassen (Default 4h, per .env überschreibbar)
    WTF_CSRF_TIME_LIMIT = int(os.environ.get('WTF_CSRF_TIME_LIMIT', str(4 * 3600)))
    WTF_CSRF_HEADERS = ['X-CSRFToken', 'X-CSRF-Token']

    # Passwort-Policy (einheitlich für Register/Change/Reset/Setup/Assessment)
    PASSWORD_MIN_LENGTH = int(os.environ.get('PASSWORD_MIN_LENGTH', '12'))
    PASSWORD_REQUIRE_COMPLEXITY = os.environ.get(
        'PASSWORD_REQUIRE_COMPLEXITY', 'True'
    ).lower() in ('1', 'true', 'yes', 'on')

    # 2FA-E-Mail-Recovery: bewusst an (Produktfeature). Bei Postfach-Risiko abschalten.
    # Voraussetzung: MAIL_* konfiguriert — sonst Startup-Warnung und Recovery-UI meldet Fehler.
    TWO_FACTOR_EMAIL_RECOVERY_ENABLED = os.environ.get(
        'TWO_FACTOR_EMAIL_RECOVERY_ENABLED', 'True'
    ).lower() in ('1', 'true', 'yes', 'on')

    # WebDAV HTML-Directory-Browser (Info-Leak); Default aus, Opt-in per Env
    WEBDAV_DIR_BROWSER = os.environ.get('WEBDAV_DIR_BROWSER', 'False').lower() in (
        '1', 'true', 'yes', 'on',
    )

    # Portal-Nutzer mit module_assessment (ohne is_admin): Assessment-Rollen (kommagetrennt)
    ASSESSMENT_PORTAL_DEFAULT_ROLES = os.environ.get(
        'ASSESSMENT_PORTAL_DEFAULT_ROLES', 'Bewerter'
    )
    # Assessment-Sessions (kein Portal-user_sessions): Absolute- und Idle-Timeout
    ASSESSMENT_SESSION_MAX_HOURS = float(os.environ.get('ASSESSMENT_SESSION_MAX_HOURS', '12'))
    ASSESSMENT_SESSION_INACTIVITY_HOURS = float(
        os.environ.get('ASSESSMENT_SESSION_INACTIVITY_HOURS', '8')
    )

    # Socket.IO CORS: leer = same-origin (Host); '*' = offen; sonst Komma-Liste
    SOCKETIO_CORS_ORIGINS = (os.environ.get('SOCKETIO_CORS_ORIGINS') or '').strip()
    PUBLIC_BASE_URL = (os.environ.get('PUBLIC_BASE_URL') or '').strip().rstrip('/')
    
    MAIL_SERVER = os.environ.get('MAIL_SERVER')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', 587))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'True').lower() == 'true'
    MAIL_USE_SSL = os.environ.get('MAIL_USE_SSL', 'False').lower() == 'true'
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER') or os.environ.get('MAIL_USERNAME')
    MAIL_SENDER_NAME = os.environ.get('MAIL_SENDER_NAME', '')
    # Socket-Timeout für SMTP (vermeidet hängende Worker / Proxy-Timeouts)
    MAIL_TIMEOUT = int(os.environ.get('MAIL_TIMEOUT', 20))
    
    IMAP_SERVER = os.environ.get('IMAP_SERVER')
    IMAP_PORT = int(os.environ.get('IMAP_PORT', 993))
    IMAP_USE_SSL = os.environ.get('IMAP_USE_SSL', 'True').lower() == 'true'
    
    UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER', 'uploads')
    # Request-Deckel: Start-Default; wird nach DB-Sync aus Datei-Einstellungen gesetzt
    MAX_CONTENT_LENGTH = 100 * 1024 * 1024
    ALLOWED_EXTENSIONS = {
        'txt', 'pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp',
        'mp4', 'webm', 'ogg', 'mp3', 'wav', 'mov',
        'md', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx',
        'odt', 'ods', 'odp', 'csv', 'rtf',
        'zip', 'rar', '7z',
    }

    # Upload-Virenscanner (läuft ausschließlich beim Upload; optionaler ClamAV-Daemon via zINSTREAM)
    UPLOAD_SCANNER_ENABLED = os.environ.get('UPLOAD_SCANNER_ENABLED', 'True').lower() in (
        '1', 'true', 'yes', 'on',
    )
    CLAMAV_HOST = (os.environ.get('CLAMAV_HOST') or '').strip()
    CLAMAV_PORT = int(os.environ.get('CLAMAV_PORT', '3310'))
    CLAMAV_SOCKET = (os.environ.get('CLAMAV_SOCKET') or '').strip()
    CLAMAV_TIMEOUT = float(os.environ.get('CLAMAV_TIMEOUT', '15'))
    UPLOAD_SCANNER_FAIL_CLOSED = os.environ.get('UPLOAD_SCANNER_FAIL_CLOSED', 'False').lower() in (
        '1', 'true', 'yes', 'on',
    )
    
    APP_NAME = os.environ.get('APP_NAME', 'Prismateams')
    APP_LOGO = os.environ.get('APP_LOGO', 'static/img/logo.png')
    
    TIMEZONE = os.environ.get('TIMEZONE', 'Europe/Berlin')
    
    MAX_FILE_VERSIONS = 3
    
    VAPID_PRIVATE_KEY = os.environ.get('VAPID_PRIVATE_KEY')
    VAPID_PUBLIC_KEY = os.environ.get('VAPID_PUBLIC_KEY')
    VAPID_CLAIM_EMAIL = os.environ.get('VAPID_CLAIM_EMAIL') or os.environ.get('MAIL_DEFAULT_SENDER', 'admin@localhost')
    
    EMAIL_HTML_MAX_LENGTH = int(os.environ.get('EMAIL_HTML_MAX_LENGTH', 0))
    EMAIL_TEXT_MAX_LENGTH = int(os.environ.get('EMAIL_TEXT_MAX_LENGTH', 10000))
    EMAIL_HTML_STORAGE_TYPE = os.environ.get('EMAIL_HTML_STORAGE_TYPE', 'TEXT')
    
    # Euro-Office Document Server (API-kompatibel zu ONLYOFFICE Docs; ENV-Keys historisch)
    ONLYOFFICE_ENABLED = os.environ.get('ONLYOFFICE_ENABLED', 'False').lower() == 'true'
    _oo_ds_url = (os.environ.get('ONLYOFFICE_DOCUMENT_SERVER_URL') or '/eurooffice').strip()
    ONLYOFFICE_DOCUMENT_SERVER_URL = _oo_ds_url or '/eurooffice'
    ONLYOFFICE_SECRET_KEY = os.environ.get('ONLYOFFICE_SECRET_KEY', '')
    ONLYOFFICE_PUBLIC_URL = (os.environ.get('ONLYOFFICE_PUBLIC_URL') or '').strip()
    # Unsigned callbacks (JWT_ENABLED=false am Document Server):
    # None = auto (nur Dev/Test), True/False = explizit aus .env
    _oo_unsigned = os.environ.get('ONLYOFFICE_ALLOW_UNSIGNED_CALLBACKS')
    if _oo_unsigned is None or str(_oo_unsigned).strip() == '':
        ONLYOFFICE_ALLOW_UNSIGNED_CALLBACKS = None
    else:
        ONLYOFFICE_ALLOW_UNSIGNED_CALLBACKS = (
            str(_oo_unsigned).strip().lower() in ('1', 'true', 'yes', 'on')
        )

    CREDENTIAL_ENCRYPTION_KEY = (os.environ.get('CREDENTIAL_ENCRYPTION_KEY') or '').strip()
    MAILBOX_ENCRYPTION_KEY = (os.environ.get('MAILBOX_ENCRYPTION_KEY') or '').strip()
    # Eigenständiger Fernet-Key für TOTP-at-rest (Production fail-closed, kein SECRET_KEY-Fallback)
    TOTP_ENCRYPTION_KEY = (os.environ.get('TOTP_ENCRYPTION_KEY') or '').strip()
    
    EXCALIDRAW_ENABLED = os.environ.get('EXCALIDRAW_ENABLED', 'False').lower() == 'true'
    EXCALIDRAW_URL = os.environ.get('EXCALIDRAW_URL', '/excalidraw')
    EXCALIDRAW_ROOM_URL = os.environ.get('EXCALIDRAW_ROOM_URL', '/excalidraw-room')
    EXCALIDRAW_PUBLIC_URL = os.environ.get('EXCALIDRAW_PUBLIC_URL', '')

    # HyCanvas (Canvas-Modul)
    HYCANVAS_ENABLED = os.environ.get('HYCANVAS_ENABLED', 'True').lower() in ('1', 'true', 'yes', 'on')
    HYCANVAS_URL = (os.environ.get('HYCANVAS_URL') or '/hycanvas').strip().rstrip('/') or '/hycanvas'
    HYCANVAS_API_URL = (os.environ.get('HYCANVAS_API_URL') or 'http://hycanvas:8005').strip().rstrip('/')
    HYCANVAS_API_KEY = (os.environ.get('HYCANVAS_API_KEY') or '').strip()
    HYCANVAS_JWT_SECRET = (os.environ.get('HYCANVAS_JWT_SECRET') or '').strip()

    MEDIA_DOWNLOADER_RETENTION_HOURS = int(os.environ.get('MEDIA_DOWNLOADER_RETENTION_HOURS', '1'))
    MEDIA_DOWNLOADER_MAX_CONCURRENT = int(os.environ.get('MEDIA_DOWNLOADER_MAX_CONCURRENT', '2'))
    # Systemweite Cap (alle Nutzer); schützt kleine VPS vor parallelen FFmpeg-Prozessen
    MEDIA_DOWNLOADER_MAX_GLOBAL = int(os.environ.get('MEDIA_DOWNLOADER_MAX_GLOBAL', '2'))
    FFMPEG_PATH = os.environ.get('FFMPEG_PATH', '')

    MIROTALK_URL = (os.environ.get('MIROTALK_URL') or '').strip().rstrip('/')
    MIROTALK_API_URL = (os.environ.get('MIROTALK_API_URL') or MIROTALK_URL or '').strip().rstrip('/')
    MIROTALK_API_KEY = (os.environ.get('MIROTALK_API_KEY') or '').strip()
    MIROTALK_HOST_USER = (os.environ.get('MIROTALK_HOST_USER') or '').strip()
    MIROTALK_HOST_PASSWORD = (os.environ.get('MIROTALK_HOST_PASSWORD') or '').strip()
    _mirotalk_enabled = os.environ.get('MIROTALK_ENABLED')
    if _mirotalk_enabled is None or str(_mirotalk_enabled).strip() == '':
        MIROTALK_ENABLED = bool(MIROTALK_URL)
    else:
        MIROTALK_ENABLED = str(_mirotalk_enabled).strip().lower() in ('1', 'true', 'yes', 'on')

    FILE_CONVERTER_RETENTION_HOURS = int(os.environ.get('FILE_CONVERTER_RETENTION_HOURS', '24'))
    FILE_CONVERTER_MAX_CONCURRENT = int(os.environ.get('FILE_CONVERTER_MAX_CONCURRENT', '2'))
    # Systemweite Cap (alle Nutzer); Small-VPS: 1 LibreOffice gleichzeitig
    FILE_CONVERTER_MAX_GLOBAL = int(os.environ.get('FILE_CONVERTER_MAX_GLOBAL', '2'))
    LIBREOFFICE_PATH = os.environ.get('LIBREOFFICE_PATH', '')

    # Soft-deleted files/folders: hard-purge after N days (0 = disabled). Overridable in Admin → Datei-Einstellungen.
    FILES_TRASH_DAYS = int(os.environ.get('FILES_TRASH_DAYS', '30'))

    # IP/UA-bearing DB rows: purge after N days (0 = disabled). Overridable in Admin → System.
    SESSION_RECORD_RETENTION_DAYS = int(os.environ.get('SESSION_RECORD_RETENTION_DAYS', '30'))
    SHARE_ACCESS_LOG_RETENTION_DAYS = int(os.environ.get('SHARE_ACCESS_LOG_RETENTION_DAYS', '90'))

    # Static-Dateien: langes Browser-Caching (Templates hängen ?v=ABOUT_BUILD_NUMBER an).
    # Nginx sollte zusätzlich Cache-Control: public, immutable setzen (siehe docs/WARTUNG.md).
    SEND_FILE_MAX_AGE_DEFAULT = int(os.environ.get('SEND_FILE_MAX_AGE_DEFAULT', '31536000'))

    # YouTube-Proxy: parallele Streams begrenzen + Timeouts (siehe media_downloader)
    YOUTUBE_PROXY_MAX_CONCURRENT = int(os.environ.get('YOUTUBE_PROXY_MAX_CONCURRENT', '4'))

    # Redis für SocketIO Message Queue (optional, für Multi-Worker-Setups)
    REDIS_URL = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    REDIS_ENABLED = os.environ.get('REDIS_ENABLED', 'False').lower() == 'true'
    # Nur wenn True: bei REDIS_ENABLED=False trotzdem Redis anpingen und ggf. aktivieren.
    # Default False — vermeidet Startup-Timeouts und Alarm-Logs im Single-Worker-Dev.
    REDIS_AUTO_DETECT = os.environ.get('REDIS_AUTO_DETECT', 'False').lower() in (
        '1', 'true', 'yes', 'on',
    )
    # Optional: explizites Limiter-Backend (sonst Redis wenn REDIS_ENABLED, sonst Memory)
    RATELIMIT_STORAGE_URI = os.environ.get('RATELIMIT_STORAGE_URI', '').strip() or None
    # Production/Staging: Memory-Limiter nur mit explizitem Opt-in
    RATELIMIT_ALLOW_MEMORY = os.environ.get('RATELIMIT_ALLOW_MEMORY', 'False').lower() in (
        '1', 'true', 'yes', 'on',
    )
    # Kill-Switch (Flask-Limiter). QA/Dev: RATELIMIT_ENABLED=false
    RATELIMIT_ENABLED = os.environ.get('RATELIMIT_ENABLED', 'True').lower() in (
        '1', 'true', 'yes', 'on',
    )


class DevelopmentConfig(Config):
    """Development configuration."""
    DEBUG = True
    TESTING = False
    # Nur lokal: fester Fallback, wenn SECRET_KEY in .env fehlt (S14)
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'dev-secret-key-change-in-production'
    # Error-Testrouten (/test/404 …) standardmäßig an; abschalten: ENABLE_ERROR_TEST_ROUTES=False
    ENABLE_ERROR_TEST_ROUTES = os.environ.get('ENABLE_ERROR_TEST_ROUTES', 'True').lower() == 'true'
    # python app.py ohne Nginx: Antworten komprimieren (P05)
    ENABLE_APP_GZIP = os.environ.get('ENABLE_APP_GZIP', 'True').lower() in (
        '1', 'true', 'yes', 'on',
    )


class ProductionConfig(Config):
    """Production configuration."""
    DEBUG = False
    TESTING = False
    SECRET_KEY = os.environ.get('SECRET_KEY')  # Pflicht — Startup abortiert sonst
    # Default True (HTTPS). Ohne SSL muss .env SESSION_COOKIE_SECURE=False setzen,
    # sonst speichert der Browser Session-Cookies nicht und Login/Setup brechen.
    SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'True').lower() == 'true'
    # Remember-Me: Default wie Session; separat überschreibbar
    REMEMBER_COOKIE_SECURE = os.environ.get(
        'REMEMBER_COOKIE_SECURE',
        os.environ.get('SESSION_COOKIE_SECURE', 'True'),
    ).lower() == 'true'
    ENABLE_ERROR_TEST_ROUTES = os.environ.get('ENABLE_ERROR_TEST_ROUTES', 'False').lower() == 'true'
    ENABLE_APP_GZIP = os.environ.get('ENABLE_APP_GZIP', 'False').lower() in (
        '1', 'true', 'yes', 'on',
    )


class StagingConfig(ProductionConfig):
    """
    Staging: Production-Härte für Cookies/Secrets; kein Error-Test-Blueprint by default.

    Nutzung: FLASK_ENV=staging (nicht development auf öffentlichem Staging).
    """
    DEBUG = os.environ.get('DEBUG', 'False').lower() == 'true'


class TestingConfig(Config):
    """Testing configuration."""
    TESTING = True
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'test-secret-key-not-for-production'
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    SQLALCHEMY_ENGINE_OPTIONS = {}
    ENABLE_ERROR_TEST_ROUTES = False
    ENABLE_APP_GZIP = False
    RATELIMIT_ENABLED = False


config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'staging': StagingConfig,
    'testing': TestingConfig,
    'default': DevelopmentConfig
}


def get_formatted_sender():
    """Gibt den formatierten Absender zurück: 'Name <email@example.com>' oder nur 'email@example.com'."""
    try:
        from flask import has_app_context
        if has_app_context():
            from app.utils.main_mail_config import get_formatted_main_sender
            return get_formatted_main_sender()
    except Exception:
        pass

    sender_name = os.environ.get('MAIL_SENDER_NAME', '').strip()
    sender_email = os.environ.get('MAIL_DEFAULT_SENDER') or os.environ.get('MAIL_USERNAME')

    if not sender_email:
        return None

    if sender_name:
        return f"{sender_name} <{sender_email}>"
    else:
        return sender_email



