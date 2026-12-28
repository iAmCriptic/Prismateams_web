"""Rspamd HTTP client, per-mailbox configuration, and spam/ham learning helpers."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from email.message import EmailMessage as MimeEmailMessage
from typing import Any, Optional

import requests

from app import db
from app.models.settings import SystemSettings
from app.utils.ai_providers import decrypt_ai_value, encrypt_ai_value

logger = logging.getLogger(__name__)

SETTING_RSPAMD_ENABLED = 'rspamd_enabled'
SETTING_RSPAMD_URL = 'rspamd_url'
SETTING_RSPAMD_WEB_URL = 'rspamd_web_url'
SETTING_RSPAMD_PASSWORD = 'rspamd_password_encrypted'
SETTING_RSPAMD_MAIN_MAILBOX = 'rspamd_main_mailbox_enabled'
SETTING_RSPAMD_AUTO_MOVE = 'rspamd_auto_move'
SETTING_RSPAMD_THRESHOLD = 'rspamd_spam_threshold'

_SPAM_ACTIONS = frozenset({'add header', 'rewrite subject', 'soft reject', 'reject'})


def _read_settings(keys: list[str]) -> dict[str, str]:
    try:
        rows = SystemSettings.query.filter(SystemSettings.key.in_(keys)).all()
        return {r.key: (r.value or '') for r in rows}
    except Exception:
        return {}


def _upsert_setting(key: str, value: str, description: str = '') -> None:
    row = SystemSettings.query.filter_by(key=key).first()
    if row:
        row.value = str(value)
    else:
        db.session.add(SystemSettings(key=key, value=str(value), description=description))


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in ('1', 'true', 'yes', 'on', 'j', 'ja')


def get_rspamd_config(include_secrets: bool = False) -> dict[str, Any]:
    """Return normalized Rspamd configuration from SystemSettings + env fallbacks."""
    raw = _read_settings([
        SETTING_RSPAMD_ENABLED,
        SETTING_RSPAMD_URL,
        SETTING_RSPAMD_WEB_URL,
        SETTING_RSPAMD_PASSWORD,
        SETTING_RSPAMD_MAIN_MAILBOX,
        SETTING_RSPAMD_AUTO_MOVE,
        SETTING_RSPAMD_THRESHOLD,
    ])
    env_enabled = _env_bool('RSPAMD_ENABLED', False)
    enabled_raw = raw.get(SETTING_RSPAMD_ENABLED)
    enabled = (enabled_raw.strip().lower() == 'true') if enabled_raw else env_enabled

    url = (raw.get(SETTING_RSPAMD_URL) or os.environ.get('RSPAMD_URL') or 'http://rspamd:11334').strip().rstrip('/')
    web_url = (raw.get(SETTING_RSPAMD_WEB_URL) or os.environ.get('RSPAMD_WEB_URL') or '/rspamd/').strip()
    if web_url and not web_url.endswith('/'):
        web_url += '/'

    main_raw = raw.get(SETTING_RSPAMD_MAIN_MAILBOX)
    main_enabled = (main_raw.strip().lower() == 'true') if main_raw else True

    auto_raw = raw.get(SETTING_RSPAMD_AUTO_MOVE)
    auto_move = (auto_raw.strip().lower() == 'true') if auto_raw else True

    try:
        threshold = float(raw.get(SETTING_RSPAMD_THRESHOLD) or 6.0)
    except (TypeError, ValueError):
        threshold = 6.0

    enc_pw = raw.get(SETTING_RSPAMD_PASSWORD, '')
    plain_pw = decrypt_ai_value(enc_pw) if enc_pw else ''
    if not plain_pw:
        plain_pw = (os.environ.get('RSPAMD_PASSWORD') or '').strip()

    cfg: dict[str, Any] = {
        'enabled': enabled,
        'url': url,
        'web_url': web_url,
        'main_mailbox_enabled': main_enabled,
        'auto_move': auto_move,
        'threshold': threshold,
        'password_set': bool(plain_pw),
    }
    if include_secrets:
        cfg['password'] = plain_pw
    return cfg


def save_rspamd_config_from_form(form) -> None:
    """Persist Rspamd settings from admin settings form."""
    enabled = form.get('rspamd_enabled') == 'on'
    main_enabled = form.get('rspamd_main_mailbox_enabled') == 'on'
    auto_move = form.get('rspamd_auto_move') == 'on'
    url = (form.get('rspamd_url') or 'http://rspamd:11334').strip().rstrip('/')
    web_url = (form.get('rspamd_web_url') or '/rspamd/').strip()
    if web_url and not web_url.endswith('/'):
        web_url += '/'
    try:
        raw_threshold = str(form.get('rspamd_spam_threshold') or '6.0').strip().replace(',', '.')
        threshold = max(0.5, min(50.0, float(raw_threshold)))
    except (TypeError, ValueError):
        threshold = 6.0

    _upsert_setting(SETTING_RSPAMD_ENABLED, 'True' if enabled else 'False', 'Rspamd Spamfilter aktiviert')
    _upsert_setting(SETTING_RSPAMD_MAIN_MAILBOX, 'True' if main_enabled else 'False', 'Rspamd für Hauptpostfach aktiviert')
    _upsert_setting(SETTING_RSPAMD_AUTO_MOVE, 'True' if auto_move else 'False', 'Rspamd Spam automatisch verschieben')
    _upsert_setting(SETTING_RSPAMD_URL, url, 'Rspamd Controller/Worker URL')
    _upsert_setting(SETTING_RSPAMD_WEB_URL, web_url, 'Rspamd Web-UI URL')
    _upsert_setting(SETTING_RSPAMD_THRESHOLD, str(threshold), 'Rspamd Spam-Schwellenwert')

    new_pw = (form.get('rspamd_password') or '').strip()
    if new_pw:
        _upsert_setting(SETTING_RSPAMD_PASSWORD, encrypt_ai_value(new_pw), 'Rspamd Controller-Passwort (verschlüsselt)')


def is_rspamd_enabled_for_mailbox(mailbox=None) -> bool:
    """Return True when global Rspamd and the target mailbox's Rspamd toggle are enabled."""
    cfg = get_rspamd_config(include_secrets=False)
    if not cfg.get('enabled') or not cfg.get('url'):
        return False
    if mailbox is None:
        return bool(cfg.get('main_mailbox_enabled', True))
    if isinstance(mailbox, int):
        from app.models.email import Mailbox
        mailbox = db.session.get(Mailbox, mailbox)
        if mailbox is None:
            return False
    return bool(getattr(mailbox, 'rspamd_enabled', False))


def build_rfc2822_bytes(email_msg) -> bytes:
    """Construct a clean RFC-2822 byte payload from an EmailMessage DB row."""
    mime = MimeEmailMessage()
    mime['From'] = str(email_msg.sender or 'unknown@example.invalid')
    mime['To'] = str(email_msg.recipients or 'undisclosed-recipients:;')
    mime['Subject'] = str(email_msg.subject or '')
    if email_msg.message_id:
        mime['Message-ID'] = str(email_msg.message_id)
    if email_msg.body_text and email_msg.body_html:
        mime.set_content(str(email_msg.body_text))
        html_str = email_msg.body_html.decode('utf-8', errors='replace') if isinstance(email_msg.body_html, bytes) else str(email_msg.body_html)
        mime.add_alternative(html_str, subtype='html')
    elif email_msg.body_html:
        html_str = email_msg.body_html.decode('utf-8', errors='replace') if isinstance(email_msg.body_html, bytes) else str(email_msg.body_html)
        mime.set_content(html_str, subtype='html')
    else:
        mime.set_content(str(email_msg.body_text or ''))
    return mime.as_bytes()


def check_email_with_rspamd(
    email_msg,
    timeout: float = 3.0,
    raw_bytes: Optional[bytes] = None,
) -> dict[str, Any]:
    """Scan an EmailMessage with Rspamd /checkv2. Fail-open on network errors."""
    cfg = get_rspamd_config(include_secrets=True)
    if not cfg.get('enabled') or not cfg.get('url'):
        return {'ok': False, 'is_spam': False, 'error': 'Rspamd disabled'}

    headers: dict[str, str] = {'Content-Type': 'message/rfc822'}
    if cfg.get('password'):
        headers['Password'] = cfg['password']
        headers['Pass'] = cfg['password']

    payload = raw_bytes if raw_bytes is not None else build_rfc2822_bytes(email_msg)
    try:
        resp = requests.post(
            f"{cfg['url']}/checkv2",
            data=payload,
            headers=headers,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json() if resp.content else {}
    except Exception as exc:
        logger.warning('Rspamd checkv2 failed (fail-open): %s', exc)
        return {'ok': False, 'is_spam': False, 'error': str(exc)}

    score = float(data.get('score') or 0.0)
    required_score = float(data.get('required_score') or cfg.get('threshold') or 6.0)
    action = str(data.get('action') or 'no action').strip().lower()
    threshold = float(cfg.get('threshold') or required_score)
    is_spam = action in _SPAM_ACTIONS or score >= threshold
    return {
        'ok': True,
        'is_spam': is_spam,
        'score': score,
        'required_score': required_score,
        'action': action,
    }


def learn_rspamd(email_msg, is_spam: bool = True, timeout: float = 3.0) -> bool:
    """Teach Rspamd (/learnspam or /learnham) when user marks spam or ham."""
    cfg = get_rspamd_config(include_secrets=True)
    if not cfg.get('enabled') or not cfg.get('url'):
        return False
    endpoint = 'learnspam' if is_spam else 'learnham'
    headers: dict[str, str] = {'Content-Type': 'message/rfc822'}
    if cfg.get('password'):
        headers['Password'] = cfg['password']
    try:
        resp = requests.post(
            f"{cfg['url']}/{endpoint}",
            data=build_rfc2822_bytes(email_msg),
            headers=headers,
            timeout=timeout,
        )
        return resp.status_code < 400
    except Exception as exc:
        logger.debug('Rspamd %s failed: %s', endpoint, exc)
        return False


def probe_rspamd_connection(url: Optional[str] = None, password: Optional[str] = None, timeout: float = 3.0) -> tuple[bool, str]:
    """Check whether Rspamd HTTP worker responds to /ping."""
    cfg = get_rspamd_config(include_secrets=True)
    target = (url or cfg.get('url') or '').strip().rstrip('/')
    if not target:
        return False, 'Keine Rspamd-URL konfiguriert'
    headers: dict[str, str] = {}
    pw = password if password is not None else cfg.get('password', '')
    if pw:
        headers['Password'] = pw
    try:
        resp = requests.get(f'{target}/ping', headers=headers, timeout=timeout)
        if resp.status_code == 200 and 'pong' in (resp.text or '').lower():
            return True, 'Rspamd erreichbar (pong)'
        return False, f'Rspamd HTTP {resp.status_code}'
    except Exception as exc:
        return False, str(exc)


def autodiscover_rspamd(password: Optional[str] = None, timeout: float = 1.5) -> dict[str, Any]:
    """Probe common Docker and localhost Rspamd endpoints and return the first reachable one."""
    candidates: list[str] = []
    env_url = (os.environ.get('RSPAMD_URL') or '').strip().rstrip('/')
    if env_url:
        candidates.append(env_url)
    for url in (
        'http://rspamd:11334',
        'http://127.0.0.1:11334',
        'http://localhost:11334',
        'http://host.docker.internal:11334',
    ):
        if url not in candidates:
            candidates.append(url)

    env_web = (os.environ.get('RSPAMD_WEB_URL') or '/rspamd/').strip()
    if env_web and not env_web.endswith('/'):
        env_web += '/'

    for candidate in candidates:
        ok, msg = probe_rspamd_connection(url=candidate, password=password, timeout=timeout)
        if ok:
            return {
                'success': True,
                'url': candidate,
                'web_url': env_web or '/rspamd/',
                'message': f'{msg} ({candidate})',
            }

    return {
        'success': False,
        'url': '',
        'web_url': '',
        'message': 'Kein laufender Rspamd-Dienst gefunden (geprüft: ' + ', '.join(candidates) + ')',
    }


def mark_email_spam_state(email_msg, is_spam: bool = True, learn: bool = True) -> dict[str, Any]:
    """Learn spam/ham to Rspamd (if active) and move email to Spam or INBOX."""
    from app.blueprints.email.imap_client import imap_move_message
    from app.blueprints.email.mailbox import _find_email_folder
    from app.utils.ai_email_tools import find_spam_folder

    learned = False
    if learn and is_rspamd_enabled_for_mailbox(email_msg.mailbox):
        learned = learn_rspamd(email_msg, is_spam=is_spam)

    target_folder = find_spam_folder(email_msg.mailbox_id) if is_spam else 'INBOX'
    if not target_folder:
        return {'success': False, 'error': 'Kein Spam-Ordner im Postfach gefunden', 'learned': learned}

    if email_msg.folder != target_folder:
        if not _find_email_folder(target_folder, email_msg.mailbox_id):
            return {'success': False, 'error': f"Zielordner '{target_folder}' nicht gefunden", 'learned': learned}
        if email_msg.imap_uid:
            imap_res = imap_move_message(email_msg.imap_uid, email_msg.folder, target_folder, mailbox=email_msg.mailbox)
            if not imap_res.get('success'):
                return {
                    'success': False,
                    'error': f"IMAP-Verschiebung fehlgeschlagen: {imap_res.get('message')}",
                    'learned': learned,
                }
        email_msg.folder = target_folder
        email_msg.last_imap_sync = datetime.utcnow()
        db.session.commit()

    return {
        'success': True,
        'folder': target_folder,
        'email_id': email_msg.id,
        'learned': learned,
        'is_spam': is_spam,
    }


def scan_unscanned_emails_for_mailbox(
    mailbox_id: Optional[int] = None,
    folder_name: str = 'INBOX',
    limit: int = 100,
) -> dict[str, int]:
    """Scan existing unscanned emails in a folder when Rspamd is enabled for that mailbox."""
    if not is_rspamd_enabled_for_mailbox(mailbox_id):
        return {'scanned': 0, 'spam': 0, 'moved': 0}

    from app.models.email import EmailMessage

    cfg = get_rspamd_config(include_secrets=False)
    auto_move = bool(cfg.get('auto_move', True))

    query = EmailMessage.query.filter(
        EmailMessage.folder == folder_name,
        EmailMessage.is_deleted_imap.is_(False),
        EmailMessage.is_sent.is_(False),
        EmailMessage.rspamd_scanned.is_(False),
    )
    if mailbox_id is None:
        query = query.filter(EmailMessage.mailbox_id.is_(None))
    else:
        query = query.filter(EmailMessage.mailbox_id == mailbox_id)

    pending = query.order_by(EmailMessage.received_at.desc()).limit(limit).all()
    if not pending:
        return {'scanned': 0, 'spam': 0, 'moved': 0}

    scanned = 0
    spam = 0
    moved = 0
    for email_entry in pending:
        res = check_email_with_rspamd(email_entry)
        if not res.get('ok'):
            continue
        email_entry.rspamd_scanned = True
        scanned += 1
        if res.get('is_spam'):
            spam += 1
            if auto_move:
                move_res = mark_email_spam_state(email_entry, is_spam=True, learn=False)
                if move_res.get('success'):
                    moved += 1

    db.session.commit()
    return {'scanned': scanned, 'spam': spam, 'moved': moved}
