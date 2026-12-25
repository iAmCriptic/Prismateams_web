"""AI-assisted routes for the Email module (trust check, max-20 spam scan, move to spam)."""

from __future__ import annotations

from flask import current_app, jsonify, request
from flask_login import current_user, login_required

from app import limiter
from app.blueprints.email._bp import email_bp
from app.blueprints.email.mailbox import check_email_permission, user_can_access_email_message
from app.models.email import EmailMessage
from app.utils.access_control import check_module_access
from app.utils.ai_email_tools import (
    find_spam_folder,
    get_email_batch_limit,
    is_email_ai_available,
    move_emails_to_folder_for_user,
    run_batch_spam_scan,
    run_single_email_trust_check,
)
from app.utils.i18n import translate


@email_bp.route('/ai/trust-check/<int:email_id>', methods=['POST'])
@login_required
@check_module_access('module_email')
@limiter.limit('20 per minute')
def ai_trust_check(email_id):
    """Run AI trustworthiness analysis on a single email (triggered explicitly by user)."""
    if not check_email_permission('read'):
        return jsonify({'success': False, 'error': translate('email.errors.unauthorized')}), 403

    email_msg = EmailMessage.query.get_or_404(email_id)
    if not user_can_access_email_message(email_msg, 'read'):
        return jsonify({'success': False, 'error': translate('email.errors.unauthorized')}), 403

    if not is_email_ai_available(current_user):
        return jsonify({'success': False, 'error': translate('ai_assistant.errors.not_configured')}), 400

    lang = getattr(current_user, 'language', None) or 'de'
    try:
        result = run_single_email_trust_check(email_msg, lang=lang)
        return jsonify({'success': True, **result})
    except RuntimeError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 429
    except Exception as exc:
        current_app.logger.warning('Email AI trust check failed: %s', exc)
        return jsonify({'success': False, 'error': translate('ai_assistant.errors.provider_error')}), 502


@email_bp.route('/ai/spam-scan', methods=['POST'])
@login_required
@check_module_access('module_email')
@limiter.limit('15 per minute')
def ai_spam_scan():
    """Analyze up to 20 emails in a folder for spam (requires explicit user confirmation)."""
    if not check_email_permission('read'):
        return jsonify({'success': False, 'error': translate('email.errors.unauthorized')}), 403

    if not is_email_ai_available(current_user):
        return jsonify({'success': False, 'error': translate('ai_assistant.errors.not_configured')}), 400

    payload = request.get_json(silent=True) or {}
    if not payload.get('confirmed'):
        return jsonify({'success': False, 'error': translate('email.ai.errors.confirmation_required')}), 400

    folder = str(payload.get('folder') or 'INBOX').strip()[:100] or 'INBOX'
    raw_mb = payload.get('mailbox_id')
    mailbox_id = None
    if raw_mb not in (None, '', 'main'):
        try:
            mailbox_id = int(raw_mb)
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'Invalid mailbox_id'}), 400

    batch_limit = get_email_batch_limit()
    try:
        limit = max(1, min(int(payload.get('limit') or batch_limit), batch_limit))
    except (TypeError, ValueError):
        limit = batch_limit
    try:
        offset = max(0, int(payload.get('offset') or 0))
    except (TypeError, ValueError):
        offset = 0
    exclude_ids = payload.get('exclude_ids') if isinstance(payload.get('exclude_ids'), list) else []

    lang = getattr(current_user, 'language', None) or 'de'
    try:
        result = run_batch_spam_scan(
            user=current_user,
            folder=folder,
            mailbox_id=mailbox_id,
            limit=limit,
            offset=offset,
            exclude_ids=exclude_ids,
            lang=lang,
        )
        auto_moved_ids: list[int] = []
        spam_folder = result.get('spam_folder')
        detected_spam_ids = [item['id'] for item in (result.get('items') or []) if item.get('is_spam')]
        if detected_spam_ids and spam_folder and folder != spam_folder and check_email_permission('send'):
            move_res = move_emails_to_folder_for_user(current_user, detected_spam_ids, spam_folder)
            auto_moved_ids = move_res.get('moved') or []
            for item in result.get('items') or []:
                item['auto_moved'] = item['id'] in auto_moved_ids
        result['auto_moved_ids'] = auto_moved_ids
        result['auto_moved_count'] = len(auto_moved_ids)
        return jsonify({'success': True, **result})
    except PermissionError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 403
    except RuntimeError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 429
    except Exception as exc:
        current_app.logger.warning('Email AI spam scan failed: %s', exc)
        return jsonify({'success': False, 'error': translate('ai_assistant.errors.provider_error')}), 502


@email_bp.route('/ai/move-to-spam', methods=['POST'])
@login_required
@check_module_access('module_email')
@limiter.limit('20 per minute')
def ai_move_to_spam():
    """Move up to 20 confirmed spam emails to the mailbox's Spam folder."""
    if not check_email_permission('read') or not check_email_permission('send'):
        return jsonify({'success': False, 'error': translate('email.errors.unauthorized')}), 403

    if not is_email_ai_available(current_user):
        return jsonify({'success': False, 'error': translate('ai_assistant.errors.not_configured')}), 400

    payload = request.get_json(silent=True) or {}
    email_ids = payload.get('email_ids') or []
    if not isinstance(email_ids, list) or not email_ids:
        return jsonify({'success': False, 'error': translate('email.ai.errors.no_emails_selected')}), 400

    raw_mb = payload.get('mailbox_id')
    mailbox_id = None
    if raw_mb not in (None, '', 'main'):
        try:
            mailbox_id = int(raw_mb)
        except (TypeError, ValueError):
            mailbox_id = None

    target_folder = str(payload.get('target_folder') or '').strip() or find_spam_folder(mailbox_id)
    if not target_folder:
        return jsonify({'success': False, 'error': translate('email.ai.errors.no_spam_folder')}), 400

    batch_limit = get_email_batch_limit()
    result = move_emails_to_folder_for_user(current_user, email_ids[:batch_limit], target_folder)
    moved_count = len(result['moved'])
    if moved_count == 0 and result['failed']:
        return jsonify({
            'success': False,
            'error': result['failed'][0].get('error') or 'Move failed',
            **result,
        }), 400

    return jsonify({
        'success': True,
        'moved_count': moved_count,
        'message': translate('email.ai.confirmed.moved', count=moved_count, folder=target_folder),
        **result,
    })
