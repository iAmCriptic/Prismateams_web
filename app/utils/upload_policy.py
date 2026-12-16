"""Upload-Allowlist für das Dateien-Modul."""
from __future__ import annotations

from flask import current_app, has_app_context


# Fallback wenn Config fehlt — bewusst ohne HTML/SVG/JS/EXE
DEFAULT_ALLOWED_EXTENSIONS = frozenset({
    'txt', 'pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp',
    'mp4', 'webm', 'ogg', 'mp3', 'wav', 'mov',
    'md', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx',
    'odt', 'ods', 'odp', 'csv', 'rtf',
    'zip', 'rar', '7z',
})

# Öffentliche Raum-/Eventbuchung: nur typische Office-, PDF-, Bild-, Musik- & Videodateien
BOOKING_IMAGE_EXTENSIONS = frozenset({
    'png', 'jpg', 'jpeg', 'gif', 'webp',
})

BOOKING_ALLOWED_EXTENSIONS = frozenset({
    # PDF & Text
    'pdf', 'txt', 'rtf', 'csv', 'md',
    # Office
    'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'odt', 'ods', 'odp',
    # Bild
    'png', 'jpg', 'jpeg', 'gif', 'webp',
    # Musik / Audio
    'mp3', 'wav', 'ogg', 'm4a', 'flac', 'aac',
    # Video
    'mp4', 'webm', 'mov', 'm4v',
})


def is_allowed_booking_filename(filename: str | None, *, image_only: bool = False) -> bool:
    """True wenn Dateiname für öffentliche Buchungsformulare/-briefkästen erlaubt ist."""
    ext = upload_extension(filename)
    if not ext:
        return False
    allowed = BOOKING_IMAGE_EXTENSIONS if image_only else BOOKING_ALLOWED_EXTENSIONS
    return ext in allowed


# Sichere Obergrenze für öffentliche Umfrage-Uploads (ohne HTML/SVG/JS/EXE/Archive)
PUBLIC_SURVEY_ALLOWED_EXTENSIONS = BOOKING_ALLOWED_EXTENSIONS


def sanitize_survey_allowed_extensions(raw_allowed) -> set[str]:
    """Schneidet konfigurierte Umfrage-Endungen auf die sichere Public-Allowlist zu."""
    if not raw_allowed:
        return {'pdf', 'png', 'jpg', 'jpeg', 'doc', 'docx'}
    if isinstance(raw_allowed, str):
        requested = {part.strip().lower().lstrip('.') for part in raw_allowed.split(',') if part.strip()}
    else:
        requested = {str(part).strip().lower().lstrip('.') for part in raw_allowed if str(part).strip()}
    safe = requested & PUBLIC_SURVEY_ALLOWED_EXTENSIONS
    return safe or {'pdf', 'png', 'jpg', 'jpeg'}


_SPREADSHEET_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def sanitize_spreadsheet_cell(value) -> str:
    """Verhindert CSV-/Excel-Formel-Injektion (CWE-1236) durch führendes Apostroph."""
    if value is None:
        return ''
    text = str(value)
    if not text:
        return ''
    stripped = text.lstrip(' ')
    if text[0] in _SPREADSHEET_FORMULA_PREFIXES or (stripped and stripped[0] in _SPREADSHEET_FORMULA_PREFIXES):
        return "'" + text
    return text


def get_allowed_upload_extensions():
    """Erlaubte Dateiendungen aus Config (kleingeschrieben, ohne Punkt)."""
    raw = None
    if has_app_context():
        raw = current_app.config.get('ALLOWED_EXTENSIONS')
    if not raw:
        return set(DEFAULT_ALLOWED_EXTENSIONS)
    if isinstance(raw, str):
        return {part.strip().lower().lstrip('.') for part in raw.split(',') if part.strip()}
    return {str(part).strip().lower().lstrip('.') for part in raw if str(part).strip()}


def upload_extension(filename: str | None) -> str:
    """Dateiendung ohne Punkt, kleingeschrieben — leer wenn keine."""
    name = (filename or '').rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
    if '.' not in name:
        return ''
    return name.rsplit('.', 1)[-1].strip().lower()


def is_allowed_upload_filename(filename: str | None) -> bool:
    """True wenn Dateiname eine erlaubte Extension hat."""
    ext = upload_extension(filename)
    if not ext:
        return False
    return ext in get_allowed_upload_extensions()
