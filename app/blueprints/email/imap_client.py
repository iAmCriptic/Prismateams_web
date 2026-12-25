"""IMAP connection, folder naming, and mailbox mutations."""

from flask import (
    Response,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from uuid import uuid4
from app import db, mail
from app.blueprints.sse import emit_email_sync_status
from app.models.email import EmailAttachment, EmailFolder, EmailMessage, EmailPermission
from app.models.settings import SystemSettings
from app.utils.notifications import send_email_notification
from app.utils.access_control import check_module_access
from app.utils.i18n import translate
from flask_mail import Message
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import unquote
import imaplib
import email as email_module
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import smtplib
import threading
import time
import logging
import io
import hashlib
from markupsafe import Markup
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy import func, cast, Integer, or_
from sqlalchemy.orm import defer
import re

from app.utils.email_sender import get_logo_base64, get_logo_data, send_email_with_lock
from app.utils.lock_manager import (
    acquire_email_sync_lock,
    heartbeat_email_sync_lock,
    try_acquire_email_sync_leader,
)
from app.utils.common import format_datetime
from app.blueprints.email._bp import EMAIL_LIST_PER_PAGE, email_bp, logger


_MOJIBAKE_MARKERS = ('Ã', 'Â', 'â€', 'â‚¬', 'â€“', 'â€”', 'âœ', 'ðŸ', 'ï»¿')
_MOJIBAKE_SCORE_RE = re.compile(
    r'ðŸ[\x80-\xff\u0100-\u21ff]{2}|'
    r'Ã[\x80-\xbf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013-\u2026\u2030\u2039\u203a\u20ac\u2122]|'
    r'Â[\x80-\xbf]|'
    r'â[\x80-\xbf\u2013-\u2026\u20ac\u2122]|'
    r'ï»¿'
)
_MOJIBAKE_SEGMENT_RE = re.compile(r'[^\x00-\x7f]+(?:[\x20-\x7e]{0,2}[^\x00-\x7f]+)*')


def _mojibake_score(text: str) -> int:
    return len(_MOJIBAKE_SCORE_RE.findall(text))


def repair_mojibake(text):
    """Repair UTF-8 text that was mistakenly decoded as Windows-1252 / ISO-8859-1.

    Examples:
        'fyi ðŸ™‚' -> 'fyi 🙂'
        'PÃ¤dagogische' -> 'Pädagogische'
        'durchgefÃ¼hrt' -> 'durchgeführt'

    Strictly guarded: only replaces when re-encoding as cp1252/latin-1 produces
    valid UTF-8 with strictly fewer mojibake markers. Clean Unicode text is
    returned untouched.
    """
    if not text or not isinstance(text, str):
        return text
    if not any(marker in text for marker in _MOJIBAKE_MARKERS):
        return text

    orig_score = _mojibake_score(text)
    if orig_score == 0:
        return text

    for enc in ('cp1252', 'latin-1'):
        try:
            candidate = text.encode(enc).decode('utf-8')
            if candidate != text and _mojibake_score(candidate) < orig_score:
                return candidate
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue

    # Fallback für gemischte Texte (z. B. wenn ein einzelnes Byte via errors='ignore'
    # verloren ging oder neben Mojibake bereits echtes Unicode im Text steht):
    def _fix_segment(match):
        seg = match.group(0)
        seg_score = _mojibake_score(seg)
        if seg_score == 0:
            return seg
        for enc in ('cp1252', 'latin-1'):
            try:
                cand = seg.encode(enc).decode('utf-8')
                if cand != seg and _mojibake_score(cand) < seg_score:
                    return cand
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
        return seg

    repaired = _MOJIBAKE_SEGMENT_RE.sub(_fix_segment, text)
    if repaired != text and _mojibake_score(repaired) < orig_score:
        return repaired
    return text


_CHARSET_ALIASES = {
    'utf8': 'utf-8',
    'utf_8': 'utf-8',
    'unicode-1-1-utf-8': 'utf-8',
    'latin1': 'iso-8859-1',
    'latin-1': 'iso-8859-1',
    'win-1252': 'cp1252',
    'windows1252': 'cp1252',
    'windows-1252': 'cp1252',
    'iso-8859-1-windows-3.1-latin-1': 'cp1252',
}
_IGNORED_CHARSETS = {'', 'unknown', 'unknown-8bit', 'x-unknown', 'binary', 'none'}


def _normalize_charset(charset):
    if not charset:
        return None
    cleaned = str(charset).strip().strip('"\'').lower()
    if cleaned in _IGNORED_CHARSETS:
        return None
    return _CHARSET_ALIASES.get(cleaned, cleaned)


def decode_email_payload(part, payload) -> str:
    """Decode MIME text/plain or text/html payload respecting MIME charset & UTF-8.

    Priority:
    1. Declared MIME charset (part.get_content_charset()) — except us-ascii,
       where UTF-8 is tried first so 8-bit UTF-8 bytes in mislabeled parts survive.
    2. Strict UTF-8 (prevents chardet from misclassifying UTF-8 German/emoji text
       as Windows-1252 / ISO-8859-1).
    3. chardet detection (only when strict UTF-8 failed and confidence >= 0.6).
    4. cp1252, iso-8859-1 strict fallbacks.
    5. utf-8 with errors='replace' as final lossless fallback.
    """
    if not payload:
        return ''
    if isinstance(payload, str):
        return repair_mojibake(payload)

    declared = _normalize_charset(part.get_content_charset() if part is not None else None)

    candidates = []
    if declared and declared not in ('ascii', 'us-ascii', 'utf-8'):
        candidates.append(declared)
    elif declared == 'utf-8':
        candidates.append('utf-8')

    if 'utf-8' not in candidates:
        candidates.append('utf-8')

    # 1) Try declared charset (if non-ascii) and strict UTF-8 first
    for enc in candidates:
        try:
            decoded = payload.decode(enc)
            return repair_mojibake(decoded)
        except (UnicodeDecodeError, LookupError):
            continue

    # 2) Only if strict declared + strict UTF-8 failed, consult chardet
    try:
        import chardet
        detected = chardet.detect(payload) or {}
        det_enc = _normalize_charset(detected.get('encoding'))
        det_conf = float(detected.get('confidence') or 0.0)
        if det_enc and det_conf >= 0.6:
            try:
                decoded = payload.decode(det_enc)
                return repair_mojibake(decoded)
            except (UnicodeDecodeError, LookupError):
                pass
    except Exception:
        pass

    # 3) Common European single-byte fallbacks
    for fallback_enc in ('cp1252', 'iso-8859-1'):
        try:
            decoded = payload.decode(fallback_enc)
            return repair_mojibake(decoded)
        except (UnicodeDecodeError, LookupError):
            continue

    # 4) Final safe fallback
    return repair_mojibake(payload.decode('utf-8', errors='replace'))


def decode_header_field(field):
    """Decode email header field properly with multiple fallback strategies."""
    if not field:
        return ''
    
    try:
        from email.header import decode_header
        decoded_parts = decode_header(field)
        decoded_string = ''
        
        for part, encoding in decoded_parts:
            if isinstance(part, bytes):
                enc_candidates = []
                norm_enc = _normalize_charset(encoding)
                if norm_enc and norm_enc not in ('ascii', 'us-ascii'):
                    enc_candidates.append(norm_enc)
                for fb in ('utf-8', 'cp1252', 'iso-8859-1'):
                    if fb not in enc_candidates:
                        enc_candidates.append(fb)

                for enc in enc_candidates:
                    try:
                        decoded_string += part.decode(enc)
                        break
                    except (UnicodeDecodeError, LookupError):
                        continue
                else:
                    decoded_string += part.decode('utf-8', errors='replace')
            else:
                decoded_string += str(part)
        
        result = repair_mojibake(decoded_string.strip())
        if not result:
            return str(field) if field else ''
        return result
        
    except Exception as e:
        try:
            return str(field) if field else ''
        except:
            return 'Unknown'


def truncate_filename(filename, max_length=500):
    """
    Kürzt einen Dateinamen auf die maximale Länge, behält dabei die Dateiendung.
    
    Args:
        filename: Der zu kürzende Dateiname
        max_length: Maximale Länge (Standard: 500 Zeichen)
    
    Returns:
        Gekürzter Dateiname
    """
    if not filename or len(filename) <= max_length:
        return filename
    
    # Behalte Dateiendung und kürze den Namen
    if '.' in filename:
        name, ext = filename.rsplit('.', 1)
        max_name_length = max_length - len(ext) - 1  # -1 für den Punkt
        if max_name_length < 1:
            # Falls die Endung zu lang ist, kürze einfach den ganzen Namen
            return filename[:max_length]
        return name[:max_name_length] + '.' + ext
    else:
        return filename[:max_length]


_SAFE_MIME_RE = re.compile(r'^[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+$')


def sanitize_attachment_content_type(content_type) -> str:
    """Validate and normalize MIME type without parameters or CRLF injection."""
    if not content_type:
        return 'application/octet-stream'
    raw = str(content_type).replace('\r', '').replace('\n', '').split(';', 1)[0].strip().lower()
    if _SAFE_MIME_RE.match(raw):
        return raw
    return 'application/octet-stream'


def build_safe_attachment_disk_path(base_dir: str, filename: str) -> str:
    """Build a collision-free, traversal-safe path inside base_dir."""
    import os
    from werkzeug.utils import secure_filename

    os.makedirs(base_dir, exist_ok=True)
    safe_name = secure_filename(os.path.basename(str(filename or ''))) or 'attachment.bin'
    safe_name = truncate_filename(safe_name, max_length=180)
    unique_name = f"{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:12]}_{safe_name}"
    base_abs = os.path.abspath(base_dir)
    target = os.path.abspath(os.path.join(base_abs, unique_name))
    if not target.startswith(base_abs + os.sep):
        raise ValueError('Invalid attachment path')
    return target


def _is_placeholder_imap_config(imap_server, username, password):
    """Return True if IMAP config still contains example/placeholder values."""
    values = [str(v).strip().lower() for v in (imap_server, username, password) if v]
    if not values:
        return True

    placeholder_markers = (
        'example.com',
        'imap.example.com',
        'smtp.example.com',
        'your-',
        'your_',
        'changeme',
        'change-me',
    )
    return any(any(marker in value for marker in placeholder_markers) for value in values)


def _format_imap_error(exc):
    """IMAP-Fehler lesbar machen (oft bytes in Exception-Args)."""
    parts = []
    for arg in getattr(exc, 'args', ()) or ():
        if isinstance(arg, bytes):
            parts.append(arg.decode('utf-8', errors='replace'))
        elif arg is not None:
            parts.append(str(arg))
    if parts:
        return ' '.join(parts).strip()
    if isinstance(exc, bytes):
        return exc.decode('utf-8', errors='replace')
    return str(exc)


def _imap_error_is_transient(exc):
    """True bei temporären Provider-/Verbindungsfehlern (Retry sinnvoll)."""
    text = _format_imap_error(exc).upper()
    markers = (
        'TOO MANY',
        'CONNECTION',
        'TIMEOUT',
        'TIMED OUT',
        'TEMPORAR',
        'UNAVAILABLE',
        'TRY AGAIN',
        'RATE',
        'LIMIT',
        'BUSY',
        'EOF',
        'BROKEN PIPE',
        'RESET',
        'SSL',
    )
    return any(m in text for m in markers) or isinstance(
        exc, (TimeoutError, OSError, ConnectionError, imaplib.IMAP4.abort)
    )


def _open_imap_connection(timeout=20, mailbox=None):
    """
    Öffnet eine IMAP-Verbindung aus App-Config oder Mailbox-Credentials (ohne Ordner-Select).
    Raises bei Fehler.
    """
    import ssl
    from app.utils.multi_mailboxes import get_mailbox_imap_config

    cfg = get_mailbox_imap_config(mailbox)
    imap_server = cfg.get('server')
    imap_port = int(cfg.get('port') or 993)
    imap_use_ssl = cfg.get('use_ssl', True)
    username = cfg.get('user')
    password = cfg.get('password')
    auth_type = cfg.get('auth_type') or 'password'
    timeout = int(current_app.config.get('MAIL_TIMEOUT', timeout) or timeout)

    if not imap_server or not username:
        raise RuntimeError('IMAP-Konfiguration unvollständig')

    if auth_type != 'oauth' and not password:
        raise RuntimeError('IMAP-Konfiguration unvollständig')

    if auth_type != 'oauth' and _is_placeholder_imap_config(imap_server, username, password):
        raise RuntimeError('IMAP enthält Platzhalterwerte')

    if imap_use_ssl:
        ctx = ssl.create_default_context()
        conn = imaplib.IMAP4_SSL(imap_server, imap_port, ssl_context=ctx, timeout=timeout)
    else:
        conn = imaplib.IMAP4(imap_server, imap_port, timeout=timeout)
        conn.starttls(ssl_context=ssl.create_default_context())

    if auth_type == 'oauth' and mailbox is not None:
        from app.utils.mailbox_oauth import get_valid_access_token, imap_authenticate_xoauth2
        token = get_valid_access_token(mailbox)
        imap_authenticate_xoauth2(conn, username, token)
    else:
        conn.login(username, password)
    return conn, imap_server, imap_port


def probe_imap_connection(timeout=20, retries=3, wait_for_sync_seconds=8, mailbox=None):
    """
    Prüft IMAP Login + INBOX (für Einstellungs-Test).

    Versucht kurz, den Sync-Lock zu bekommen (weniger Parallel-Logins),
    retryt bei transienten Provider-Fehlern.

    Returns:
        (ok: bool, message: str, meta: dict)
    """
    last_error = None
    sync_was_busy = False

    def _do_probe():
        conn = None
        try:
            conn, server, port = _open_imap_connection(timeout=timeout, mailbox=mailbox)
            status, _ = conn.select('INBOX', readonly=True)
            if status != 'OK':
                status, _ = conn.select('"INBOX"', readonly=True)
            if status != 'OK':
                status, _ = conn.select('INBOX')
            if status != 'OK':
                return False, f"INBOX konnte nicht geöffnet werden (Status: {status})", {
                    'server': server, 'port': port,
                }
            return True, f"{server}:{port}", {'server': server, 'port': port}
        finally:
            _imap_logout(conn)

    def _run_attempts():
        nonlocal last_error
        attempts = max(1, int(retries))
        for attempt in range(attempts):
            try:
                ok, msg, meta = _do_probe()
                if ok and sync_was_busy:
                    meta = dict(meta or {})
                    meta['sync_was_busy'] = True
                return ok, msg, meta
            except Exception as e:
                last_error = e
                if attempt + 1 < attempts and _imap_error_is_transient(e):
                    time.sleep(1.2 * (attempt + 1))
                    continue
                hint = ''
                if sync_was_busy:
                    hint = ' (Sync parallel — ggf. Verbindungs-Limit des Providers)'
                return False, _format_imap_error(e) + hint, {}
        return False, _format_imap_error(last_error) if last_error else 'IMAP-Test fehlgeschlagen', {}

    # Warte auf freien Sync-Lock, halte ihn während des Probes
    deadline = time.time() + max(0, float(wait_for_sync_seconds))
    while True:
        with acquire_email_sync_lock(timeout=0) as acquired:
            if acquired:
                return _run_attempts()
            sync_was_busy = True

        if time.time() >= deadline:
            # Letzter Versuch ohne exklusiven Lock
            return _run_attempts()
        time.sleep(0.75)


def _imap_logout(mail_conn):
    """Schließt und loggt eine IMAP-Verbindung aus (best effort)."""
    if not mail_conn:
        return
    try:
        mail_conn.close()
    except Exception:
        pass
    try:
        mail_conn.logout()
    except Exception:
        pass


def _send_flask_message_via_smtp(msg, smtp_cfg: dict):
    """Sendet eine Flask-Mail Message über dynamische SMTP-Credentials (Multi-Postfach)."""
    import ssl as ssl_mod

    server = smtp_cfg.get('server')
    port = int(smtp_cfg.get('port') or 587)
    user = smtp_cfg.get('user')
    password = smtp_cfg.get('password')
    use_ssl = bool(smtp_cfg.get('use_ssl', False))
    use_tls = bool(smtp_cfg.get('use_tls', True)) and not use_ssl
    auth_type = smtp_cfg.get('auth_type') or 'password'
    mailbox_obj = smtp_cfg.get('mailbox')
    if not server or not user:
        raise RuntimeError('SMTP-Konfiguration des Postfachs unvollständig')
    if auth_type != 'oauth' and not password:
        raise RuntimeError('SMTP-Konfiguration des Postfachs unvollständig')

    # Flask-Mail 0.10: MIME aus Attachments bauen; CID+Dateien korrekt nesten
    from app.utils.email_sender import _build_outbound_mime
    mime = _build_outbound_mime(msg)

    recipients = list(msg.recipients or [])
    if msg.cc:
        recipients.extend(msg.cc)
    if msg.bcc:
        recipients.extend(msg.bcc)

    timeout = int(current_app.config.get('MAIL_TIMEOUT', 20) or 20)
    context = ssl_mod.create_default_context()

    def _login(smtp):
        if auth_type == 'oauth' and mailbox_obj is not None:
            from app.utils.mailbox_oauth import get_valid_access_token, smtp_authenticate_xoauth2
            token = get_valid_access_token(mailbox_obj)
            smtp_authenticate_xoauth2(smtp, user, token)
        else:
            smtp.login(user, password)

    if use_ssl:
        with smtplib.SMTP_SSL(server, port, timeout=timeout, context=context) as smtp:
            _login(smtp)
            smtp.send_message(mime, from_addr=user, to_addrs=recipients)
    else:
        with smtplib.SMTP(server, port, timeout=timeout) as smtp:
            if use_tls:
                smtp.starttls(context=context)
            _login(smtp)
            smtp.send_message(mime, from_addr=user, to_addrs=recipients)


def connect_imap(folder='INBOX', mailbox=None):
    """Connect to IMAP server with robust error handling.
    
    Args:
        folder: IMAP folder to select (default: 'INBOX')
        mailbox: optional Mailbox model (None = Hauptpostfach aus App-Config)
    
    Returns:
        IMAP connection object or None if connection failed
    """
    try:
        mail_conn, _, _ = _open_imap_connection(timeout=30, mailbox=mailbox)
        
        logging.debug(f"Selecting folder: {folder}")
        status, messages = mail_conn.select(folder)
        if status != 'OK':
            try:
                status, messages = mail_conn.select(f'"{folder}"')
            except Exception:
                pass
            if status != 'OK':
                logging.warning(f"Could not select folder '{folder}', status: {status}")
                mail_conn.select('INBOX')
        
        logging.debug("IMAP connection established successfully")
        return mail_conn
    except imaplib.IMAP4.error as e:
        error_msg = _format_imap_error(e).encode('ascii', errors='replace').decode('ascii')
        logging.error(f"IMAP authentication error: {error_msg}")
        return None
    except Exception as e:
        error_msg = _format_imap_error(e).encode('ascii', errors='replace').decode('ascii')
        logging.error(f"IMAP connection failed: {error_msg}")
        import traceback
        logging.error(f"Traceback: {traceback.format_exc()}")
        return None


def _encode_imap_utf7(text: str) -> str:
    """Encode a Unicode folder name to IMAP Modified UTF-7 (RFC 3501 Section 5.1.3)."""
    import base64

    if not text:
        return ''
    out = []
    non_ascii = []

    def _flush_non_ascii():
        if not non_ascii:
            return
        raw = ''.join(non_ascii).encode('utf-16-be')
        b64 = base64.b64encode(raw).decode('ascii').rstrip('=').replace('/', ',')
        out.append(f'&{b64}-')
        non_ascii.clear()

    for ch in text:
        code = ord(ch)
        if 0x20 <= code <= 0x7E:
            _flush_non_ascii()
            out.append('&-' if ch == '&' else ch)
        else:
            non_ascii.append(ch)
    _flush_non_ascii()
    return ''.join(out)


def _select_imap_folder(mail_conn, folder_name):
    """Select IMAP folder; returns (ok: bool, messages/error payload)."""
    candidates = [folder_name, f'"{folder_name}"']
    if folder_name and any(ord(c) > 0x7E for c in folder_name):
        utf7 = _encode_imap_utf7(folder_name)
        if utf7 and utf7 != folder_name:
            candidates.extend([utf7, f'"{utf7}"'])

    status = 'NO'
    messages = []
    for candidate in candidates:
        try:
            status, messages = mail_conn.select(candidate)
            if status == 'OK':
                return True, messages
        except UnicodeEncodeError:
            continue
        except Exception as exc:
            messages = [str(exc)]
    return False, messages


def is_sent_folder(folder_name):
    """
    Prüft, ob ein Ordner-Name ein Gesendet-Ordner ist.
    Unterstützt verschiedene IMAP-Server und deren Ordner-Namen.
    
    Args:
        folder_name: Der Name des IMAP-Ordners
        
    Returns:
        True wenn es sich um einen Gesendet-Ordner handelt, sonst False
    """
    if not folder_name:
        return False
    
    folder_name = folder_name.strip()
    
    # Liste aller möglichen Gesendet-Ordner-Namen verschiedener IMAP-Server
    sent_folder_names = [
        'Sent',                    # Standard
        'Sent Messages',           # Infomaniak, einige andere
        'Gesendet',                # Deutsche Variante
        'Gesendete Nachrichten',   # Infomaniak (deutsch)
        'Sent Items',              # Microsoft Outlook/Exchange
        'INBOX.Sent',              # Einige IMAP-Server (z.B. Dovecot)
        'INBOX/Sent',              # Alternative Struktur
        'INBOX\\Sent',             # Windows-Pfad-Struktur (selten)
        '[Gmail]/Sent Mail',
        '[Google Mail]/Sent Mail',
        '[Gmail]/Gesendet',
        '[Google Mail]/Gesendet',
    ]
    
    if folder_name in sent_folder_names:
        return True
    decoded = decode_imap_modutf7(strip_inbox_prefix(folder_name))
    leaf = decoded.replace('\\', '/').rsplit('/', 1)[-1].rsplit('.', 1)[-1].strip().lower()
    return leaf in (
        'sent', 'sent mail', 'sent messages', 'sent items',
        'gesendet', 'gesendete nachrichten', 'gesendete objekte', 'gesendete elemente',
        'éléments envoyés', 'elements envoyes', 'messages envoyés', 'messages envoyes',
    )


_SPECIAL_USE_FLAG_TO_ROLE = {
    '\\sent': 'Sent',
    '\\trash': 'Trash',
    '\\drafts': 'Drafts',
    '\\junk': 'Spam',
    '\\archive': 'Archive',
    '\\all': 'All Mail',
    '\\flagged': 'Starred',
    '\\important': 'Important',
}


def _extract_special_use_role(flags_str: str):
    """Extract RFC 6154 / XLIST special-use role from IMAP LIST flags, or None."""
    if not flags_str:
        return None
    for token in flags_str.lower().split():
        role = _SPECIAL_USE_FLAG_TO_ROLE.get(token.strip())
        if role:
            return role
    return None


# Gmail-Namespace-Root (nicht auswählbar) – Kinder wie [Gmail]/Trash müssen bleiben
_GMAIL_NAMESPACE_ROOTS = frozenset({
    '[Gmail]',
    '[Google Mail]',
    '&XfJT0ZAB-',  # historisch / lokalisierte Roots
    '&XfJSI-',
})

_GMAIL_LEAF_ROLES = {
    'trash': 'Trash',
    'bin': 'Trash',
    'papierkorb': 'Trash',
    'drafts': 'Drafts',
    'entwürfe': 'Drafts',
    'entwuerfe': 'Drafts',
    'spam': 'Spam',
    'junk': 'Spam',
    'sent': 'Sent',
    'sent mail': 'Sent',
    'gesendet': 'Sent',
    'archive': 'Archive',
    'archiv': 'Archive',
    'all mail': 'All Mail',
    'alle nachrichten': 'All Mail',
    'starred': 'Starred',
    'markiert': 'Starred',
    'important': 'Important',
    'wichtig': 'Important',
}


def decode_imap_modutf7(value: str) -> str:
    """IMAP Modified UTF-7 (z. B. Entw&APw-rfe → Entwürfe) dekodieren."""
    if not value or '&' not in value:
        return value or ''
    import base64
    import re

    def _repl(match):
        body = match.group(1)
        if body == '':
            return '&'
        raw = body.replace(',', '/')
        pad = '=' * (-len(raw) % 4)
        try:
            return base64.b64decode(raw + pad).decode('utf-16-be')
        except Exception:
            return match.group(0)

    try:
        return re.sub(r'&([^-]*)-', _repl, value)
    except Exception:
        return value


def _imap_folder_leaf(folder_name: str) -> str:
    leaf = (folder_name or '').replace('\\', '/').rsplit('/', 1)[-1].strip()
    return decode_imap_modutf7(leaf)


def gmail_folder_role(folder_name: str):
    """Mappt Gmail/Google-Mail-Sonderordner auf Rollen (Trash, Sent, …) oder None."""
    if not folder_name:
        return None
    name = folder_name.strip()
    if name in _GMAIL_NAMESPACE_ROOTS:
        return None
    lower = name.lower()
    if not (
        lower.startswith('[gmail]/')
        or lower.startswith('[google mail]/')
        or name.startswith('&')
    ):
        return None
    leaf = _imap_folder_leaf(name).lower()
    # Umlaute normalisieren
    leaf_ascii = (
        leaf.replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
    )
    return _GMAIL_LEAF_ROLES.get(leaf) or _GMAIL_LEAF_ROLES.get(leaf_ascii)


def strip_inbox_prefix(folder_name: str) -> str:
    """Strip leading 'INBOX.' / 'INBOX/' / 'INBOX\\' prefix if present."""
    name = (folder_name or '').strip()
    upper = name.upper()
    for sep in ('.', '/', '\\'):
        prefix = f'INBOX{sep}'
        if upper.startswith(prefix):
            return name[len(prefix):]
    return name


def is_standard_mail_folder(folder_name: str) -> bool:
    """Ob Ordner als Standardordner (nicht Custom) behandelt wird."""
    if not folder_name:
        return False
    name = folder_name.strip()
    if name.upper() == 'INBOX' or is_sent_folder(name):
        return True
    standard_names = (
        'Drafts', 'Entwürfe', 'Entwuerfe', 'Brouillons',
        'Trash', 'Deleted Messages', 'Deleted Items',
        'Papierkorb', 'Gelöschte Elemente', 'Gelöschte Objekte',
        'Gelöscht', 'Geloescht', 'Corbeille', 'Éléments supprimés', 'Elements supprimes',
        'Spam', 'Spamverdacht', 'Junk', 'Junk E-Mail', 'Junk-E-Mail', 'Junk Email',
        'Courrier indésirable', 'Courrier indesirable',
        'Archive', 'Archives', 'Archiv',
        'All Mail', 'Alle Nachrichten', 'Starred', 'Markiert', 'Important', 'Wichtig',
    )
    standard_lower = {s.lower() for s in standard_names}
    stripped = decode_imap_modutf7(strip_inbox_prefix(name))
    decoded_name = decode_imap_modutf7(name)
    if name in standard_names or stripped in standard_names or decoded_name in standard_names:
        return True
    if stripped.lower() in standard_lower or decoded_name.lower() in standard_lower:
        return True
    return gmail_folder_role(name) is not None


def is_gmail_namespace_root(folder_name: str) -> bool:
    return (folder_name or '').strip() in _GMAIL_NAMESPACE_ROOTS


def find_sent_folder(mail_conn):
    """Find the Sent folder name on IMAP server (auto-detect via SPECIAL-USE or name)."""
    try:
        status, folders = mail_conn.list()
        if status != 'OK':
            return None

        name_match = None
        for folder_info in folders:
            try:
                folder_name, _, is_noselect, special_use_role = _parse_imap_list_entry_with_flags(folder_info)
                if not folder_name or is_noselect:
                    continue
                if special_use_role == 'Sent':
                    return folder_name
                if name_match is None and is_sent_folder(folder_name):
                    name_match = folder_name
            except Exception:
                continue
        if name_match:
            return name_match
        
        # Fallback: Versuche 'Sent' direkt
        try:
            status, _ = mail_conn.select('Sent')
            if status == 'OK':
                return 'Sent'
        except:
            pass
        
        return None
    except Exception as e:
        logging.error(f"Error finding Sent folder: {e}")
        return None


def save_email_to_imap_sent(msg, mailbox=None):
    """Save sent email to IMAP Sent folder.
    
    Returns:
        tuple: (success: bool, folder_name: str|None) - Erfolg und Name des Gesendet-Ordners
    """
    try:
        try:
            mail_conn, _, _ = _open_imap_connection(timeout=30, mailbox=mailbox)
        except Exception as conn_error:
            logging.warning(f"IMAP nicht verfügbar zum Speichern der gesendeten E-Mail: {conn_error}")
            return False, None
        
        # Sent-Ordner finden
        sent_folder = find_sent_folder(mail_conn)
        if not sent_folder:
            logging.warning("Sent folder not found on IMAP server, cannot save email")
            try:
                mail_conn.close()
            except:
                pass
            try:
                mail_conn.logout()
            except:
                pass
            return False, None
        
        # E-Mail als RFC822-String konvertieren
        email_string = msg.as_string()
        email_bytes = email_string.encode('utf-8')
        
        # E-Mail im Sent-Ordner speichern
        try:
            mail_conn.select(sent_folder)
            result = mail_conn.append(sent_folder, None, None, email_bytes)
            
            if result[0] == 'OK':
                logging.info(f"Email saved to IMAP Sent folder '{sent_folder}'")
                try:
                    mail_conn.close()
                except:
                    pass
                try:
                    mail_conn.logout()
                except:
                    pass
                return True, sent_folder
            else:
                logging.warning(f"Failed to save email to IMAP Sent folder: {result}")
                try:
                    mail_conn.close()
                except:
                    pass
                try:
                    mail_conn.logout()
                except:
                    pass
                return False, sent_folder
        except Exception as e:
            logging.error(f"Error saving email to IMAP Sent folder: {e}")
            import traceback
            logging.error(f"Traceback: {traceback.format_exc()}")
            try:
                mail_conn.close()
            except:
                pass
            try:
                mail_conn.logout()
            except:
                pass
            return False, sent_folder
            
    except Exception as e:
        logging.error(f"Error connecting to IMAP to save sent email: {e}")
        import traceback
        logging.error(f"Traceback: {traceback.format_exc()}")
        return False, None


def sync_sent_message_to_mail_module(
    msg,
    *,
    subject,
    sender,
    recipients,
    body_text='',
    body_html='',
    message_id=None,
    sent_by_user_id=None,
    mailbox=None,
):
    """Spiegelt eine versendete E-Mail (z. B. aus Booking) in IMAP Sent und EmailMessage."""
    from datetime import datetime
    from app import db
    from app.models.email import EmailFolder, EmailMessage

    mailbox_id = mailbox.id if mailbox is not None else None
    sent_folder_name = 'Sent'

    try:
        _, imap_sent_folder = save_email_to_imap_sent(msg, mailbox=mailbox)
        if imap_sent_folder:
            sent_folder_name = imap_sent_folder
        else:
            existing_folders = EmailFolder.query.filter_by(
                folder_type='standard',
                mailbox_id=mailbox_id,
            ).all()
            for folder in existing_folders:
                if is_sent_folder(folder.name):
                    sent_folder_name = folder.name
                    break
    except Exception as imap_err:
        logging.warning(f"Sent mirror to IMAP failed (non-fatal): {imap_err}")

    mid = (message_id or getattr(msg, 'msgId', None) or '').strip() or None
    if mid:
        existing = EmailMessage.query.filter_by(message_id=mid).first()
        if existing:
            return existing

    if isinstance(sender, (tuple, list)) and len(sender) >= 2:
        sender_str = f"{sender[0]} <{sender[1]}>" if sender[0] else str(sender[1])
    else:
        sender_str = str(sender or '')

    if isinstance(recipients, (list, tuple)):
        recipients_str = ', '.join(str(r) for r in recipients if r)
    else:
        recipients_str = str(recipients or '')

    now_utc = datetime.utcnow()
    record = EmailMessage(
        message_id=mid,
        subject=(subject or '(No Subject)')[:500],
        sender=sender_str[:255] or 'Portal',
        recipients=recipients_str or 'Unknown',
        body_text=body_text or '',
        body_html=body_html or '',
        folder=sent_folder_name,
        is_sent=True,
        is_read=True,
        sent_by_user_id=sent_by_user_id,
        sent_at=now_utc,
        received_at=now_utc,
        has_attachments=bool(getattr(msg, 'attachments', None)),
        mailbox_id=mailbox_id,
    )
    try:
        db.session.add(record)
        db.session.commit()
        return record
    except Exception as db_err:
        db.session.rollback()
        logging.warning(f"Failed to persist sent EmailMessage in mail module: {db_err}")
        return None


def _parse_imap_list_entry_with_flags(folder_info):
    """
    Parse IMAP LIST/XLIST response entry including RFC 6154 SPECIAL-USE role.
    Supports both bytes/str lines and literal tuples:
      (\\HasNoChildren) "/" INBOX
      (\\HasNoChildren \\Sent) "/" "Sent Messages"
      (\\Noselect \\HasChildren) "." "[Gmail]"
      (b'(\\HasNoChildren) "." {12}', b'Folder Name')
    Returns (folder_name, separator, is_noselect, special_use_role) or (None, '/', False, None).
    """
    import re

    if isinstance(folder_info, tuple) and len(folder_info) >= 2:
        header = folder_info[0].decode('utf-8', errors='ignore') if isinstance(folder_info[0], bytes) else str(folder_info[0])
        literal = folder_info[1].decode('utf-8', errors='ignore') if isinstance(folder_info[1], bytes) else str(folder_info[1])
        flags_match = re.match(r'^\s*\((?P<flags>[^)]*)\)\s+("(?P<sep1>[^"]*)"|(?P<sep2>\S+))', header)
        flags_str = flags_match.group('flags') if flags_match else ''
        flags_lower = flags_str.lower()
        is_noselect = '\\noselect' in flags_lower or '\\nonexistent' in flags_lower
        special_use_role = _extract_special_use_role(flags_str)
        sep = '/'
        if flags_match:
            raw_sep = flags_match.group('sep1') if flags_match.group('sep1') is not None else (flags_match.group('sep2') or '/')
            if raw_sep and raw_sep.upper() != 'NIL':
                sep = raw_sep.strip() or '/'
        name = (literal or '').strip()
        if not name or name in ('/', '.'):
            return None, sep, is_noselect, special_use_role
        return name, sep, is_noselect, special_use_role

    if isinstance(folder_info, bytes):
        folder_str = folder_info.decode('utf-8', errors='ignore')
    else:
        folder_str = str(folder_info)

    match = re.match(
        r'''^\s*\((?P<flags>[^)]*)\)\s+("(?P<sep1>[^"]*)"|(?P<sep2>\S+))\s+("(?P<name1>.*)"|(?P<name2>\S+))\s*$''',
        folder_str,
    )
    if not match:
        folder_lower = folder_str.lower()
        is_noselect = '\\noselect' in folder_lower or '\\nonexistent' in folder_lower
        flags_m = re.match(r'^\s*\((?P<flags>[^)]*)\)', folder_str)
        special_use_role = _extract_special_use_role(flags_m.group('flags') if flags_m else '')
        parts = folder_str.split('"')
        if len(parts) >= 3:
            sep = (parts[1] or '/').strip() or '/'
            if sep.upper() == 'NIL':
                sep = '/'
            name = (parts[-2] or '').strip()
            if name and name not in ('/', '.'):
                return name, sep, is_noselect, special_use_role
        return None, '/', is_noselect, special_use_role

    flags_str = match.group('flags') or ''
    flags_lower = flags_str.lower()
    is_noselect = '\\noselect' in flags_lower or '\\nonexistent' in flags_lower
    special_use_role = _extract_special_use_role(flags_str)
    sep = match.group('sep1') if match.group('sep1') is not None else (match.group('sep2') or '/')
    if sep and sep.upper() == 'NIL':
        sep = '/'
    sep = (sep or '/').strip() or '/'
    name = match.group('name1') if match.group('name1') is not None else match.group('name2')
    name = (name or '').strip()
    if not name or name in ('/', '.'):
        return None, sep, is_noselect, special_use_role
    return name, sep, is_noselect, special_use_role


def _parse_imap_list_entry(folder_info):
    """
    Parse IMAP LIST response entry.
    Returns (folder_name, separator, is_noselect) or (None, '/', False) if unusable.
    """
    name, sep, is_noselect, _ = _parse_imap_list_entry_with_flags(folder_info)
    return name, sep, is_noselect


def _parse_imap_list_line(folder_info):
    """
    Parse IMAP LIST response line.
    Returns (folder_name, separator) or (None, '/') if unusable.
    """
    name, sep, _ = _parse_imap_list_entry(folder_info)
    return name, sep
def delete_email_from_imap(email_id, folder_name, mailbox=None):
    """Delete email from IMAP server."""
    # Validiere email_id
    if not email_id:
        return False, "Ungültige E-Mail-ID (leer oder None)"
    
    # Konvertiere zu String und prüfe, ob es eine gültige UID ist
    try:
        uid_str = str(email_id).strip()
        if not uid_str or uid_str == 'None' or uid_str == '':
            return False, "Ungültige E-Mail-ID (leer)"
        # Prüfe, ob es eine Zahl ist (UIDs sind normalerweise Zahlen)
        int(uid_str)
    except (ValueError, AttributeError):
        return False, f"Ungültige E-Mail-ID Format: {email_id}"
    
    mail_conn = connect_imap(mailbox=mailbox)
    if not mail_conn:
        return False, "IMAP-Verbindung fehlgeschlagen"
    
    try:
        status, messages = mail_conn.select(folder_name)
        if status != 'OK':
            mail_conn.logout()
            return False, f"Ordner '{folder_name}' konnte nicht geöffnet werden"
        
        # Versuche, die E-Mail als gelöscht zu markieren
        # Verwende UID STORE statt STORE, da wir mit UIDs arbeiten
        status, response = mail_conn.uid('STORE', uid_str, '+FLAGS', '\\Deleted')
        if status != 'OK':
            mail_conn.logout()
            error_msg = str(response) if response else "Unbekannter Fehler"
            return False, f"E-Mail konnte nicht als gelöscht markiert werden: {error_msg}"
        
        # Lösche die E-Mail endgültig
        status, response = mail_conn.expunge()
        if status != 'OK':
            mail_conn.logout()
            return False, f"E-Mail konnte nicht gelöscht werden: {response}"
        
        mail_conn.close()
        mail_conn.logout()
        return True, "E-Mail erfolgreich gelöscht"
        
    except Exception as e:
        try:
            mail_conn.logout()
        except:
            pass
        logging.error(f"IMAP delete failed: {str(e)}")
        return False, f"Lösch-Fehler: {str(e)}"


def move_email_in_imap(email_id, from_folder, to_folder, mailbox=None):
    """Move email between IMAP folders."""
    # Validiere email_id
    if not email_id:
        return False, "Ungültige E-Mail-ID (leer oder None)"
    
    # Konvertiere zu String und prüfe, ob es eine gültige UID ist
    try:
        uid_str = str(email_id).strip()
        if not uid_str or uid_str == 'None' or uid_str == '':
            return False, "Ungültige E-Mail-ID (leer)"
        # Prüfe, ob es eine Zahl ist (UIDs sind normalerweise Zahlen)
        int(uid_str)
    except (ValueError, AttributeError):
        return False, f"Ungültige E-Mail-ID Format: {email_id}"
    
    mail_conn = connect_imap(mailbox=mailbox)
    if not mail_conn:
        return False, "IMAP-Verbindung fehlgeschlagen"
    
    try:
        status, messages = mail_conn.select(from_folder)
        if status != 'OK':
            if from_folder != 'INBOX':
                status, messages = mail_conn.select('INBOX')
                if status != 'OK':
                    mail_conn.logout()
                    return False, f"Quellordner '{from_folder}' und INBOX konnten nicht geöffnet werden"
        
        # Verwende UID COPY statt COPY, da wir mit UIDs arbeiten
        status, response = mail_conn.uid('COPY', uid_str, to_folder)
        if status != 'OK':
            try:
                mail_conn.create(to_folder)
                status, response = mail_conn.uid('COPY', uid_str, to_folder)
                if status != 'OK':
                    mail_conn.logout()
                    return False, f"E-Mail konnte nicht nach '{to_folder}' kopiert werden (auch nach Ordner-Erstellung nicht)"
            except Exception as e:
                mail_conn.logout()
                return False, f"E-Mail konnte nicht nach '{to_folder}' kopiert werden: {str(e)}"
        
        # Verwende UID STORE statt STORE, da wir mit UIDs arbeiten
        status, response = mail_conn.uid('STORE', uid_str, '+FLAGS', '\\Deleted')
        if status != 'OK':
            mail_conn.logout()
            error_msg = str(response) if response else "Unbekannter Fehler"
            return False, f"E-Mail konnte nicht als gelöscht markiert werden: {error_msg}"
        
        status, response = mail_conn.expunge()
        if status != 'OK':
            mail_conn.logout()
            return False, f"E-Mail konnte nicht verschoben werden: {response}"
        
        mail_conn.close()
        mail_conn.logout()
        return True, f"E-Mail erfolgreich nach '{to_folder}' verschoben"
        
    except Exception as e:
        try:
            mail_conn.logout()
        except:
            pass
        logging.error(f"IMAP move failed: {str(e)}")
        return False, f"Verschieb-Fehler: {str(e)}"


# ---------------------------------------------------------------------------
# IMAP service operations (mail-manager Großupdate)
# Unified helpers that consolidate connect / select / execute / logout flows
# ---------------------------------------------------------------------------

SYSTEM_FOLDER_NAMES = {
    'INBOX', 'Sent', 'Sent Messages', 'Sent Items', 'Gesendet',
    'Gesendete Nachrichten', 'Drafts', 'Entwürfe',
    'Trash', 'Deleted Messages', 'Papierkorb',
    'Spam', 'Junk',
    'Archive', 'Archives', 'Archiv',
}

COLOR_DOT_CHOICES = {
    '': None,
    'none': None,
    'red': '$PrismaColorRed',
    'orange': '$PrismaColorOrange',
    'yellow': '$PrismaColorYellow',
    'green': '$PrismaColorGreen',
    'blue': '$PrismaColorBlue',
    'purple': '$PrismaColorPurple',
    'pink': '$PrismaColorPink',
    'gray': '$PrismaColorGray',
}


def _imap_error_payload(message, retryable=False, code=None):
    return {
        'success': False,
        'message': message,
        'retryable': retryable,
        'imap_status': code,
    }


def _imap_success_payload(message, extra=None):
    payload = {
        'success': True,
        'message': message,
        'imap_status': 'OK',
    }
    if extra:
        payload.update(extra)
    return payload


def _imap_select_folder(mail_conn, folder_name):
    """Select folder with fallback to quoted name. Returns (ok, status)."""
    try:
        status, _ = mail_conn.select(folder_name)
        if status == 'OK':
            return True, status
        try:
            status, _ = mail_conn.select(f'"{folder_name}"')
            if status == 'OK':
                return True, status
        except Exception:
            pass
        return False, status
    except Exception:
        return False, 'ERROR'


def _encode_imap_folder(name):
    """Encode folder path for IMAP LIST/CREATE/DELETE commands (IMAP UTF-7 simplified)."""
    # Our UI passes us UTF-8 strings; imaplib happily accepts them but quoting helps
    # with spaces or special characters.
    if name and (' ' in name or '/' in name or '.' in name):
        return f'"{name}"'
    return name


def imap_create_folder(folder_path, mailbox=None):
    """Create an IMAP folder (supports nested paths with '/' or server separator)."""
    if not folder_path or not folder_path.strip():
        return _imap_error_payload("Ordnerpfad darf nicht leer sein")

    folder_path = folder_path.strip()

    mail_conn = connect_imap(mailbox=mailbox)
    if not mail_conn:
        return _imap_error_payload("IMAP-Verbindung fehlgeschlagen", retryable=True)

    try:
        encoded = _encode_imap_folder(folder_path)
        status, response = mail_conn.create(encoded)
        if status != 'OK':
            text = ''
            try:
                text = b''.join([r for r in response if isinstance(r, bytes)]).decode('utf-8', errors='ignore')
            except Exception:
                text = str(response)
            if 'ALREADYEXISTS' in text.upper() or 'already' in text.lower():
                return _imap_success_payload(f"Ordner '{folder_path}' existiert bereits")
            return _imap_error_payload(f"Ordner konnte nicht erstellt werden: {text}", code=status)

        # Subscribe to folder so it shows in IMAP clients
        try:
            mail_conn.subscribe(encoded)
        except Exception:
            pass

        return _imap_success_payload(f"Ordner '{folder_path}' erstellt")
    except Exception as e:
        logging.error(f"imap_create_folder failed: {e}")
        return _imap_error_payload(f"Ordnererstellung fehlgeschlagen: {str(e)}", retryable=True)
    finally:
        try:
            mail_conn.logout()
        except Exception:
            pass


def imap_delete_folder(folder_path, mailbox=None):
    """Delete an IMAP folder (must be empty on most servers)."""
    if not folder_path or not folder_path.strip():
        return _imap_error_payload("Ordnerpfad darf nicht leer sein")
    folder_path = folder_path.strip()

    if folder_path in SYSTEM_FOLDER_NAMES:
        return _imap_error_payload("Systemordner können nicht gelöscht werden")

    mail_conn = connect_imap(mailbox=mailbox)
    if not mail_conn:
        return _imap_error_payload("IMAP-Verbindung fehlgeschlagen", retryable=True)

    try:
        encoded = _encode_imap_folder(folder_path)
        try:
            mail_conn.unsubscribe(encoded)
        except Exception:
            pass
        status, response = mail_conn.delete(encoded)
        if status != 'OK':
            text = ''
            try:
                text = b''.join([r for r in response if isinstance(r, bytes)]).decode('utf-8', errors='ignore')
            except Exception:
                text = str(response)
            return _imap_error_payload(f"Ordner konnte nicht gelöscht werden: {text}", code=status)
        return _imap_success_payload(f"Ordner '{folder_path}' gelöscht")
    except Exception as e:
        logging.error(f"imap_delete_folder failed: {e}")
        return _imap_error_payload(f"Ordnerlöschung fehlgeschlagen: {str(e)}", retryable=True)
    finally:
        try:
            mail_conn.logout()
        except Exception:
            pass


def imap_move_message(uid, from_folder, to_folder, mailbox=None):
    """Move a message (thin wrapper around move_email_in_imap returning structured payload)."""
    if not uid:
        return _imap_error_payload("Ungültige IMAP-UID")
    if not to_folder:
        return _imap_error_payload("Zielordner fehlt")
    ok, msg = move_email_in_imap(uid, from_folder or 'INBOX', to_folder, mailbox=mailbox)
    if ok:
        return _imap_success_payload(msg)
    retryable = 'Verbindung' in (msg or '')
    return _imap_error_payload(msg, retryable=retryable)


def imap_mark_seen(uid, folder, seen=True, mailbox=None):
    """Mark a message as seen/unseen on IMAP."""
    if not uid:
        return _imap_error_payload("Ungültige IMAP-UID")
    try:
        uid_str = str(uid).strip()
        int(uid_str)
    except (ValueError, AttributeError):
        return _imap_error_payload(f"Ungültige UID: {uid}")

    mail_conn = connect_imap(mailbox=mailbox)
    if not mail_conn:
        return _imap_error_payload("IMAP-Verbindung fehlgeschlagen", retryable=True)

    try:
        ok, status = _imap_select_folder(mail_conn, folder or 'INBOX')
        if not ok:
            return _imap_error_payload(f"Ordner '{folder}' konnte nicht geöffnet werden", code=status)
        flag_op = '+FLAGS' if seen else '-FLAGS'
        status, response = mail_conn.uid('STORE', uid_str, flag_op, '\\Seen')
        if status != 'OK':
            return _imap_error_payload(
                f"Gelesen-Status konnte nicht aktualisiert werden: {response}",
                code=status,
            )
        return _imap_success_payload("Gelesen-Status aktualisiert")
    except Exception as e:
        logging.error(f"imap_mark_seen failed: {e}")
        return _imap_error_payload(f"Gelesen-Status-Fehler: {str(e)}", retryable=True)
    finally:
        try:
            mail_conn.close()
        except Exception:
            pass
        try:
            mail_conn.logout()
        except Exception:
            pass


def imap_set_keyword(uid, folder, keyword, enabled=True, mailbox=None):
    """Add/remove a custom IMAP keyword. Returns success payload even when server
    rejects the keyword (treat as local-only) so the caller can fall back cleanly."""
    if not uid:
        return _imap_error_payload("Ungültige IMAP-UID")
    if not keyword:
        return _imap_error_payload("Kein Schlüsselwort angegeben")

    try:
        uid_str = str(uid).strip()
        int(uid_str)
    except (ValueError, AttributeError):
        return _imap_error_payload(f"Ungültige UID: {uid}")

    mail_conn = connect_imap(mailbox=mailbox)
    if not mail_conn:
        return _imap_error_payload("IMAP-Verbindung fehlgeschlagen", retryable=True)

    try:
        ok, status = _imap_select_folder(mail_conn, folder or 'INBOX')
        if not ok:
            return _imap_error_payload(f"Ordner '{folder}' konnte nicht geöffnet werden", code=status)
        flag_op = '+FLAGS' if enabled else '-FLAGS'
        status, response = mail_conn.uid('STORE', uid_str, flag_op, keyword)
        if status != 'OK':
            # Keyword unsupported: return soft payload so caller keeps local state only
            return {
                'success': True,
                'imap_status': status,
                'message': 'Server unterstützt Keyword nicht, lokal gespeichert',
                'keyword_supported': False,
            }
        return {
            'success': True,
            'imap_status': 'OK',
            'message': 'Keyword aktualisiert',
            'keyword_supported': True,
        }
    except Exception as e:
        logging.error(f"imap_set_keyword failed: {e}")
        return {
            'success': True,
            'imap_status': 'ERROR',
            'message': f'Keyword nicht unterstützt: {str(e)} – lokal gespeichert',
            'keyword_supported': False,
        }
    finally:
        try:
            mail_conn.close()
        except Exception:
            pass
        try:
            mail_conn.logout()
        except Exception:
            pass
