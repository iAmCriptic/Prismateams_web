from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, Response
from flask_login import login_required, current_user
from app import db
from app.models.contact import Contact, ContactFavorite, ContactFolder
from app.models.email import EmailMessage
from app.utils.access_control import check_module_access, has_module_access
from app.utils.i18n import translate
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
from sqlalchemy import or_, asc, desc
import re
import logging

contacts_bp = Blueprint('contacts', __name__)

CONTACT_LIST_PER_PAGE = 24
HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')

CONTACT_SORT_FIELDS = {
    'name': Contact.name,
    'email': Contact.email,
    'phone': Contact.phone,
    'notes': Contact.notes,
    'salutation': Contact.salutation,
}

CONTACT_SORT_OPTIONS = {
    'name_asc': (asc(Contact.name), 'name', 'asc'),
    'name_desc': (desc(Contact.name), 'name', 'desc'),
    'salutation_asc': (asc(Contact.salutation), 'salutation', 'asc'),
    'salutation_desc': (desc(Contact.salutation), 'salutation', 'desc'),
    'email_asc': (asc(Contact.email), 'email', 'asc'),
    'email_desc': (desc(Contact.email), 'email', 'desc'),
    'phone_asc': (asc(Contact.phone), 'phone', 'asc'),
    'phone_desc': (desc(Contact.phone), 'phone', 'desc'),
    'notes_asc': (asc(Contact.notes), 'notes', 'asc'),
    'notes_desc': (desc(Contact.notes), 'notes', 'desc'),
    'newest': (desc(Contact.created_at), 'newest', 'desc'),
    'oldest': (asc(Contact.created_at), 'oldest', 'asc'),
}


def _normalize_folder_color(raw_color):
    value = (raw_color or '').strip()
    if HEX_COLOR_RE.match(value):
        return value.lower()
    return '#6c757d'


def _parse_folder_id(raw_value):
    if raw_value in (None, '', 'none', 'null'):
        return None
    try:
        fid = int(raw_value)
    except (TypeError, ValueError):
        return None
    return fid if fid > 0 else None


def _resolve_sort(raw_sort, raw_dir):
    sort_key = (raw_sort or 'name_asc').strip()
    if sort_key in CONTACT_SORT_OPTIONS:
        clause, field_name, direction = CONTACT_SORT_OPTIONS[sort_key]
        return clause, sort_key, field_name, direction
    if sort_key in CONTACT_SORT_FIELDS:
        direction = raw_dir if raw_dir in {'asc', 'desc'} else 'asc'
        col = CONTACT_SORT_FIELDS[sort_key]
        clause = asc(col) if direction == 'asc' else desc(col)
        return clause, f'{sort_key}_{direction}', sort_key, direction
    clause, field_name, direction = CONTACT_SORT_OPTIONS['name_asc']
    return clause, 'name_asc', field_name, direction


def _accessible_folders_query(user=None):
    target_user = user or current_user
    return accessible_query(target_user, ContactFolder, 'contacts').order_by(
        ContactFolder.position.asc(),
        ContactFolder.name.asc(),
    )


def _folder_scope(folder):
    vis = folder.visibility or VISIBILITY_PUBLIC
    tid = folder.team_id if vis == VISIBILITY_TEAM else None
    return vis, tid


def _build_folder_context(all_folders, active_folder=None):
    by_id = {f.id: f for f in all_folders}
    children_by_parent = {}
    root_folders = []

    for folder in all_folders:
        pid = folder.parent_id if folder.parent_id in by_id and folder.parent_id != folder.id else None
        if pid is None:
            root_folders.append(folder)
        else:
            children_by_parent.setdefault(pid, []).append(folder)

    folders_by_scope = {'private': [], 'public': [], 'teams': {}}
    for folder in root_folders:
        vis, tid = _folder_scope(folder)
        if vis == VISIBILITY_PRIVATE:
            folders_by_scope['private'].append(folder)
        elif vis == VISIBILITY_TEAM and tid:
            folders_by_scope['teams'].setdefault(tid, []).append(folder)
        else:
            folders_by_scope['public'].append(folder)

    folder_options = []

    def _walk(nodes, depth=0, prefix=''):
        for node in nodes:
            path = f'{prefix} / {node.name}' if prefix else node.name
            folder_options.append({
                'id': node.id,
                'name': node.name,
                'path': path,
                'depth': depth,
                'color': node.color,
                'visibility': node.visibility,
                'team_id': node.team_id,
                'parent_id': node.parent_id,
            })
            _walk(children_by_parent.get(node.id, []), depth + 1, path)

    _walk(root_folders)

    breadcrumbs = []
    if active_folder:
        seen = set()
        cursor = active_folder
        while cursor and cursor.id not in seen:
            seen.add(cursor.id)
            breadcrumbs.append(cursor)
            cursor = by_id.get(cursor.parent_id) if cursor.parent_id else None
        breadcrumbs.reverse()

    subfolders = children_by_parent.get(active_folder.id, []) if active_folder else []
    return {
        'all_folders': all_folders,
        'folders_by_id': by_id,
        'folders_by_scope': folders_by_scope,
        'children_by_parent': children_by_parent,
        'folder_options': folder_options,
        'folder_breadcrumbs': breadcrumbs,
        'subfolders': subfolders,
    }


def _is_descendant_folder(candidate_parent_id, folder_id, by_id):
    seen = set()
    cursor_id = candidate_parent_id
    while cursor_id and cursor_id not in seen:
        if cursor_id == folder_id:
            return True
        seen.add(cursor_id)
        node = by_id.get(cursor_id)
        cursor_id = node.parent_id if node else None
    return False


def _collect_subtree_folder_ids(root_folder_id):
    all_folders = ContactFolder.query.all()
    children_map = {}
    for f in all_folders:
        children_map.setdefault(f.parent_id, []).append(f.id)
    ids = []
    stack = [root_folder_id]
    seen = set()
    while stack:
        fid = stack.pop()
        if fid in seen:
            continue
        seen.add(fid)
        ids.append(fid)
        stack.extend(children_map.get(fid, []))
    return ids


def _update_subtree_visibility(folder, new_vis, new_team_id):
    subtree_ids = _collect_subtree_folder_ids(folder.id)
    if subtree_ids:
        ContactFolder.query.filter(ContactFolder.id.in_(subtree_ids)).update(
            {'visibility': new_vis, 'team_id': new_team_id},
            synchronize_session=False,
        )
        Contact.query.filter(Contact.folder_id.in_(subtree_ids)).update(
            {'visibility': new_vis, 'team_id': new_team_id},
            synchronize_session=False,
        )


def _scope_folder_query(folder):
    vis, tid = _folder_scope(folder)
    query = ContactFolder.query.filter(ContactFolder.visibility == vis)
    if vis == VISIBILITY_TEAM and tid:
        query = query.filter(ContactFolder.team_id == tid)
    else:
        query = query.filter(ContactFolder.team_id.is_(None))
    if folder.parent_id:
        query = query.filter(ContactFolder.parent_id == folder.parent_id)
    else:
        query = query.filter(ContactFolder.parent_id.is_(None))
    return query


def _index_url_kwargs(folder=None, view=None, team_id=None, folder_id=None):
    kwargs = {}
    if folder is not None:
        vis, tid = _folder_scope(folder)
        kwargs['view'] = vis
        if vis == VISIBILITY_TEAM and tid:
            kwargs['team_id'] = tid
    elif view in (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC, VISIBILITY_TEAM, 'favorites'):
        kwargs['view'] = view
        if view == VISIBILITY_TEAM and team_id:
            try:
                kwargs['team_id'] = int(team_id)
            except (TypeError, ValueError):
                pass
    if folder_id:
        kwargs['folder_id'] = folder_id
    return kwargs


def extract_email_addresses(text):
    """Extrahiert E-Mail-Adressen aus einem Text."""
    if not text:
        return []
    
    # Regex für E-Mail-Adressen
    pattern = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b'
    emails = re.findall(pattern, text)
    return [email.lower() for email in emails if email]


def get_user_favorite_ids(user_id):
    """Return set of contact ids favorited by user."""
    rows = ContactFavorite.query.filter_by(user_id=user_id).with_entities(ContactFavorite.contact_id).all()
    return {row[0] for row in rows}


def contacts_sidebar_context(item=None, folder_id=None):
    """Shared sidebar flags for contacts pages."""
    favorite_ids = get_user_favorite_ids(current_user.id)
    section, filter_team_id = parse_section_args('contacts', current_user)
    pre_section = section if section in ('private', 'public', 'team') else None
    all_folders = _accessible_folders_query(current_user).all()
    selected_folder_id = item.folder_id if item is not None else folder_id
    active_folder = next((f for f in all_folders if f.id == selected_folder_id), None) if selected_folder_id else None
    if active_folder and item is None:
        vis, tid = _folder_scope(active_folder)
        pre_section = vis
        filter_team_id = tid
    ctx = {
        'favorite_ids': favorite_ids,
        'show_favorites_nav': bool(favorite_ids),
        'selected_folder_id': selected_folder_id,
    }
    ctx.update(_build_folder_context(all_folders, active_folder=active_folder))
    ctx.update(visibility_nav_context('contacts', current_user, section, filter_team_id))
    ctx.update(visibility_form_context(
        'contacts',
        current_user,
        item=item,
        preselect_section=pre_section,
        preselect_team_id=filter_team_id,
    ))
    return ctx


def _contacts_denied():
    flash(translate('visibility.flash.access_denied'), 'danger')
    return redirect(url_for('contacts.index'))


def _escape_vcard(value):
    """Escape special characters for vCard 3.0 text values."""
    if not value:
        return ''
    text = str(value).replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,')
    return text.replace('\n', '\\n').replace('\r', '')


def _contact_to_vcard(contact):
    """Build a single vCard 3.0 block for a contact."""
    display = f"{(contact.salutation + ' ') if contact.salutation else ''}{contact.name}".strip()
    lines = [
        'BEGIN:VCARD',
        'VERSION:3.0',
        f'FN:{_escape_vcard(display)}',
        f'N:{_escape_vcard(contact.name)};;;;',
    ]
    if contact.email:
        lines.append(f'EMAIL;TYPE=INTERNET:{contact.email}')
    if contact.phone:
        lines.append(f'TEL;TYPE=VOICE:{_escape_vcard(contact.phone)}')
    if contact.notes:
        lines.append(f'NOTE:{_escape_vcard(contact.notes)}')
    lines.append('END:VCARD')
    return '\n'.join(lines)


def _parse_contact_ids(payload):
    """Extract unique positive contact ids from JSON payload."""
    raw = payload.get('ids') if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    ids = []
    seen = set()
    for value in raw:
        try:
            cid = int(value)
        except (TypeError, ValueError):
            continue
        if cid <= 0 or cid in seen:
            continue
        seen.add(cid)
        ids.append(cid)
    return ids


def _apply_folder_and_visibility(contact, folder_id):
    """Assign optional folder_id and keep contact visibility aligned with folder scope."""
    if folder_id:
        folder = ContactFolder.query.get(folder_id)
        if folder and can_view_item(current_user, folder, 'contacts'):
            contact.folder_id = folder.id
            contact.visibility, contact.team_id = _folder_scope(folder)
            return
    contact.folder_id = None
    apply_visibility_from_form(contact, 'contacts', current_user)


@contacts_bp.route('/')
@login_required
@check_module_access('module_contacts')
def index():
    """Liste aller Kontakte oder persönlicher Favoriten."""
    order_by_clause, sort_option, sort_field, sort_dir = _resolve_sort(
        request.args.get('sort', 'name_asc'),
        request.args.get('dir', 'asc'),
    )

    filter_name = request.args.get('name', '').strip()
    filter_email = request.args.get('email', '').strip()
    filter_phone = request.args.get('phone', '').strip()
    filter_notes = request.args.get('notes', '').strip()
    filter_salutation = request.args.get('salutation', '').strip()
    search_query = request.args.get('q', '').strip()
    folder_id = _parse_folder_id(request.args.get('folder_id'))
    section, filter_team_id = parse_section_args('contacts', current_user)
    active_favorites = section == 'favorites'
    favorite_ids = get_user_favorite_ids(current_user.id)
    show_favorites_nav = bool(favorite_ids)

    if active_favorites and not favorite_ids:
        return redirect(url_for('contacts.index'))

    all_folders = _accessible_folders_query(current_user).all()
    active_folder = None
    if folder_id and not active_favorites:
        active_folder = next((f for f in all_folders if f.id == folder_id), None)
        if not active_folder:
            flash(translate('contacts.flash.folder_not_found'), 'warning')
            return redirect(url_for('contacts.index'))
        vis, tid = _folder_scope(active_folder)
        section = vis
        filter_team_id = tid

    contacts_query = accessible_query(current_user, Contact, 'contacts')

    if active_favorites:
        contacts_query = contacts_query.filter(Contact.id.in_(favorite_ids))
    elif active_folder:
        contacts_query = contacts_query.filter(Contact.folder_id == active_folder.id)
    elif section in ('private', 'team', 'public'):
        contacts_query = apply_section_filter(contacts_query, Contact, section, filter_team_id)

    if search_query:
        contacts_query = contacts_query.filter(
            or_(
                Contact.salutation.ilike(f'%{search_query}%'),
                Contact.name.ilike(f'%{search_query}%'),
                Contact.email.ilike(f'%{search_query}%'),
                Contact.phone.ilike(f'%{search_query}%'),
                Contact.notes.ilike(f'%{search_query}%')
            )
        )

    if filter_name:
        contacts_query = contacts_query.filter(Contact.name.ilike(f'%{filter_name}%'))
    if filter_email:
        contacts_query = contacts_query.filter(Contact.email.ilike(f'%{filter_email}%'))
    if filter_phone:
        contacts_query = contacts_query.filter(Contact.phone.ilike(f'%{filter_phone}%'))
    if filter_notes:
        contacts_query = contacts_query.filter(Contact.notes.ilike(f'%{filter_notes}%'))
    if filter_salutation:
        contacts_query = contacts_query.filter(Contact.salutation.ilike(f'%{filter_salutation}%'))

    page = max(1, request.args.get('page', 1, type=int) or 1)
    pagination = contacts_query.order_by(
        order_by_clause, asc(Contact.name), asc(Contact.email)
    ).paginate(page=page, per_page=CONTACT_LIST_PER_PAGE, error_out=False)
    contacts = pagination.items
    nav = visibility_nav_context('contacts', current_user, section, filter_team_id)
    folder_ctx = _build_folder_context(all_folders, active_folder=active_folder)
    has_active_filter = bool(
        filter_salutation or filter_name or filter_email or filter_phone or filter_notes or sort_option != 'name_asc'
    )

    return render_template(
        'contacts/index.html',
        contacts=contacts,
        search_query=search_query,
        current_sort=sort_field,
        current_dir=sort_dir,
        current_sort_option=sort_option,
        has_active_filter=has_active_filter,
        current_filters={
            'salutation': filter_salutation,
            'name': filter_name,
            'email': filter_email,
            'phone': filter_phone,
            'notes': filter_notes,
        },
        active_favorites=active_favorites,
        favorite_ids=favorite_ids,
        show_favorites_nav=show_favorites_nav,
        active_folder=active_folder,
        active_folder_id=active_folder.id if active_folder else None,
        contacts_page=pagination.page,
        contacts_has_more=pagination.has_next,
        **folder_ctx,
        **nav,
    )


@contacts_bp.route('/create', methods=['GET', 'POST'])
@login_required
@check_module_access('module_contacts')
def create():
    """Neuen Kontakt erstellen."""
    pre_folder_id = _parse_folder_id(request.args.get('folder_id'))
    if request.method == 'POST':
        salutation = request.form.get('salutation', '').strip()
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower() or None
        phone = request.form.get('phone', '').strip()
        notes = request.form.get('notes', '').strip()
        folder_id = _parse_folder_id(request.form.get('folder_id'))
        
        # Validierung
        if not name:
            flash(translate('contacts.flash.name_required'), 'danger')
            return render_template(
                'contacts/create.html',
                salutation=salutation,
                name=name,
                email=email or '',
                phone=phone,
                notes=notes,
                **contacts_sidebar_context(folder_id=folder_id),
            )
        
        if email and not Contact.is_valid_email(email):
            flash(translate('contacts.flash.invalid_email'), 'danger')
            return render_template(
                'contacts/create.html',
                salutation=salutation,
                name=name,
                email=email,
                phone=phone,
                notes=notes,
                **contacts_sidebar_context(folder_id=folder_id),
            )
        
        # Prüfe auf Duplikat (optional, nur Warnung)
        if email:
            existing = Contact.query.filter_by(email=email).first()
            if existing:
                flash(translate('contacts.flash.duplicate_email'), 'warning')
        
        # Erstelle Kontakt
        contact = Contact(
            salutation=salutation if salutation else None,
            name=name,
            sort_name=name,
            email=email,
            phone=phone if phone else None,
            notes=notes if notes else None,
            created_by=current_user.id
        )
        _apply_folder_and_visibility(contact, folder_id)
        
        try:
            db.session.add(contact)
            db.session.commit()
            flash(translate('contacts.flash.created'), 'success')
            if contact.folder_id:
                folder = ContactFolder.query.get(contact.folder_id)
                return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=contact.folder_id)))
            return redirect(url_for('contacts.index'))
        except Exception as e:
            db.session.rollback()
            logging.error(f"Fehler beim Erstellen des Kontakts: {e}")
            flash(translate('contacts.flash.create_error'), 'danger')
            return render_template(
                'contacts/create.html',
                salutation=salutation,
                name=name,
                email=email or '',
                phone=phone,
                notes=notes,
                **contacts_sidebar_context(folder_id=folder_id),
            )
    
    return render_template('contacts/create.html', **contacts_sidebar_context(folder_id=pre_folder_id))


@contacts_bp.route('/<int:contact_id>/edit', methods=['GET', 'POST'])
@login_required
@check_module_access('module_contacts')
def edit(contact_id):
    """Kontakt bearbeiten."""
    contact = Contact.query.get_or_404(contact_id)
    if not can_edit_item(current_user, contact, 'contacts'):
        return _contacts_denied()
    
    if request.method == 'POST':
        salutation = request.form.get('salutation', '').strip()
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower() or None
        phone = request.form.get('phone', '').strip()
        notes = request.form.get('notes', '').strip()
        folder_id = _parse_folder_id(request.form.get('folder_id'))
        
        # Validierung
        if not name:
            flash(translate('contacts.flash.name_required'), 'danger')
            contact.salutation = salutation
            contact.name = name
            contact.sort_name = name
            contact.email = email
            contact.phone = phone
            contact.notes = notes
            return render_template('contacts/edit.html', contact=contact, **contacts_sidebar_context(contact))
        
        if email and not Contact.is_valid_email(email):
            flash(translate('contacts.flash.invalid_email'), 'danger')
            contact.salutation = salutation
            contact.name = name
            contact.sort_name = name
            contact.email = email
            contact.phone = phone
            contact.notes = notes
            return render_template('contacts/edit.html', contact=contact, **contacts_sidebar_context(contact))
        
        # Prüfe auf Duplikat (wenn E-Mail geändert wurde)
        if email and email != contact.email:
            existing = Contact.query.filter_by(email=email).first()
            if existing:
                flash(translate('contacts.flash.duplicate_email'), 'warning')
        
        # Aktualisiere Kontakt
        contact.salutation = salutation if salutation else None
        contact.name = name
        contact.sort_name = name
        contact.email = email
        contact.phone = phone if phone else None
        contact.notes = notes if notes else None
        _apply_folder_and_visibility(contact, folder_id)
        
        try:
            db.session.commit()
            flash(translate('contacts.flash.updated'), 'success')
            if contact.folder_id:
                folder = ContactFolder.query.get(contact.folder_id)
                return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=contact.folder_id)))
            return redirect(url_for('contacts.index'))
        except Exception as e:
            db.session.rollback()
            logging.error(f"Fehler beim Aktualisieren des Kontakts: {e}")
            flash(translate('contacts.flash.update_error'), 'danger')
            return render_template('contacts/edit.html', contact=contact, **contacts_sidebar_context(contact))
    
    return render_template('contacts/edit.html', contact=contact, **contacts_sidebar_context(contact))


@contacts_bp.route('/<int:contact_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def delete(contact_id):
    """Kontakt löschen."""
    contact = Contact.query.get_or_404(contact_id)
    if not can_edit_item(current_user, contact, 'contacts'):
        return _contacts_denied()
    
    try:
        ContactFavorite.query.filter_by(contact_id=contact.id).delete()
        db.session.delete(contact)
        db.session.commit()
        flash(translate('contacts.flash.deleted'), 'success')
    except Exception as e:
        db.session.rollback()
        logging.error(f"Fehler beim Löschen des Kontakts: {e}")
        flash(translate('contacts.flash.delete_error'), 'danger')
    
    return redirect(url_for('contacts.index'))


@contacts_bp.route('/api/download-vcf', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def api_download_vcf():
    """Download selected contacts as a multi-vCard file."""
    payload = request.get_json(silent=True) or {}
    ids = _parse_contact_ids(payload)
    if not ids:
        return jsonify({'success': False, 'error': translate('contacts.bulk.errors.none_selected')}), 400

    contacts = (
        accessible_query(current_user, Contact, 'contacts')
        .filter(Contact.id.in_(ids))
        .order_by(asc(Contact.name), asc(Contact.email))
        .all()
    )
    if not contacts:
        return jsonify({'success': False, 'error': translate('contacts.bulk.errors.none_accessible')}), 404

    body = '\n'.join(_contact_to_vcard(c) for c in contacts) + '\n'
    return Response(
        body,
        mimetype='text/vcard; charset=utf-8',
        headers={
            'Content-Disposition': 'attachment; filename="Kontakte.vcf"',
        },
    )


@contacts_bp.route('/api/bulk-delete', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def api_bulk_delete():
    """Hard-delete multiple contacts the user may edit."""
    if hasattr(current_user, 'is_guest') and current_user.is_guest:
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403

    payload = request.get_json(silent=True) or {}
    ids = _parse_contact_ids(payload)
    if not ids:
        return jsonify({'success': False, 'error': translate('contacts.bulk.errors.none_selected')}), 400

    deleted = 0
    skipped = 0
    to_delete = []
    for contact in Contact.query.filter(Contact.id.in_(ids)).all():
        if not can_view_item(current_user, contact, 'contacts') or not can_edit_item(current_user, contact, 'contacts'):
            skipped += 1
            continue
        to_delete.append(contact)

    if to_delete:
        delete_ids = [c.id for c in to_delete]
        try:
            ContactFavorite.query.filter(ContactFavorite.contact_id.in_(delete_ids)).delete(
                synchronize_session=False
            )
            for contact in to_delete:
                db.session.delete(contact)
                deleted += 1
        except Exception as exc:
            logging.error(f"Bulk-Delete Kontakte {delete_ids}: {exc}")
            skipped += len(to_delete)
            deleted = 0

    try:
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logging.error(f"Bulk-Delete Kontakte fehlgeschlagen: {exc}")
        return jsonify({'success': False, 'error': translate('contacts.flash.delete_error')}), 500

    return jsonify({
        'success': deleted > 0,
        'deleted': deleted,
        'skipped': skipped,
        'message': translate('contacts.bulk.deleted', count=deleted),
    })


@contacts_bp.route('/favorite/<int:contact_id>', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def toggle_favorite(contact_id):
    """Toggle per-user contact favorite status."""
    from app.utils.favorites import toggle_user_favorite

    contact = Contact.query.get_or_404(contact_id)
    if not can_view_item(current_user, contact, 'contacts'):
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403
    is_favorite, favorites_count = toggle_user_favorite(
        current_user.id, ContactFavorite, 'contact_id', contact.id
    )
    return jsonify({
        'success': True,
        'is_favorite': is_favorite,
        'favorites_count': favorites_count,
    })


@contacts_bp.route('/api/search')
@login_required
@check_module_access('module_contacts')
def search():
    """
    Sucht nach Kontakten und E-Mail-Adressen für Autovervollständigung.
    Kombiniert gespeicherte Kontakte mit E-Mail-Adressen aus empfangenen E-Mails.
    """
    query = request.args.get('q', '').strip().lower()
    
    if not query or len(query) < 2:
        return jsonify({'results': []})
    
    results = []
    seen_emails = set()
    
    # 1. Suche in gespeicherten Kontakten
    contacts = accessible_query(current_user, Contact, 'contacts').filter(
        or_(
            Contact.salutation.ilike(f'%{query}%'),
            Contact.name.ilike(f'%{query}%'),
            Contact.email.ilike(f'%{query}%')
        )
    ).limit(10).all()
    
    for contact in contacts:
        if not contact.email:
            continue
        email_lower = contact.email.lower()
        if email_lower not in seen_emails:
            seen_emails.add(email_lower)
            results.append({
                'type': 'contact',
                'id': contact.id,
                'name': f"{(contact.salutation + ' ') if contact.salutation else ''}{contact.name}",
                'email': contact.email,
                'phone': contact.phone or '',
                'display': f"{((contact.salutation + ' ') if contact.salutation else '') + contact.name} <{contact.email}>"
            })
    
    # 2. Suche in E-Mail-Adressen aus empfangenen E-Mails (nur mit E-Mail-Berechtigung & Mailbox-Zugriff)
    email_messages = []
    if has_module_access(current_user, 'module_email'):
        from app.blueprints.email.mailbox import check_email_permission
        from app.utils.multi_mailboxes import get_accessible_mailboxes, is_email_multi_enabled

        if check_email_permission('read'):
            msg_filter = or_(
                EmailMessage.sender.ilike(f'%{query}%'),
                EmailMessage.recipients.ilike(f'%{query}%'),
                EmailMessage.cc.ilike(f'%{query}%'),
            )
            if is_email_multi_enabled():
                accessible_mb_ids = [
                    mb.id for mb in get_accessible_mailboxes(current_user, permission='read')
                ]
                if accessible_mb_ids:
                    email_messages = EmailMessage.query.filter(
                        msg_filter,
                        EmailMessage.mailbox_id.in_(accessible_mb_ids),
                    ).limit(50).all()
            else:
                email_messages = EmailMessage.query.filter(
                    msg_filter,
                    EmailMessage.mailbox_id.is_(None),
                ).limit(50).all()
    
    # Sammle alle eindeutigen E-Mail-Adressen
    email_addresses = set()
    for msg in email_messages:
        # Extrahiere aus sender
        if msg.sender:
            emails = extract_email_addresses(msg.sender)
            email_addresses.update(emails)
        
        # Extrahiere aus recipients
        if msg.recipients:
            emails = extract_email_addresses(msg.recipients)
            email_addresses.update(emails)
        
        # Extrahiere aus cc
        if msg.cc:
            emails = extract_email_addresses(msg.cc)
            email_addresses.update(emails)
    
    # Füge E-Mail-Adressen hinzu, die noch nicht in Kontakten sind
    for email in email_addresses:
        if query in email and email not in seen_emails:
            seen_emails.add(email)
            results.append({
                'type': 'email',
                'id': None,
                'name': '',
                'email': email,
                'phone': '',
                'display': email
            })
    
    # Sortiere Ergebnisse: Kontakte zuerst, dann E-Mail-Adressen
    # Innerhalb jeder Gruppe alphabetisch nach E-Mail
    results.sort(key=lambda x: (x['type'] == 'email', x['email'].lower()))
    
    # Begrenze auf 20 Ergebnisse
    results = results[:20]
    
    return jsonify({'results': results})


@contacts_bp.route('/folders/create', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def create_folder():
    """Create a new contact folder or subfolder."""
    folder_name = request.form.get('name', '').strip()
    folder_color = _normalize_folder_color(request.form.get('color', '#6c757d'))
    parent_id = _parse_folder_id(request.form.get('parent_id'))

    if not folder_name:
        flash(translate('contacts.flash.folder_name_required'), 'danger')
        return redirect(url_for('contacts.index', **_index_url_kwargs(
            view=request.form.get('return_view'),
            team_id=request.form.get('return_team_id'),
            folder_id=_parse_folder_id(request.form.get('return_folder_id')),
        )))

    parent_folder = None
    if parent_id:
        parent_folder = ContactFolder.query.get(parent_id)
        if not parent_folder or not can_view_item(current_user, parent_folder, 'contacts'):
            flash(translate('contacts.flash.folder_not_found'), 'danger')
            return redirect(url_for('contacts.index'))
        folder_visibility, folder_team_id = _folder_scope(parent_folder)
    else:
        raw_visibility = (request.form.get('visibility') or '').strip()
        if not raw_visibility:
            return_view = (request.form.get('return_view') or '').strip()
            return_team = (request.form.get('return_team_id') or '').strip()
            if return_view == VISIBILITY_TEAM and return_team:
                raw_visibility = f'team:{return_team}'
            elif return_view in (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC):
                raw_visibility = return_view
        folder_visibility, folder_team_id = parse_visibility_value(raw_visibility, 'contacts', current_user)

    scope_query = ContactFolder.query.filter(ContactFolder.visibility == folder_visibility)
    if folder_visibility == VISIBILITY_TEAM and folder_team_id:
        scope_query = scope_query.filter(ContactFolder.team_id == folder_team_id)
    else:
        scope_query = scope_query.filter(ContactFolder.team_id.is_(None))
    if parent_folder:
        scope_query = scope_query.filter(ContactFolder.parent_id == parent_folder.id)
    else:
        scope_query = scope_query.filter(ContactFolder.parent_id.is_(None))
    max_position = scope_query.with_entities(db.func.max(ContactFolder.position)).scalar() or 0

    folder = ContactFolder(
        name=folder_name[:120],
        color=folder_color,
        parent_id=parent_folder.id if parent_folder else None,
        position=max_position + 1,
        visibility=folder_visibility,
        team_id=folder_team_id,
        created_by=current_user.id,
    )
    db.session.add(folder)
    db.session.commit()

    flash(translate('contacts.flash.folder_created', folder_name=folder.name), 'success')
    return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=folder.id)))


@contacts_bp.route('/folders/<int:folder_id>/update', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def update_folder(folder_id):
    """Rename folder, change color, parent folder, and/or visibility scope."""
    folder = ContactFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'contacts'):
        return _contacts_denied()

    folder_name = request.form.get('name', '').strip()
    if not folder_name:
        flash(translate('contacts.flash.folder_name_required'), 'danger')
        return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=folder.id)))

    folder.name = folder_name[:120]
    folder.color = _normalize_folder_color(request.form.get('color', folder.color))

    if 'parent_id' in request.form:
        new_parent_id = _parse_folder_id(request.form.get('parent_id'))
        if new_parent_id != folder.parent_id:
            if new_parent_id is None:
                folder.parent_id = None
            else:
                all_folders = _accessible_folders_query(current_user).all()
                by_id = {f.id: f for f in all_folders}
                target_parent = by_id.get(new_parent_id)
                if not target_parent or new_parent_id == folder.id or _is_descendant_folder(new_parent_id, folder.id, by_id):
                    flash(translate('contacts.flash.folder_invalid_parent'), 'danger')
                    return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=folder.id)))
                folder.parent_id = target_parent.id
                new_vis, new_tid = _folder_scope(target_parent)
                if (new_vis, new_tid) != _folder_scope(folder):
                    _update_subtree_visibility(folder, new_vis, new_tid)

    raw_visibility = (request.form.get('visibility') or '').strip()
    if raw_visibility and folder.parent_id is None:
        new_vis, new_team_id = parse_visibility_value(raw_visibility, 'contacts', current_user)
        if (new_vis, new_team_id) != _folder_scope(folder):
            _update_subtree_visibility(folder, new_vis, new_team_id)

    db.session.commit()
    flash(translate('contacts.flash.folder_updated', folder_name=folder.name), 'success')
    return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=folder.id)))


@contacts_bp.route('/folders/<int:folder_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def delete_folder(folder_id):
    """Delete folder; move child folders and contacts up to parent (or root)."""
    folder = ContactFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'contacts'):
        return _contacts_denied()

    folder_name = folder.name
    parent_id = folder.parent_id
    redirect_kwargs = _index_url_kwargs(folder=folder, folder_id=parent_id)

    ContactFolder.query.filter_by(parent_id=folder.id).update({'parent_id': parent_id})
    Contact.query.filter_by(folder_id=folder.id).update({'folder_id': parent_id})
    db.session.delete(folder)
    db.session.commit()

    flash(translate('contacts.flash.folder_deleted', folder_name=folder_name), 'success')
    return redirect(url_for('contacts.index', **redirect_kwargs))


@contacts_bp.route('/folders/<int:folder_id>/move-up', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def move_folder_up(folder_id):
    """Move folder one position up among siblings."""
    folder = ContactFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'contacts'):
        return _contacts_denied()
    previous_folder = _scope_folder_query(folder).filter(
        ContactFolder.position < folder.position
    ).order_by(ContactFolder.position.desc()).first()

    if previous_folder and can_edit_item(current_user, previous_folder, 'contacts'):
        folder.position, previous_folder.position = previous_folder.position, folder.position
        db.session.commit()

    return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=folder_id)))


@contacts_bp.route('/folders/<int:folder_id>/move-down', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def move_folder_down(folder_id):
    """Move folder one position down among siblings."""
    folder = ContactFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'contacts'):
        return _contacts_denied()
    next_folder = _scope_folder_query(folder).filter(
        ContactFolder.position > folder.position
    ).order_by(ContactFolder.position.asc()).first()

    if next_folder and can_edit_item(current_user, next_folder, 'contacts'):
        folder.position, next_folder.position = next_folder.position, folder.position
        db.session.commit()

    return redirect(url_for('contacts.index', **_index_url_kwargs(folder=folder, folder_id=folder_id)))


@contacts_bp.route('/move/<int:contact_id>', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def move_contact(contact_id):
    """Move a single contact into a folder or root."""
    contact = Contact.query.get_or_404(contact_id)
    if not can_edit_item(current_user, contact, 'contacts'):
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403

    data = request.get_json(silent=True) or {}
    folder_id = _parse_folder_id(data.get('folder_id'))
    if folder_id:
        folder = ContactFolder.query.get(folder_id)
        if not folder or not can_view_item(current_user, folder, 'contacts'):
            return jsonify({'success': False, 'error': translate('contacts.flash.folder_not_found')}), 404
        contact.folder_id = folder.id
        contact.visibility, contact.team_id = _folder_scope(folder)
    else:
        contact.folder_id = None

    db.session.commit()
    return jsonify({'success': True})


@contacts_bp.route('/api/bulk-move', methods=['POST'])
@login_required
@check_module_access('module_contacts')
def api_bulk_move():
    """Move multiple selected contacts into a folder or root."""
    if hasattr(current_user, 'is_guest') and current_user.is_guest:
        return jsonify({'success': False, 'error': translate('visibility.flash.access_denied')}), 403

    payload = request.get_json(silent=True) or {}
    ids = _parse_contact_ids(payload)
    if not ids:
        return jsonify({'success': False, 'error': translate('contacts.bulk.errors.none_selected')}), 400

    folder_id = _parse_folder_id(payload.get('folder_id'))
    target_folder = None
    if folder_id:
        target_folder = ContactFolder.query.get(folder_id)
        if not target_folder or not can_view_item(current_user, target_folder, 'contacts'):
            return jsonify({'success': False, 'error': translate('contacts.flash.folder_not_found')}), 404

    moved = 0
    for contact in Contact.query.filter(Contact.id.in_(ids)).all():
        if not can_view_item(current_user, contact, 'contacts') or not can_edit_item(current_user, contact, 'contacts'):
            continue
        if target_folder:
            contact.folder_id = target_folder.id
            contact.visibility, contact.team_id = _folder_scope(target_folder)
        else:
            contact.folder_id = None
        moved += 1

    db.session.commit()
    return jsonify({
        'success': moved > 0,
        'moved': moved,
        'message': translate('contacts.bulk.moved', count=moved),
    })
