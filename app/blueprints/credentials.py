from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, current_app
from flask_login import login_required, current_user
from sqlalchemy import or_
from app import db, limiter
from app.models.credential import Credential, CredentialFolder, CredentialFavorite
from app.utils.access_control import check_module_access
from app.utils.i18n import translate
from app.utils.list_pagination import paginate_list
from app.utils.module_visibility import (
    VISIBILITY_PRIVATE,
    VISIBILITY_PUBLIC,
    VISIBILITY_TEAM,
    accessible_query,
    apply_section_filter,
    apply_visibility_from_form,
    can_edit_item,
    can_view_item,
    parse_section_args,
    parse_visibility_value,
    visibility_form_context,
    visibility_nav_context,
)
from urllib.parse import urlparse
import ipaddress
import logging

logger = logging.getLogger(__name__)

credentials_bp = Blueprint('credentials', __name__)


@credentials_bp.after_request
def _set_credentials_no_store(response):
    """Prevent browser and proxy caching of credential views and revealed secrets."""
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response


def _is_safe_http_url(url: str) -> bool:
    """Return True only for http:// or https:// URLs with a valid host."""
    try:
        parsed = urlparse((url or '').strip())
    except ValueError:
        return False
    return parsed.scheme.lower() in {'http', 'https'} and bool(parsed.netloc)


class CredentialEncryptionError(RuntimeError):
    """Raised when CREDENTIAL_ENCRYPTION_KEY is missing or unusable."""


def get_encryption_key():
    """
    Load Fernet key for credential passwords.

    Fail-closed: only from CREDENTIAL_ENCRYPTION_KEY (env/config). No ephemeral
    key and no CWD file fallback — those break at-rest encryption guarantees.
    """
    from app.utils.encryption import read_encryption_key

    key = read_encryption_key('CREDENTIAL_ENCRYPTION_KEY')
    if not key:
        raise CredentialEncryptionError(
            "CREDENTIAL_ENCRYPTION_KEY fehlt in der .env. "
            "Erzeugen mit: python scripts/generate_encryption_keys.py"
        )
    return key


def _credentials_key_missing_response(*, as_json=False):
    msg = translate('credentials.errors.encryption_key_missing')
    logger.error("CREDENTIAL_ENCRYPTION_KEY fehlt — Credentials-Aktion abgebrochen.")
    if as_json:
        return jsonify({'error': msg}), 503
    flash(msg, 'danger')
    return redirect(url_for('credentials.index'))


def get_favicon_url(website_url):
    """
    Favicon-URL nur über öffentliches CDN aus dem Domain-Label.

    Kein Server-seitiger Fetch gegen User-URLs (SSRF-/Intranet-Probe) und
    keine Weitergabe interner/privater Hostnamen oder IPs an externe CDNs.
    """
    try:
        parsed = urlparse((website_url or '').strip())
        host = (parsed.hostname or '').strip().lower().rstrip('.')
        if not host:
            # Fallback: netloc ohne Port/Userinfo grob parsen
            netloc = (parsed.netloc or '').strip().lower()
            if '@' in netloc:
                netloc = netloc.rsplit('@', 1)[-1]
            host = netloc.split(':', 1)[0].strip('[]').rstrip('.')
        if not host:
            return None

        # Keine IP-Adressen (weder privat noch öffentlich) an Google Favicon-CDN senden
        try:
            ipaddress.ip_address(host.strip('[]'))
            return None
        except ValueError:
            pass

        # Keine Single-Label-Hosts (z. B. "localhost", "intranet") oder interne TLDs
        internal_suffixes = (
            '.local',
            '.internal',
            '.lan',
            '.home',
            '.corp',
            '.intranet',
            '.localdomain',
            '.arpa',
        )
        if '.' not in host or host == 'localhost' or host.endswith(internal_suffixes):
            return None

        # Nur öffentlicher Domain-Name an CDN — keine Requests vom Server
        return f'https://www.google.com/s2/favicons?domain={host}&sz=32'
    except Exception:
        return None


def normalize_folder_color(raw_color):
    """Normalize folder color input to #RRGGBB."""
    if not raw_color:
        return '#0d6efd'

    value = raw_color.strip()
    if not value.startswith('#'):
        value = f'#{value}'

    if len(value) != 7:
        return '#0d6efd'

    try:
        int(value[1:], 16)
    except ValueError:
        return '#0d6efd'

    return value.lower()


def _accessible_folders_query(user=None):
    """Folders the user may see (same visibility rules as credentials)."""
    user = user or current_user
    return accessible_query(user, CredentialFolder, 'credentials').order_by(
        CredentialFolder.position.asc(),
        CredentialFolder.name.asc(),
    )


def parse_folder_id(raw_folder_id):
    """Parse folder id; only return IDs the current user can view."""
    if raw_folder_id in (None, '', 'null'):
        return None

    try:
        folder_id = int(raw_folder_id)
    except (TypeError, ValueError):
        return None

    folder = CredentialFolder.query.get(folder_id)
    if not folder:
        return None
    if not can_view_item(current_user, folder, 'credentials'):
        return None
    return folder.id


def get_user_favorite_ids(user_id):
    """Return set of credential ids favorited by user."""
    rows = CredentialFavorite.query.filter_by(user_id=user_id).with_entities(CredentialFavorite.credential_id).all()
    return {row[0] for row in rows}


def set_credential_favorite(user_id, credential_id, should_favorite):
    """Add or remove a per-user favorite. Returns current is_favorite for user."""
    existing = CredentialFavorite.query.filter_by(user_id=user_id, credential_id=credential_id).first()
    if should_favorite and not existing:
        db.session.add(CredentialFavorite(user_id=user_id, credential_id=credential_id))
        db.session.flush()
        return True
    if not should_favorite and existing:
        db.session.delete(existing)
        db.session.flush()
        return False
    return bool(existing)


def _credentials_denied():
    flash(translate('visibility.flash.access_denied'), 'danger')
    return redirect(url_for('credentials.index'))


def _folder_scope(folder):
    """Return (visibility, team_id) for a folder."""
    if not folder:
        return VISIBILITY_PRIVATE, None
    vis = (folder.visibility or VISIBILITY_PRIVATE).strip().lower()
    if vis == VISIBILITY_TEAM and folder.team_id:
        return VISIBILITY_TEAM, folder.team_id
    if vis == VISIBILITY_PUBLIC:
        return VISIBILITY_PUBLIC, None
    return VISIBILITY_PRIVATE, None


def _group_folders_by_scope(folders):
    """Group folders for sidebar navigation."""
    grouped = {
        VISIBILITY_PRIVATE: [],
        VISIBILITY_PUBLIC: [],
        'teams': {},
    }
    for folder in folders:
        vis, team_id = _folder_scope(folder)
        if vis == VISIBILITY_TEAM and team_id:
            grouped['teams'].setdefault(team_id, []).append(folder)
        elif vis == VISIBILITY_PRIVATE:
            grouped[VISIBILITY_PRIVATE].append(folder)
        else:
            grouped[VISIBILITY_PUBLIC].append(folder)
    return grouped


def _folders_for_scope(all_folders, section, filter_team_id):
    """Return folders matching the current visibility scope."""
    if section == VISIBILITY_PRIVATE:
        return [f for f in all_folders if _folder_scope(f)[0] == VISIBILITY_PRIVATE]
    if section == VISIBILITY_PUBLIC:
        return [f for f in all_folders if _folder_scope(f)[0] == VISIBILITY_PUBLIC]
    if section == VISIBILITY_TEAM and filter_team_id:
        return [
            f for f in all_folders
            if _folder_scope(f) == (VISIBILITY_TEAM, filter_team_id)
        ]
    return list(all_folders)


def _index_url_kwargs(folder=None, view=None, team_id=None, folder_id=None):
    """Build query args for credentials.index redirects."""
    kwargs = {}
    if folder_id:
        kwargs['folder_id'] = folder_id
    if folder:
        vis, tid = _folder_scope(folder)
        if vis == VISIBILITY_TEAM and tid:
            kwargs['view'] = VISIBILITY_TEAM
            kwargs['team_id'] = tid
        elif vis in (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC):
            kwargs['view'] = vis
    elif view and view not in ('all', 'favorites'):
        kwargs['view'] = view
        if view == VISIBILITY_TEAM and team_id:
            kwargs['team_id'] = team_id
    return kwargs


def _scope_folder_query(folder):
    """Base query for folders in the same scope as *folder*."""
    vis, team_id = _folder_scope(folder)
    query = CredentialFolder.query.filter(CredentialFolder.visibility == vis)
    if vis == VISIBILITY_TEAM and team_id:
        return query.filter(CredentialFolder.team_id == team_id)
    return query.filter(CredentialFolder.team_id.is_(None))


def _parse_folder_scope_from_form():
    """Read visibility scope for folders from form select or hidden return fields."""
    raw_visibility = (request.form.get('visibility') or '').strip()
    if raw_visibility:
        return parse_visibility_value(raw_visibility, 'credentials', current_user)

    raw_view = (request.form.get('return_view') or '').strip().lower()
    raw_team_id = request.form.get('return_team_id')
    if raw_view == VISIBILITY_TEAM and raw_team_id:
        return parse_visibility_value(f'team:{raw_team_id}', 'credentials', current_user)
    if raw_view in (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC):
        return parse_visibility_value(raw_view, 'credentials', current_user)
    # Unbekannt / leer → privat (S15: kein versehentliches Public)
    return VISIBILITY_PRIVATE, None


def _build_storage_locations(allowed_visibilities, visibility_teams, folders):
    """Build combined Bereich / Ordner options for the Speicherort select."""
    grouped = _group_folders_by_scope(folders)
    locations = []

    if VISIBILITY_PRIVATE in allowed_visibilities:
        private_label = translate('visibility.form.private')
        locations.append({
            'value': f'scope:{VISIBILITY_PRIVATE}',
            'label': private_label,
            'is_public': False,
        })
        for folder in grouped[VISIBILITY_PRIVATE]:
            locations.append({
                'value': f'folder:{folder.id}',
                'label': f'{private_label} / {folder.name}',
                'is_public': False,
            })

    if VISIBILITY_TEAM in allowed_visibilities:
        for team in visibility_teams:
            locations.append({
                'value': f'scope:{VISIBILITY_TEAM}:{team.id}',
                'label': team.name,
                'is_public': False,
            })
            for folder in grouped['teams'].get(team.id, []):
                locations.append({
                    'value': f'folder:{folder.id}',
                    'label': f'{team.name} / {folder.name}',
                    'is_public': False,
                })

    if VISIBILITY_PUBLIC in allowed_visibilities:
        public_opt_label = translate('visibility.form.public_credentials')
        public_prefix = translate('visibility.nav.public')
        locations.append({
            'value': f'scope:{VISIBILITY_PUBLIC}',
            'label': public_opt_label,
            'is_public': True,
        })
        for folder in grouped[VISIBILITY_PUBLIC]:
            locations.append({
                'value': f'folder:{folder.id}',
                'label': f'{public_prefix} / {folder.name}',
                'is_public': True,
            })

    return locations


def _parse_storage_location(user):
    """Parse combined storage_location (`folder:<id>` or `scope:<vis>`) into (folder_id, visibility, team_id)."""
    raw_loc = (request.form.get('storage_location') or '').strip()
    if raw_loc.startswith('folder:'):
        folder_id = parse_folder_id(raw_loc.split(':', 1)[1])
        if folder_id:
            folder = CredentialFolder.query.get(folder_id)
            vis, team_id = _folder_scope(folder)
            raw_vis = f'team:{team_id}' if vis == VISIBILITY_TEAM and team_id else vis
            vis, team_id = parse_visibility_value(raw_vis, 'credentials', user)
            return folder_id, vis, team_id
        vis, team_id = parse_visibility_value(None, 'credentials', user)
        return None, vis, team_id

    if raw_loc.startswith('scope:'):
        scope_raw = raw_loc.split(':', 1)[1]
        vis, team_id = parse_visibility_value(scope_raw, 'credentials', user)
        return None, vis, team_id

    # Fallback for legacy form submissions with separate folder_id + visibility
    folder_id = parse_folder_id(request.form.get('folder_id'))
    if folder_id:
        folder = CredentialFolder.query.get(folder_id)
        vis, team_id = _folder_scope(folder)
        raw_vis = f'team:{team_id}' if vis == VISIBILITY_TEAM and team_id else vis
        vis, team_id = parse_visibility_value(raw_vis, 'credentials', user)
        return folder_id, vis, team_id

    vis, team_id = parse_visibility_value(request.form.get('visibility'), 'credentials', user)
    return None, vis, team_id


def _credentials_form_kwargs(item=None, folder_id=None):
    section, filter_team_id = parse_section_args('credentials', current_user)
    pre_section = None
    pre_team_id = None

    if item is None:
        if folder_id:
            folder = CredentialFolder.query.get(folder_id)
            if folder and can_view_item(current_user, folder, 'credentials'):
                pre_section, pre_team_id = _folder_scope(folder)
        elif section in (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC, VISIBILITY_TEAM):
            pre_section = section
            pre_team_id = filter_team_id

    all_folders = _accessible_folders_query().all()

    ctx = visibility_form_context(
        'credentials',
        current_user,
        item=item,
        preselect_section=pre_section,
        preselect_team_id=pre_team_id,
    )
    ctx['scope_folders'] = all_folders
    ctx['storage_locations'] = _build_storage_locations(
        ctx['allowed_visibilities'],
        ctx['visibility_teams'],
        all_folders,
    )
    active_folder_id = item.folder_id if item is not None else folder_id
    if active_folder_id and any(f.id == active_folder_id for f in all_folders):
        ctx['selected_storage_location'] = f'folder:{active_folder_id}'
    else:
        ctx['selected_storage_location'] = f"scope:{ctx['selected_visibility']}"

    if item is not None:
        nav_vis, nav_team_id = item.visibility, item.team_id
    else:
        nav_vis, nav_team_id = pre_section, pre_team_id
    if nav_vis == VISIBILITY_TEAM and nav_team_id:
        active_nav = f'team-{nav_team_id}'
    elif nav_vis in (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC):
        active_nav = nav_vis
    else:
        active_nav = 'all'

    ctx['folders_by_scope'] = _group_folders_by_scope(all_folders)
    ctx['show_favorites_nav'] = CredentialFavorite.query.filter_by(user_id=current_user.id).first() is not None
    ctx['active_folder_id'] = active_folder_id
    ctx['active_nav'] = active_nav
    return ctx


def _normalize_entry_type(raw_type):
    """Normalize credential entry_type to 'website' or 'pin'."""
    value = (raw_type or '').strip().lower()
    return 'pin' if value == 'pin' else 'website'


def _render_create_form(folder_id=None, is_favorite=False, entry_type=None, **extra):
    selected_folder_id = folder_id
    form_ctx = _credentials_form_kwargs(folder_id=selected_folder_id)
    resolved_type = _normalize_entry_type(entry_type if entry_type is not None else request.args.get('type'))
    return render_template(
        'credentials/create.html',
        selected_folder_id=selected_folder_id,
        is_favorite=is_favorite,
        entry_type=resolved_type,
        **form_ctx,
        **extra,
    )


@credentials_bp.route('/')
@login_required
@check_module_access('module_credentials')
def index():
    """List credentials for root, folder, space, or personal favorites view."""
    all_folders = _accessible_folders_query().all()
    folders_by_scope = _group_folders_by_scope(all_folders)
    section, filter_team_id = parse_section_args('credentials', current_user)
    active_favorites = section == 'favorites'
    space_view = section in (VISIBILITY_PRIVATE, VISIBILITY_TEAM, VISIBILITY_PUBLIC)
    search_query = request.args.get('q', '').strip()
    raw_folder_id = parse_folder_id(request.args.get('folder_id'))

    active_folder_id = None
    active_folder = None
    if raw_folder_id and not active_favorites:
        # parse_folder_id already enforces can_view_item
        active_folder = CredentialFolder.query.get(raw_folder_id)
        if active_folder:
            active_folder_id = active_folder.id
            folder_vis, folder_team_id = _folder_scope(active_folder)
            if not space_view:
                section = folder_vis
                filter_team_id = folder_team_id
                space_view = section in (VISIBILITY_PRIVATE, VISIBILITY_TEAM, VISIBILITY_PUBLIC)
        else:
            active_folder_id = None
    elif not active_favorites and not space_view:
        active_folder_id = None

    favorite_ids = get_user_favorite_ids(current_user.id)
    show_favorites_nav = bool(favorite_ids)

    filter_type = (request.args.get('type') or '').strip().lower()
    if filter_type not in ('website', 'pin'):
        filter_type = ''
    filter_fav = (request.args.get('fav') or '').strip()
    if filter_fav != '1':
        filter_fav = ''
    sort_by = (request.args.get('sort') or 'name_asc').strip().lower()
    if sort_by not in ('name_asc', 'name_desc', 'newest', 'oldest', 'updated'):
        sort_by = 'name_asc'

    credentials_query = accessible_query(current_user, Credential, 'credentials')
    if active_favorites:
        if favorite_ids:
            credentials_query = credentials_query.filter(Credential.id.in_(favorite_ids))
        else:
            return redirect(url_for('credentials.index'))
    elif active_folder_id:
        credentials_query = credentials_query.filter(Credential.folder_id == active_folder_id)
    elif space_view:
        credentials_query = apply_section_filter(credentials_query, Credential, section, filter_team_id)
        if not search_query:
            credentials_query = credentials_query.filter(Credential.folder_id.is_(None))
    # "Alle"-Ansicht: alle sichtbaren Einträge (ohne Ordner-Filter)

    if filter_type == 'website':
        credentials_query = credentials_query.filter(
            or_(Credential.entry_type == 'website', Credential.entry_type.is_(None))
        )
    elif filter_type == 'pin':
        credentials_query = credentials_query.filter(Credential.entry_type == 'pin')

    if filter_fav == '1' and not active_favorites:
        if favorite_ids:
            credentials_query = credentials_query.filter(Credential.id.in_(favorite_ids))
        else:
            credentials_query = credentials_query.filter(db.literal(False))

    if search_query:
        like = f'%{search_query}%'
        credentials_query = credentials_query.filter(
            or_(
                Credential.website_name.ilike(like),
                Credential.username.ilike(like),
                Credential.website_url.ilike(like),
                Credential.notes.ilike(like),
            )
        )

    if sort_by == 'name_desc':
        credentials_query = credentials_query.order_by(Credential.website_name.desc(), Credential.id.desc())
    elif sort_by == 'newest':
        credentials_query = credentials_query.order_by(Credential.created_at.desc(), Credential.id.desc())
    elif sort_by == 'oldest':
        credentials_query = credentials_query.order_by(Credential.created_at.asc(), Credential.id.asc())
    elif sort_by == 'updated':
        credentials_query = credentials_query.order_by(Credential.updated_at.desc(), Credential.id.desc())
    else:
        credentials_query = credentials_query.order_by(Credential.website_name.asc(), Credential.id.asc())

    credentials, pagination = paginate_list(credentials_query)
    nav = visibility_nav_context('credentials', current_user, section, filter_team_id)
    has_active_filter = bool(filter_type or filter_fav or sort_by != 'name_asc')

    return render_template(
        'credentials/index.html',
        folders=all_folders,
        folders_by_scope=folders_by_scope,
        credentials=credentials,
        active_folder_id=active_folder_id,
        active_folder=active_folder,
        active_favorites=active_favorites,
        favorite_ids=favorite_ids,
        show_favorites_nav=show_favorites_nav,
        search_query=search_query,
        filter_type=filter_type,
        filter_fav=filter_fav,
        sort_by=sort_by,
        has_active_filter=has_active_filter,
        list_page=pagination.page,
        list_has_more=pagination.has_next,
        **nav,
    )


@credentials_bp.route('/create', methods=['GET', 'POST'])
@login_required
@check_module_access('module_credentials')
def create():
    """Create a new credential entry."""
    if request.method == 'POST':
        entry_type = _normalize_entry_type(request.form.get('entry_type'))
        website_url = request.form.get('website_url', '').strip()
        website_name = request.form.get('website_name', '').strip()
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        notes = request.form.get('notes', '').strip()
        folder_id, visibility, team_id = _parse_storage_location(current_user)
        is_favorite = request.form.get('is_favorite') == 'on'

        if entry_type == 'pin':
            if not all([website_name, password]):
                flash(translate('credentials.flash.fill_all_fields'), 'danger')
                return _render_create_form(folder_id=folder_id, is_favorite=is_favorite, entry_type=entry_type)
            website_url = ''
            username = ''
            favicon_url = None
        else:
            if not all([website_url, website_name, username, password]):
                flash(translate('credentials.flash.fill_all_fields'), 'danger')
                return _render_create_form(folder_id=folder_id, is_favorite=is_favorite, entry_type=entry_type)
            if not _is_safe_http_url(website_url):
                flash(translate('credentials.flash.invalid_url'), 'danger')
                return _render_create_form(folder_id=folder_id, is_favorite=is_favorite, entry_type=entry_type)
            favicon_url = get_favicon_url(website_url)

        # Create credential
        credential = Credential(
            entry_type=entry_type,
            website_url=website_url,
            website_name=website_name,
            username=username,
            notes=notes,
            favicon_url=favicon_url,
            folder_id=folder_id,
            visibility=visibility,
            team_id=team_id,
            is_favorite=False,
            created_by=current_user.id
        )

        try:
            key = get_encryption_key()
        except CredentialEncryptionError:
            return _credentials_key_missing_response()
        credential.set_password(password, key)

        db.session.add(credential)
        db.session.flush()
        if is_favorite:
            set_credential_favorite(current_user.id, credential.id, True)
        db.session.commit()

        flash(translate('credentials.flash.saved', website_name=website_name), 'success')
        folder = CredentialFolder.query.get(folder_id) if folder_id else None
        if folder:
            redirect_kwargs = _index_url_kwargs(folder=folder, folder_id=folder_id)
        else:
            redirect_kwargs = _index_url_kwargs(
                view=credential.visibility,
                team_id=credential.team_id if credential.visibility == VISIBILITY_TEAM else None,
            )
        return redirect(url_for('credentials.index', **redirect_kwargs))

    selected_folder_id = parse_folder_id(request.args.get('folder_id'))
    return _render_create_form(folder_id=selected_folder_id, is_favorite=False)


@credentials_bp.route('/edit/<int:credential_id>', methods=['GET', 'POST'])
@login_required
@check_module_access('module_credentials')
def edit(credential_id):
    """Edit a credential entry."""
    credential = Credential.query.get_or_404(credential_id)
    if not can_edit_item(current_user, credential, 'credentials'):
        return _credentials_denied()
    try:
        key = get_encryption_key()
    except CredentialEncryptionError:
        return _credentials_key_missing_response()
    
    if request.method == 'POST':
        entry_type = _normalize_entry_type(request.form.get('entry_type') or credential.entry_type)
        website_url = request.form.get('website_url', '').strip()
        website_name = request.form.get('website_name', '').strip()
        username = request.form.get('username', '').strip()
        notes = request.form.get('notes', '').strip()

        if entry_type == 'pin':
            if not website_name:
                flash(translate('credentials.flash.fill_all_fields'), 'danger')
                return redirect(url_for('credentials.edit', credential_id=credential.id))
            credential.entry_type = 'pin'
            credential.website_url = ''
            credential.website_name = website_name
            credential.username = ''
            credential.favicon_url = None
        else:
            if not all([website_url, website_name, username]):
                flash(translate('credentials.flash.fill_all_fields'), 'danger')
                return redirect(url_for('credentials.edit', credential_id=credential.id))
            if not _is_safe_http_url(website_url):
                flash(translate('credentials.flash.invalid_url'), 'danger')
                return redirect(url_for('credentials.edit', credential_id=credential.id))
            credential.entry_type = 'website'
            credential.website_url = website_url
            credential.website_name = website_name
            credential.username = username
            credential.favicon_url = get_favicon_url(website_url)

        credential.notes = notes
        folder_id, visibility, team_id = _parse_storage_location(current_user)
        credential.folder_id = folder_id
        credential.visibility = visibility
        credential.team_id = team_id
        want_favorite = request.form.get('is_favorite') == 'on'
        
        new_password = request.form.get('password', '').strip()
        if new_password:
            credential.set_password(new_password, key)
        
        set_credential_favorite(current_user.id, credential.id, want_favorite)
        
        db.session.commit()
        
        flash(translate('credentials.flash.updated', website_name=credential.website_name), 'success')
        folder = CredentialFolder.query.get(credential.folder_id) if credential.folder_id else None
        if folder:
            redirect_kwargs = _index_url_kwargs(folder=folder, folder_id=credential.folder_id)
        else:
            redirect_kwargs = _index_url_kwargs(
                view=credential.visibility,
                team_id=credential.team_id if credential.visibility == VISIBILITY_TEAM else None,
            )
        return redirect(url_for('credentials.index', **redirect_kwargs))
    
    is_favorite = CredentialFavorite.query.filter_by(
        user_id=current_user.id,
        credential_id=credential.id
    ).first() is not None

    return render_template(
        'credentials/edit.html',
        credential=credential,
        is_favorite=is_favorite,
        entry_type=_normalize_entry_type(credential.entry_type),
        **_credentials_form_kwargs(credential),
    )


@credentials_bp.route('/delete/<int:credential_id>', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def delete(credential_id):
    """Delete a credential entry."""
    credential = Credential.query.get_or_404(credential_id)
    if not can_edit_item(current_user, credential, 'credentials'):
        return _credentials_denied()
    website_name = credential.website_name
    folder_id = credential.folder_id

    CredentialFavorite.query.filter_by(credential_id=credential.id).delete()
    db.session.delete(credential)
    db.session.commit()

    flash(translate('credentials.flash.deleted', website_name=website_name), 'success')
    folder = CredentialFolder.query.get(folder_id) if folder_id else None
    return redirect(url_for('credentials.index', **_index_url_kwargs(folder=folder, folder_id=folder_id)))


@credentials_bp.route('/view-password/<int:credential_id>')
@login_required
@check_module_access('module_credentials')
@limiter.limit('30 per minute')
def view_password(credential_id):
    """View decrypted password (AJAX endpoint)."""
    credential = Credential.query.get_or_404(credential_id)
    if not can_view_item(current_user, credential, 'credentials'):
        return jsonify({'error': translate('visibility.flash.access_denied')}), 403
    try:
        key = get_encryption_key()
    except CredentialEncryptionError:
        return _credentials_key_missing_response(as_json=True)

    try:
        password = credential.get_password(key)
        logger.info(
            'credential_password_reveal user_id=%s credential_id=%s owner_id=%s visibility=%s ip=%s',
            getattr(current_user, 'id', None),
            credential.id,
            getattr(credential, 'created_by', None),
            getattr(credential, 'visibility', None),
            request.remote_addr,
        )
        return jsonify({'password': password})
    except Exception as e:
        return jsonify({'error': translate('credentials.errors.decrypt_error')}), 500


@credentials_bp.route('/folders/create', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def create_folder():
    """Create a new credential folder."""
    folder_name = request.form.get('name', '').strip()
    folder_color = normalize_folder_color(request.form.get('color', '#0d6efd'))

    if not folder_name:
        flash(translate('credentials.flash.folder_name_required'), 'danger')
        return redirect(url_for('credentials.index', **_index_url_kwargs(
            view=request.form.get('return_view'),
            team_id=request.form.get('return_team_id'),
            folder_id=parse_folder_id(request.form.get('return_folder_id')),
        )))

    folder_visibility, folder_team_id = _parse_folder_scope_from_form()
    scope_query = CredentialFolder.query.filter(CredentialFolder.visibility == folder_visibility)
    if folder_visibility == VISIBILITY_TEAM and folder_team_id:
        scope_query = scope_query.filter(CredentialFolder.team_id == folder_team_id)
    else:
        scope_query = scope_query.filter(CredentialFolder.team_id.is_(None))
    max_position = scope_query.with_entities(db.func.max(CredentialFolder.position)).scalar() or 0

    folder = CredentialFolder(
        name=folder_name[:120],
        color=folder_color,
        position=max_position + 1,
        visibility=folder_visibility,
        team_id=folder_team_id,
        created_by=current_user.id
    )
    db.session.add(folder)
    db.session.commit()

    flash(translate('credentials.flash.folder_created', folder_name=folder.name), 'success')
    return redirect(url_for('credentials.index', **_index_url_kwargs(
        folder=folder,
        folder_id=folder.id,
    )))


@credentials_bp.route('/folders/<int:folder_id>/update', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def update_folder(folder_id):
    """Rename folder, change color, and/or update visibility scope."""
    folder = CredentialFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'credentials'):
        return _credentials_denied()
    folder_name = request.form.get('name', '').strip()
    folder_color = normalize_folder_color(request.form.get('color', folder.color))

    if not folder_name:
        flash(translate('credentials.flash.folder_name_required'), 'danger')
        return redirect(url_for('credentials.index', folder_id=folder_id))

    folder.name = folder_name[:120]
    folder.color = folder_color

    raw_visibility = (request.form.get('visibility') or '').strip()
    if raw_visibility:
        new_vis, new_team_id = parse_visibility_value(raw_visibility, 'credentials', current_user)
        if (new_vis, new_team_id) != _folder_scope(folder):
            folder.visibility = new_vis
            folder.team_id = new_team_id
            Credential.query.filter_by(folder_id=folder.id).update({
                'visibility': new_vis,
                'team_id': new_team_id,
            })

    db.session.commit()

    flash(translate('credentials.flash.folder_updated', folder_name=folder.name), 'success')
    return redirect(url_for('credentials.index', **_index_url_kwargs(folder=folder, folder_id=folder.id)))


@credentials_bp.route('/folders/<int:folder_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def delete_folder(folder_id):
    """Delete folder; move credentials back to root."""
    folder = CredentialFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'credentials'):
        return _credentials_denied()
    folder_name = folder.name
    redirect_kwargs = _index_url_kwargs(folder=folder)

    Credential.query.filter_by(folder_id=folder.id).update({'folder_id': None})
    db.session.delete(folder)
    db.session.commit()

    flash(translate('credentials.flash.folder_deleted', folder_name=folder_name), 'success')
    return redirect(url_for('credentials.index', **redirect_kwargs))


@credentials_bp.route('/folders/<int:folder_id>/move-up', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def move_folder_up(folder_id):
    """Move folder one position up."""
    folder = CredentialFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'credentials'):
        return _credentials_denied()
    previous_folder = _scope_folder_query(folder).filter(
        CredentialFolder.position < folder.position
    ).order_by(CredentialFolder.position.desc()).first()

    if previous_folder and can_edit_item(current_user, previous_folder, 'credentials'):
        folder.position, previous_folder.position = previous_folder.position, folder.position
        db.session.commit()

    return redirect(url_for('credentials.index', **_index_url_kwargs(folder=folder, folder_id=folder_id)))


@credentials_bp.route('/folders/<int:folder_id>/move-down', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def move_folder_down(folder_id):
    """Move folder one position down."""
    folder = CredentialFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'credentials'):
        return _credentials_denied()
    next_folder = _scope_folder_query(folder).filter(
        CredentialFolder.position > folder.position
    ).order_by(CredentialFolder.position.asc()).first()

    if next_folder and can_edit_item(current_user, next_folder, 'credentials'):
        folder.position, next_folder.position = next_folder.position, folder.position
        db.session.commit()

    return redirect(url_for('credentials.index', **_index_url_kwargs(folder=folder, folder_id=folder_id)))


@credentials_bp.route('/move/<int:credential_id>', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def move_credential(credential_id):
    """Move credential into folder or root."""
    credential = Credential.query.get_or_404(credential_id)
    if not can_edit_item(current_user, credential, 'credentials'):
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403
    data = request.get_json(silent=True) or {}
    raw_folder_id = data.get('folder_id')
    if raw_folder_id in (None, '', 'null'):
        credential.folder_id = None
        db.session.commit()
        return jsonify({'success': True})

    folder_id = parse_folder_id(raw_folder_id)
    folder = CredentialFolder.query.get(folder_id) if folder_id else None
    if not folder or not can_edit_item(current_user, folder, 'credentials'):
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403

    target_vis, target_team_id = _folder_scope(folder)
    if target_vis == VISIBILITY_PRIVATE and credential.created_by != current_user.id:
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403

    credential.folder_id = folder.id
    credential.visibility = target_vis
    credential.team_id = target_team_id
    db.session.commit()
    return jsonify({'success': True})


@credentials_bp.route('/favorite/<int:credential_id>', methods=['POST'])
@login_required
@check_module_access('module_credentials')
def toggle_favorite(credential_id):
    """Toggle per-user credential favorite status."""
    from app.utils.favorites import toggle_user_favorite

    credential = Credential.query.get_or_404(credential_id)
    if not can_view_item(current_user, credential, 'credentials'):
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403
    is_favorite, favorites_count = toggle_user_favorite(
        current_user.id, CredentialFavorite, 'credential_id', credential.id
    )
    return jsonify({
        'success': True,
        'is_favorite': is_favorite,
        'favorites_count': favorites_count,
    })



