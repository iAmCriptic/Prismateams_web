"""Central request guard ensuring disabled modules cannot be accessed via any route."""

from __future__ import annotations

from flask import abort, flash, jsonify, make_response, redirect, request, url_for
from flask_login import current_user

from app.utils.common import AVAILABLE_MODULES, is_module_enabled
from app.utils.i18n import translate

# Top-level blueprint prefix -> canonical module_key in AVAILABLE_MODULES
BLUEPRINT_MODULE_MAP: dict[str, str] = {
    'chat': 'module_chat',
    'files': 'module_files',
    'calendar': 'module_calendar',
    'email': 'module_email',
    'contacts': 'module_contacts',
    'credentials': 'module_credentials',
    'manuals': 'module_manuals',
    'inventory': 'module_inventory',
    'inventory_api': 'module_inventory',
    'wiki': 'module_wiki',
    'booking': 'module_booking',
    'music': 'module_music',
    'assessment': 'module_assessment',
    'shortlinks': 'module_shortlinks',
    'events': 'module_events',
    'media_downloader': 'module_media_downloader',
    'file_converter': 'module_file_converter',
    'kanban': 'module_kanban',
    'excalidraw': 'module_excalidraw',
    'canvas': 'module_canvas',
    'surveys': 'module_surveys',
    'protocols': 'module_protocols',
    'meetings': 'module_meetings',
    'duty_roster': 'module_duty_roster',
    'booking_personal': 'module_booking_personal',
    'helpers': 'module_helpers',
    'todos': 'module_todos',
    'keys': 'module_keys',
    'ai_assistant': 'module_ai_assistant',
}

SSE_ENDPOINT_MODULE_MAP: dict[str, str] = {
    'sse.music_events': 'module_music',
    'sse.email_events': 'module_email',
    'sse.chat_events': 'module_chat',
    'sse.kanban_events': 'module_kanban',
    'sse.inventory_events': 'module_inventory',
}

SHARE_TARGET_ENDPOINT_MODULE_MAP: dict[str, str] = {
    'share_target.api_kanban_boards': 'module_kanban',
    'share_target.api_events': 'module_events',
    'share_target.api_event_link': 'module_events',
    'share_target.api_event_todo': 'module_events',
    'share_target.api_chat_send': 'module_chat',
}

# Public share/token/feed/asset endpoints that should return 404 even if a user
# happens to have a login session cookie while clicking an external/public link.
PUBLIC_LINK_ENDPOINTS: frozenset[str] = frozenset({
    'booking.public_booking',
    'booking.public_form',
    'booking.public_view',
    'booking.download_file',
    'booking.mailbox_upload',
    'booking_personal.public_form',
    'booking_personal.public_form_submit',
    'booking_personal.public_overview',
    'booking_personal.public_apply',
    'booking_personal.public_apply_submit',
    'helpers.public_register',
    'excalidraw.public_share',
    'excalidraw.share_scene',
    'excalidraw.share_download',
    'kanban.public_share',
    'kanban.public_share_file',
    'kanban.share_preview_attachment',
    'kanban.share_download_attachment',
    'kanban.share_avatar',
    'kanban.board_background',
    'protocols.public_agenda',
    'shortlinks.resolve',
    'music.public_wishlist',
    'music.public_search',
    'calendar.public_ical_feed',
    'inventory.serve_public_product_image',
    'canvas.avatar',
    'meetings.avatar',
    'meetings.guest_join',
})

_AVAILABLE_MODULE_SET: frozenset[str] = frozenset(AVAILABLE_MODULES)


def _is_public_link_endpoint(endpoint: str) -> bool:
    if endpoint in PUBLIC_LINK_ENDPOINTS:
        return True
    return (
        endpoint.startswith('files.public_share')
        or endpoint.startswith('files.dropbox_')
        or endpoint.startswith('files.share_')
        or endpoint.startswith('surveys.public_')
    )


def _resolve_api_module(rule: str, endpoint: str) -> str | None:
    if (
        rule == '/api/chats'
        or rule.startswith('/api/chats/')
        or rule.startswith('/api/chat/')
        or rule.startswith('/api/notifications/chat/')
    ):
        return 'module_chat'
    if (
        rule == '/api/files'
        or rule.startswith('/api/files/')
        or rule == '/api/folders'
        or rule.startswith('/api/folders/')
        or endpoint == 'api.api_windows_webdav_credentials'
    ):
        return 'module_files'
    if (
        rule == '/api/events'
        or rule.startswith('/api/events/')
        or rule.startswith('/api/calendar/')
    ):
        return 'module_calendar'
    if rule.startswith('/api/email/'):
        return 'module_email'
    return None


def _resolve_settings_module(rule: str, view_args: dict) -> str | None:
    # Note: /settings/admin/main-mailbox* is the system-wide SMTP configuration
    # and intentionally remains accessible when module_email is disabled.
    if (
        rule.startswith('/settings/admin/email-')
        or rule.startswith('/settings/admin/mailboxes')
        or rule.startswith('/settings/mailboxes/')
        or rule.startswith('/settings/my-mailboxes')
        or rule.startswith('/settings/mailbox-logo/')
        or (rule.startswith('/settings/admin/teams/') and '/mailboxes' in rule)
    ):
        return 'module_email'

    if rule.startswith('/settings/cloud-import/') or rule.startswith('/settings/admin/file-settings'):
        return 'module_files'
    if rule.startswith('/settings/admin/calendar-settings'):
        return 'module_calendar'
    if rule.startswith('/settings/admin/inventory-settings'):
        return 'module_inventory'
    if rule.startswith('/settings/admin/booking-forms') or rule.startswith('/settings/admin/booking-rooms'):
        return 'module_booking'
    if rule == '/settings/admin/music':
        return 'module_music'
    if rule == '/settings/admin/events':
        return 'module_events'
    if rule == '/settings/admin/helpers':
        return 'module_helpers'
    if rule == '/settings/admin/keys-settings':
        return 'module_keys'
    if rule == '/settings/admin/canvas' or rule.startswith('/settings/admin/modules/hycanvas/'):
        return 'module_canvas'
    if rule == '/settings/admin/duty-roster-work-codes':
        return 'module_duty_roster'
    if rule.startswith('/settings/kanban-import/'):
        return 'module_kanban'

    if rule.startswith('/settings/admin/module-pdf/') or rule.startswith('/settings/admin/pdf-letterhead-toggle/'):
        mod_key = (view_args or {}).get('module_key')
        if mod_key in _AVAILABLE_MODULE_SET:
            return mod_key

    return None


def resolve_request_module_key() -> str | None:
    """Return the canonical module_key governing the active request, or None."""
    endpoint = request.endpoint or ''
    if not endpoint or endpoint == 'static':
        return None

    bp = endpoint.split('.', 1)[0]
    mapped = BLUEPRINT_MODULE_MAP.get(bp)
    if mapped:
        return mapped

    if bp == 'sse':
        return SSE_ENDPOINT_MODULE_MAP.get(endpoint)

    if bp == 'share_target':
        return SHARE_TARGET_ENDPOINT_MODULE_MAP.get(endpoint)

    rule = request.url_rule.rule if request.url_rule is not None else request.path
    if bp == 'api':
        return _resolve_api_module(rule, endpoint)

    if bp == 'settings':
        return _resolve_settings_module(rule, request.view_args or {})

    return None


def _request_wants_json(endpoint: str) -> bool:
    path = request.path or ''
    if (
        endpoint.startswith('api.')
        or endpoint.startswith('inventory_api.')
        or endpoint.startswith('sse.')
        or path.startswith('/api/')
        or '/api/' in path
        or path.startswith('/sse/')
        or 'onlyoffice' in path
        or 'eurooffice' in path
        or request.is_json
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    ):
        return True
    best = request.accept_mimetypes.best_match(['application/json', 'text/html'])
    return best == 'application/json' and not request.accept_mimetypes.accept_html


def enforce_enabled_modules_guard():
    """Flask before_request hook blocking all routes & uploads of disabled modules."""
    module_key = resolve_request_module_key()
    if not module_key:
        return None

    if is_module_enabled(module_key):
        return None

    endpoint = request.endpoint or ''

    # Nginx auth_request proxy guard expects 403 (not redirect/HTML) when blocked.
    if endpoint == 'canvas.hycanvas_register_guard':
        resp = make_response('', 403)
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    if _request_wants_json(endpoint):
        msg = translate('common.flash.module_disabled')
        return jsonify({
            'success': False,
            'ok': False,
            'error': msg,
            'message': msg,
            'code': 'module_disabled',
        }), 403

    # AssessmentUser accounts exist solely for module_assessment; if disabled,
    # terminate their session immediately and hide the module (404).
    if current_user.__class__.__name__ == 'AssessmentUser':
        from flask_login import logout_user
        logout_user()
        abort(404)

    # Unauthenticated requests (including public shares, forms, dropboxes, uploads)
    # receive 404 so disabled modules expose zero public surface or token existence.
    if not getattr(current_user, 'is_authenticated', False):
        abort(404)

    # Public share/token/feed/asset links return 404 even when the browser holds a session.
    if _is_public_link_endpoint(endpoint):
        abort(404)

    # Never allow state-changing requests or file uploads (POST/PUT/PATCH/DELETE)
    # on disabled modules, even for authenticated admins.
    if request.method not in {'GET', 'HEAD'}:
        abort(403)

    if module_key == 'module_meetings':
        from app.utils.mirotalk import mirotalk_configured
        if not mirotalk_configured():
            flash(translate('meetings.flash.not_configured'), 'warning')
        else:
            flash(translate('meetings.flash.no_module'), 'warning')
    else:
        flash(translate('common.flash.module_disabled'), 'warning')

    if endpoint.startswith('settings.'):
        return redirect(url_for('settings.index'))
    return redirect(url_for('dashboard.index'))
