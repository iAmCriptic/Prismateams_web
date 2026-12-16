import secrets
import re
import string
from datetime import datetime, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import and_, case, or_
from urllib.parse import urlparse
from werkzeug.security import check_password_hash, generate_password_hash

from app import db, limiter
from app.models.shortlink import ShortLink
from app.utils.access_control import check_module_access
from app.utils.common import portal_now_naive
from app.utils.i18n import translate
from app.utils.list_pagination import paginate_list
from app.utils.module_visibility import (
    accessible_query,
    apply_section_filter,
    apply_visibility_from_form,
    can_edit_item,
    parse_section_args,
    visibility_form_context,
    visibility_nav_context,
)

shortlinks_bp = Blueprint('shortlinks', __name__)

SLUG_PATTERN = re.compile(r'^[A-Za-z0-9_-]{3,64}$')
SLUG_ALPHABET = string.ascii_letters + string.digits
DEFAULT_SLUG_LENGTH = 12

SORT_FIELDS = {'created', 'clicks', 'expires', 'slug', 'last_click'}
SORT_DIRS = {'asc', 'desc'}
STATUS_FILTERS = {'', 'active', 'inactive', 'disabled'}
EXPIRY_FILTERS = {'', 'with', 'without', 'soon'}
PASSWORD_FILTERS = {'', 'yes', 'no'}
CLICKS_FILTERS = {'', 'with_limit', 'limit_reached'}
EXPIRING_SOON_DAYS = 7


def _normalize_target_url(raw_url):
    target_url = (raw_url or '').strip()
    if not target_url:
        return ''
    if not (target_url.startswith('http://') or target_url.startswith('https://')):
        target_url = f'https://{target_url}'
    return target_url


def _is_external_target(target_url: str) -> bool:
    """True wenn Ziel eine andere Host-Domain ist als das Portal."""
    try:
        parsed = urlparse(target_url or '')
    except Exception:
        return True
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return True
    portal_host = (request.host or '').split(':')[0].strip().lower()
    target_host = parsed.hostname.strip().lower()
    if not portal_host or not target_host:
        return True
    return portal_host != target_host


def _record_click_and_redirect(link):
    link.click_count += 1
    link.last_clicked_at = datetime.utcnow()
    db.session.commit()
    return redirect(link.target_url, code=302)


def _generate_random_slug(length=DEFAULT_SLUG_LENGTH):
    """Kryptographisch sicheres Zufalls-Kürzel (secrets, nicht random)."""
    return ''.join(secrets.choice(SLUG_ALPHABET) for _ in range(length))


def _build_unique_slug(custom_slug=None):
    if custom_slug:
        candidate = custom_slug.strip()
        if not SLUG_PATTERN.match(candidate):
            return None, 'Das Kürzel darf nur Buchstaben, Zahlen, - und _ enthalten (3-64 Zeichen).'
        if ShortLink.query.filter_by(slug=candidate).first():
            return None, 'Dieses Kürzel ist bereits vergeben.'
        return candidate, None

    for _ in range(20):
        candidate = _generate_random_slug()
        if not ShortLink.query.filter_by(slug=candidate).first():
            return candidate, None
    return None, 'Konnte kein freies Zufalls-Kürzel erstellen. Bitte erneut versuchen.'


def _parse_expires_at(value):
    raw = (value or '').strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, '%Y-%m-%dT%H:%M')
    except ValueError:
        return 'invalid'


def _parse_max_clicks(value):
    raw = (value or '').strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
        return parsed if parsed > 0 else 'invalid'
    except ValueError:
        return 'invalid'


def _whitelist(value, allowed, default=''):
    raw = (value or '').strip()
    return raw if raw in allowed else default


def _not_expired_clause(now):
    return or_(ShortLink.expires_at.is_(None), ShortLink.expires_at > now)


def _not_max_clicks_clause():
    return or_(ShortLink.max_clicks.is_(None), ShortLink.click_count < ShortLink.max_clicks)


def _shortlinks_form_kwargs(link=None):
    section, filter_team_id = parse_section_args('shortlinks', current_user)
    pre_section = section if section in ('private', 'public', 'team') else None
    return visibility_form_context(
        'shortlinks',
        current_user,
        item=link,
        preselect_section=pre_section,
        preselect_team_id=filter_team_id,
    )


def _shortlinks_denied():
    flash(translate('visibility.flash.access_denied'), 'danger')
    return redirect(url_for('shortlinks.index'))


@shortlinks_bp.route('/shortlinks')
@login_required
@check_module_access('module_shortlinks')
def index():
    search_query = (request.args.get('q') or '').strip()
    sort_by = _whitelist(request.args.get('sort'), SORT_FIELDS, 'created')
    sort_dir = _whitelist(request.args.get('dir'), SORT_DIRS, 'desc')
    status_filter = _whitelist(request.args.get('status'), STATUS_FILTERS)
    expiry_filter = _whitelist(request.args.get('expiry'), EXPIRY_FILTERS)
    password_filter = _whitelist(request.args.get('password'), PASSWORD_FILTERS)
    clicks_filter = _whitelist(request.args.get('clicks'), CLICKS_FILTERS)

    now = portal_now_naive()
    soon = now + timedelta(days=EXPIRING_SOON_DAYS)
    section, filter_team_id = parse_section_args('shortlinks', current_user)

    query = accessible_query(current_user, ShortLink, 'shortlinks')
    if section in ('private', 'team', 'public'):
        query = apply_section_filter(query, ShortLink, section, filter_team_id)

    if search_query:
        like = f'%{search_query}%'
        query = query.filter(or_(
            ShortLink.slug.ilike(like),
            ShortLink.target_url.ilike(like),
        ))

    if status_filter == 'active':
        query = query.filter(
            ShortLink.is_active.is_(True),
            _not_expired_clause(now),
            _not_max_clicks_clause(),
        )
    elif status_filter == 'inactive':
        query = query.filter(or_(
            ShortLink.is_active.is_(False),
            and_(ShortLink.expires_at.isnot(None), ShortLink.expires_at <= now),
            and_(ShortLink.max_clicks.isnot(None), ShortLink.click_count >= ShortLink.max_clicks),
        ))
    elif status_filter == 'disabled':
        query = query.filter(ShortLink.is_active.is_(False))

    if expiry_filter == 'with':
        query = query.filter(ShortLink.expires_at.isnot(None))
    elif expiry_filter == 'without':
        query = query.filter(ShortLink.expires_at.is_(None))
    elif expiry_filter == 'soon':
        query = query.filter(
            ShortLink.expires_at.isnot(None),
            ShortLink.expires_at > now,
            ShortLink.expires_at <= soon,
        )

    if password_filter == 'yes':
        query = query.filter(ShortLink.password_hash.isnot(None))
    elif password_filter == 'no':
        query = query.filter(ShortLink.password_hash.is_(None))

    if clicks_filter == 'with_limit':
        query = query.filter(ShortLink.max_clicks.isnot(None))
    elif clicks_filter == 'limit_reached':
        query = query.filter(
            ShortLink.max_clicks.isnot(None),
            ShortLink.click_count >= ShortLink.max_clicks,
        )

    sort_column_map = {
        'created': ShortLink.created_at,
        'clicks': ShortLink.click_count,
        'slug': ShortLink.slug,
        'last_click': ShortLink.last_clicked_at,
    }

    if sort_by == 'expires':
        # Links without expiry go to the end regardless of direction
        nulls_last = case((ShortLink.expires_at.is_(None), 1), else_=0)
        col = ShortLink.expires_at.asc() if sort_dir == 'asc' else ShortLink.expires_at.desc()
        query = query.order_by(nulls_last.asc(), col)
    else:
        col = sort_column_map[sort_by]
        query = query.order_by(col.asc() if sort_dir == 'asc' else col.desc())

    links, pagination = paginate_list(query)
    nav = visibility_nav_context('shortlinks', current_user, section, filter_team_id)
    return render_template(
        'shortlinks/index.html',
        links=links,
        search_query=search_query,
        sort_by=sort_by,
        sort_dir=sort_dir,
        status_filter=status_filter,
        expiry_filter=expiry_filter,
        password_filter=password_filter,
        clicks_filter=clicks_filter,
        list_page=pagination.page,
        list_has_more=pagination.has_next,
        **nav,
    )


@shortlinks_bp.route('/shortlinks/create', methods=['GET', 'POST'])
@login_required
@check_module_access('module_shortlinks')
def create():
    if request.method == 'POST':
        target_url = _normalize_target_url(request.form.get('target_url'))
        custom_slug = (request.form.get('slug') or '').strip()
        password = request.form.get('password') or ''
        expires_at = _parse_expires_at(request.form.get('expires_at'))
        max_clicks = _parse_max_clicks(request.form.get('max_clicks'))

        if not target_url:
            flash('Bitte eine Ziel-URL angeben.', 'danger')
            return render_template('shortlinks/form.html', link=None, **_shortlinks_form_kwargs())
        if expires_at == 'invalid':
            flash('Ungültiges Ablaufdatum.', 'danger')
            return render_template('shortlinks/form.html', link=None, **_shortlinks_form_kwargs())
        if max_clicks == 'invalid':
            flash('Maximale Aufrufe müssen eine positive Zahl sein.', 'danger')
            return render_template('shortlinks/form.html', link=None, **_shortlinks_form_kwargs())

        slug, error = _build_unique_slug(custom_slug if custom_slug else None)
        if error:
            flash(error, 'danger')
            return render_template('shortlinks/form.html', link=None, **_shortlinks_form_kwargs())

        link = ShortLink(
            created_by=current_user.id,
            target_url=target_url,
            slug=slug,
            password_hash=generate_password_hash(password) if password else None,
            expires_at=expires_at,
            max_clicks=max_clicks,
        )
        apply_visibility_from_form(link, 'shortlinks', current_user)
        db.session.add(link)
        db.session.commit()
        flash('Kurzlink wurde erstellt.', 'success')
        return redirect(url_for('shortlinks.index'))

    return render_template('shortlinks/form.html', link=None, **_shortlinks_form_kwargs())


@shortlinks_bp.route('/shortlinks/<int:link_id>/edit', methods=['GET', 'POST'])
@login_required
@check_module_access('module_shortlinks')
def edit(link_id):
    link = ShortLink.query.get_or_404(link_id)
    if not can_edit_item(current_user, link, 'shortlinks'):
        return _shortlinks_denied()
    if request.method == 'POST':
        target_url = _normalize_target_url(request.form.get('target_url'))
        custom_slug = (request.form.get('slug') or '').strip()
        password = request.form.get('password') or ''
        expires_at = _parse_expires_at(request.form.get('expires_at'))
        max_clicks = _parse_max_clicks(request.form.get('max_clicks'))
        is_active = request.form.get('is_active') == 'on'

        if not target_url:
            flash('Bitte eine Ziel-URL angeben.', 'danger')
            return render_template('shortlinks/form.html', link=link, **_shortlinks_form_kwargs(link))
        if expires_at == 'invalid':
            flash('Ungültiges Ablaufdatum.', 'danger')
            return render_template('shortlinks/form.html', link=link, **_shortlinks_form_kwargs(link))
        if max_clicks == 'invalid':
            flash('Maximale Aufrufe müssen eine positive Zahl sein.', 'danger')
            return render_template('shortlinks/form.html', link=link, **_shortlinks_form_kwargs(link))

        if custom_slug != link.slug:
            slug, error = _build_unique_slug(custom_slug if custom_slug else None)
            if error:
                flash(error, 'danger')
                return render_template('shortlinks/form.html', link=link, **_shortlinks_form_kwargs(link))
            link.slug = slug

        link.target_url = target_url
        link.expires_at = expires_at
        link.max_clicks = max_clicks
        link.is_active = is_active
        apply_visibility_from_form(link, 'shortlinks', current_user)
        if password.strip():
            link.password_hash = generate_password_hash(password)
        elif request.form.get('clear_password') == 'on':
            link.password_hash = None

        db.session.commit()
        flash('Kurzlink wurde aktualisiert.', 'success')
        return redirect(url_for('shortlinks.index'))

    return render_template('shortlinks/form.html', link=link, **_shortlinks_form_kwargs(link))


@shortlinks_bp.route('/shortlinks/<int:link_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_shortlinks')
def delete(link_id):
    link = ShortLink.query.get_or_404(link_id)
    if not can_edit_item(current_user, link, 'shortlinks'):
        return _shortlinks_denied()
    db.session.delete(link)
    db.session.commit()
    flash('Kurzlink wurde gelöscht.', 'success')
    return redirect(url_for('shortlinks.index'))


@shortlinks_bp.route('/fw-<slug>', methods=['GET', 'POST'])
@limiter.limit('15 per 15 minutes', methods=['POST'])
def resolve(slug):
    link = ShortLink.query.filter_by(slug=slug).first()
    if not link or not link.is_accessible():
        return render_template('shortlinks/unavailable.html'), 404

    submitted_password = request.form.get('password') if request.method == 'POST' else None
    if link.password_hash:
        from app.utils.share_auth_lockout import (
            clear_share_auth_failures,
            register_share_auth_failure,
            share_auth_locked,
        )
        locked, remaining = share_auth_locked('shortlink', slug)
        if locked:
            flash(f'Zu viele Fehlversuche. Bitte in {remaining} Sekunden erneut versuchen.', 'danger')
            return render_template('shortlinks/password.html', shortlink=link), 429
        if not submitted_password or not check_password_hash(link.password_hash, submitted_password):
            if request.method == 'POST' and submitted_password is not None:
                locked_now, remaining = register_share_auth_failure('shortlink', slug)
                if locked_now:
                    flash(f'Zu viele Fehlversuche. Bitte in {remaining} Sekunden erneut versuchen.', 'danger')
                else:
                    flash('Passwort ist falsch.', 'danger')
            return render_template('shortlinks/password.html', shortlink=link), 401
        clear_share_auth_failures('shortlink', slug)

    confirmed_external = (
        request.method == 'POST' and request.form.get('confirm_external') == '1'
    )
    if _is_external_target(link.target_url) and not confirmed_external:
        return render_template(
            'shortlinks/redirect_warn.html',
            shortlink=link,
            target_url=link.target_url,
        )

    return _record_click_and_redirect(link)
