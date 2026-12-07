"""Routes for viewing and claiming resources owned by 'Deleted User'."""

from __future__ import annotations

from urllib.parse import urlparse
from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.utils.i18n import translate
from app.utils.ownership_claim import (
    claim_resource_ownership,
    list_claimable_resources_for_user,
)

ownership_bp = Blueprint('ownership', __name__)


def _is_safe_redirect_url(target: str) -> bool:
    if not target:
        return False
    ref = urlparse(request.host_url)
    test = urlparse(target)
    if not test.scheme and not test.netloc:
        return target.startswith('/') and not target.startswith('//')
    return test.scheme in ('http', 'https') and ref.netloc == test.netloc


@ownership_bp.route('/unclaimed', methods=['GET'])
@login_required
def unclaimed():
    if getattr(current_user, 'is_guest', False):
        flash(translate('ownership.flash.guest_forbidden'), 'danger')
        return redirect(url_for('dashboard.index'))

    items = list_claimable_resources_for_user(current_user)
    return render_template('settings/unclaimed_ownership.html', items=items)


@ownership_bp.route('/claim/<string:resource_type>/<int:resource_id>', methods=['POST'])
@login_required
def claim(resource_type: str, resource_id: int):
    wants_json = request.accept_mimetypes.best == 'application/json' or request.is_json
    ok, code, _obj = claim_resource_ownership(current_user, resource_type, resource_id)

    if wants_json:
        status = 200 if ok else (404 if code == 'not_found' else (403 if code == 'forbidden' else 400))
        return jsonify({'success': ok, 'code': code, 'message': translate(f'ownership.flash.{code}')}), status

    flash(translate(f'ownership.flash.{code}'), 'success' if ok else 'danger')
    next_url = (request.form.get('next') or '').strip()
    if next_url and _is_safe_redirect_url(next_url):
        return redirect(next_url)
    if request.referrer and _is_safe_redirect_url(request.referrer):
        return redirect(request.referrer)
    return redirect(url_for('ownership.unclaimed'))
