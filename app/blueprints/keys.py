"""Key Management (Schlüssel- & Schließanlagenverwaltung) blueprint — public-only."""

from __future__ import annotations

from datetime import datetime
import os
import re

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from app import db
from app.models.key_management import (
    HANDOVER_TYPE_ISSUE,
    HANDOVER_TYPE_RETURN,
    KEY_STATUS_DEFECTIVE,
    KEY_STATUS_IN_VAULT,
    KEY_STATUS_ISSUED,
    KEY_STATUS_LOST,
    KEY_STATUSES,
    KeyFolder,
    KeyHandover,
    KeyHandoverItem,
    KeyItem,
    KeyPerson,
)
from app.models.user import User
from app.utils.access_control import check_module_access
from app.utils.i18n import translate
from app.utils.key_pdf import (
    get_keys_liability_notices,
    get_keys_return_notices,
    key_handover_upload_dir,
    save_key_handover_pdf,
)

keys_bp = Blueprint('keys', __name__, url_prefix='/keys')

_HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
_DATA_PNG_RE = re.compile(r'^data:image/png;base64,[A-Za-z0-9+/=\s]+$', re.IGNORECASE)


def _safe_color(raw: str | None) -> str:
    val = (raw or '').strip()
    return val if _HEX_COLOR_RE.match(val) else '#6c757d'


def _active_portal_users() -> list[User]:
    return (
        User.query.filter(
            User.is_active == True,  # noqa: E712
            ~User.is_guest,
            User.email != 'anonymous@system.local',
        )
        .order_by(User.last_name, User.first_name)
        .all()
    )


def _user_display_name(user: User) -> str:
    full = f'{user.first_name or ""} {user.last_name or ""}'.strip()
    return full or user.email


def _sidebar_context() -> dict:
    folders = KeyFolder.query.order_by(KeyFolder.position, KeyFolder.name).all()
    children_map: dict[int | None, list[KeyFolder]] = {}
    for folder in folders:
        children_map.setdefault(folder.parent_id, []).append(folder)
    return {
        'all_folders': folders,
        'folder_children_map': children_map,
        'portal_users': _active_portal_users(),
    }


def _next_protocol_number() -> str:
    year = datetime.utcnow().year
    prefix = f'KEY-{year}-'
    latest = (
        KeyHandover.query.filter(KeyHandover.protocol_number.like(f'{prefix}%'))
        .order_by(KeyHandover.id.desc())
        .first()
    )
    seq = 1
    if latest:
        try:
            seq = int(latest.protocol_number.rsplit('-', 1)[-1]) + 1
        except ValueError:
            seq = KeyHandover.query.count() + 1
    while True:
        candidate = f'{prefix}{seq:04d}'
        if not KeyHandover.query.filter_by(protocol_number=candidate).first():
            return candidate
        seq += 1


def _folder_descendant_ids(folder_id: int) -> set[int]:
    """Collect folder_id and all descendant folder IDs (cycle-safe)."""
    folders = KeyFolder.query.all()
    by_parent: dict[int | None, list[int]] = {}
    for f in folders:
        by_parent.setdefault(f.parent_id, []).append(f.id)
    result: set[int] = set()
    stack = [folder_id]
    while stack:
        curr = stack.pop()
        if curr in result:
            continue
        result.add(curr)
        stack.extend(by_parent.get(curr, []))
    return result


@keys_bp.route('/')
@login_required
@check_module_access('module_keys')
def index():
    """Personen-Ansicht (Standard): Personen mit Telefonnummer, gehaltenen Schlüsseln & PDFs."""
    q = (request.args.get('q') or '').strip()
    only_active = request.args.get('only_active') == '1'

    query = KeyPerson.query.options(
        joinedload(KeyPerson.held_keys),
        joinedload(KeyPerson.handovers),
        joinedload(KeyPerson.user),
    )
    if q:
        like = f'%{q}%'
        query = query.outerjoin(KeyItem, KeyItem.current_holder_id == KeyPerson.id).filter(
            or_(
                KeyPerson.full_name.ilike(like),
                KeyPerson.phone.ilike(like),
                KeyPerson.email.ilike(like),
                KeyPerson.role_or_org.ilike(like),
                KeyItem.serial_number.ilike(like),
                KeyItem.locking_authority.ilike(like),
            )
        ).distinct()

    persons = query.order_by(KeyPerson.full_name.asc()).all()
    if only_active:
        persons = [p for p in persons if p.held_keys]

    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'persons',
        'persons': persons,
        'search_query': q,
        'only_active': only_active,
    })
    return render_template('keys/index.html', **ctx)


@keys_bp.route('/person/<int:person_id>')
@login_required
@check_module_access('module_keys')
def person_detail(person_id: int):
    person = KeyPerson.query.options(
        joinedload(KeyPerson.held_keys).joinedload(KeyItem.folder),
        joinedload(KeyPerson.handovers).joinedload(KeyHandover.items),
        joinedload(KeyPerson.user),
    ).get_or_404(person_id)

    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'persons',
        'person': person,
    })
    return render_template('keys/person_detail.html', **ctx)


@keys_bp.route('/person/save', methods=['POST'])
@login_required
@check_module_access('module_keys')
def person_save():
    person_id = request.form.get('person_id', type=int)
    user_id = request.form.get('user_id', type=int) or None
    full_name = (request.form.get('full_name') or '').strip()
    phone = (request.form.get('phone') or '').strip()
    email = (request.form.get('email') or '').strip() or None
    role_or_org = (request.form.get('role_or_org') or '').strip() or None
    notes = (request.form.get('notes') or '').strip() or None
    next_url = request.form.get('next') or url_for('keys.index')

    if user_id:
        portal_user = User.query.get(user_id)
        if not portal_user:
            flash(translate('keys.errors.user_not_found'), 'danger')
            return redirect(next_url)
        if not full_name:
            full_name = _user_display_name(portal_user)
        if not email:
            email = portal_user.email
        if not phone and portal_user.phone:
            phone = portal_user.phone.strip()

    if not full_name or not phone:
        flash(translate('keys.errors.person_name_phone_required'), 'danger')
        return redirect(next_url)

    if person_id:
        person = KeyPerson.query.get_or_404(person_id)
    elif user_id:
        person = KeyPerson.query.filter_by(user_id=user_id).first()
        if not person:
            person = KeyPerson(user_id=user_id, created_by=current_user.id)
            db.session.add(person)
    else:
        person = KeyPerson(created_by=current_user.id)
        db.session.add(person)

    person.full_name = full_name
    person.phone = phone
    person.email = email
    person.role_or_org = role_or_org
    person.notes = notes
    db.session.commit()

    flash(translate('keys.flash.person_saved'), 'success')
    return redirect(url_for('keys.person_detail', person_id=person.id))


@keys_bp.route('/directory')
@login_required
@check_module_access('module_keys')
def directory():
    """Schlüsselverzeichnis im verschachtelten Ordnersystem."""
    folder_id = request.args.get('folder_id', type=int)
    status_filter = (request.args.get('status') or '').strip()
    q = (request.args.get('q') or '').strip()

    active_folder = KeyFolder.query.get_or_404(folder_id) if folder_id else None

    query = KeyItem.query.options(
        joinedload(KeyItem.folder),
        joinedload(KeyItem.current_holder),
    )
    if active_folder is not None:
        folder_ids = _folder_descendant_ids(active_folder.id)
        query = query.filter(KeyItem.folder_id.in_(folder_ids))
    if status_filter in KEY_STATUSES:
        query = query.filter(KeyItem.status == status_filter)
    if q:
        like = f'%{q}%'
        query = query.outerjoin(KeyPerson, KeyItem.current_holder_id == KeyPerson.id).filter(
            or_(
                KeyItem.locking_system_number.ilike(like),
                KeyItem.serial_number.ilike(like),
                KeyItem.type_number.ilike(like),
                KeyItem.tag_number.ilike(like),
                KeyItem.locking_authority.ilike(like),
                KeyItem.vault_location.ilike(like),
                KeyItem.description.ilike(like),
                KeyPerson.full_name.ilike(like),
                KeyPerson.phone.ilike(like),
            )
        )

    keys_list = query.order_by(KeyItem.serial_number.asc()).all()
    if active_folder is not None:
        child_folders = KeyFolder.query.filter_by(parent_id=active_folder.id).order_by(
            KeyFolder.position, KeyFolder.name
        ).all()
    else:
        child_folders = KeyFolder.query.filter(KeyFolder.parent_id.is_(None)).order_by(
            KeyFolder.position, KeyFolder.name
        ).all()

    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'directory',
        'active_folder': active_folder,
        'active_folder_id': active_folder.id if active_folder else None,
        'child_folders': child_folders,
        'keys_list': keys_list,
        'status_filter': status_filter,
        'search_query': q,
    })
    return render_template('keys/directory.html', **ctx)


@keys_bp.route('/folder/save', methods=['POST'])
@login_required
@check_module_access('module_keys')
def folder_save():
    folder_id = request.form.get('folder_id', type=int)
    name = (request.form.get('name') or '').strip()
    color = _safe_color(request.form.get('color'))
    description = (request.form.get('description') or '').strip() or None
    parent_id = request.form.get('parent_id', type=int) or None

    if not name:
        flash(translate('keys.errors.folder_name_required'), 'danger')
        return redirect(url_for('keys.directory', folder_id=parent_id))

    if folder_id:
        folder = KeyFolder.query.get_or_404(folder_id)
        if parent_id and parent_id in _folder_descendant_ids(folder.id):
            flash(translate('keys.errors.folder_cycle'), 'danger')
            return redirect(url_for('keys.directory', folder_id=folder.id))
    else:
        folder = KeyFolder(created_by=current_user.id)
        db.session.add(folder)

    folder.name = name[:120]
    folder.color = color
    folder.description = description
    folder.parent_id = parent_id
    db.session.commit()

    flash(translate('keys.flash.folder_saved'), 'success')
    return redirect(url_for('keys.directory', folder_id=folder.id))


@keys_bp.route('/folder/<int:folder_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_keys')
def folder_delete(folder_id: int):
    folder = KeyFolder.query.get_or_404(folder_id)
    parent_id = folder.parent_id
    KeyFolder.query.filter_by(parent_id=folder.id).update({'parent_id': parent_id})
    KeyItem.query.filter_by(folder_id=folder.id).update({'folder_id': parent_id})
    db.session.delete(folder)
    db.session.commit()
    flash(translate('keys.flash.folder_deleted'), 'success')
    return redirect(url_for('keys.directory', folder_id=parent_id))


@keys_bp.route('/item/new', methods=['GET'])
@login_required
@check_module_access('module_keys')
def item_new():
    """Separate page for creating a new key."""
    default_folder_id = request.args.get('folder_id', type=int)
    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'directory',
        'active_folder_id': default_folder_id,
        'item': None,
        'default_folder_id': default_folder_id,
    })
    return render_template('keys/item_form.html', **ctx)


@keys_bp.route('/item/<int:item_id>/edit', methods=['GET'])
@login_required
@check_module_access('module_keys')
def item_edit(item_id: int):
    """Separate page for editing an existing key."""
    item = KeyItem.query.get_or_404(item_id)
    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'directory',
        'active_folder_id': item.folder_id,
        'item': item,
        'default_folder_id': item.folder_id,
    })
    return render_template('keys/item_form.html', **ctx)


@keys_bp.route('/item/save', methods=['POST'])
@login_required
@check_module_access('module_keys')
def item_save():
    item_id = request.form.get('item_id', type=int)
    locking_system_number = (request.form.get('locking_system_number') or '').strip() or None
    serial_number = (request.form.get('serial_number') or '').strip()
    type_number = (request.form.get('type_number') or '').strip() or None
    tag_number = (request.form.get('tag_number') or '').strip() or None
    locking_authority = (request.form.get('locking_authority') or '').strip()
    description = (request.form.get('description') or '').strip() or None
    vault_location = (request.form.get('vault_location') or '').strip() or None
    folder_id = request.form.get('folder_id', type=int) or None
    new_folder_name = (request.form.get('new_folder_name') or '').strip()
    status = (request.form.get('status') or KEY_STATUS_IN_VAULT).strip()

    error_redirect = (
        request.form.get('next')
        or (url_for('keys.item_edit', item_id=item_id) if item_id else url_for('keys.item_new', folder_id=folder_id))
    )

    if not serial_number or not locking_authority:
        flash(translate('keys.errors.key_serial_authority_required'), 'danger')
        return redirect(error_redirect)

    dup_q = KeyItem.query.filter(db.func.lower(KeyItem.serial_number) == serial_number.lower())
    if item_id:
        dup_q = dup_q.filter(KeyItem.id != item_id)
    if dup_q.first():
        flash(translate('keys.errors.duplicate_serial'), 'danger')
        return redirect(error_redirect)

    if new_folder_name:
        new_folder = KeyFolder(
            name=new_folder_name[:120],
            parent_id=folder_id,
            created_by=current_user.id,
        )
        db.session.add(new_folder)
        db.session.flush()
        folder_id = new_folder.id

    if item_id:
        item = KeyItem.query.get_or_404(item_id)
    else:
        item = KeyItem(created_by=current_user.id, status=KEY_STATUS_IN_VAULT)
        db.session.add(item)

    item.locking_system_number = locking_system_number[:120] if locking_system_number else None
    item.serial_number = serial_number[:120]
    item.type_number = type_number[:80] if type_number else None
    item.tag_number = tag_number[:80] if tag_number else None
    item.locking_authority = locking_authority[:255]
    item.description = description
    item.vault_location = vault_location[:120] if vault_location else None
    item.folder_id = folder_id
    if item_id and status in KEY_STATUSES and item.status != KEY_STATUS_ISSUED:
        item.status = status
    db.session.commit()

    flash(translate('keys.flash.key_saved'), 'success')
    return redirect(url_for('keys.directory', folder_id=item.folder_id))


@keys_bp.route('/item/<int:item_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_keys')
def item_delete(item_id: int):
    item = KeyItem.query.get_or_404(item_id)
    folder_id = item.folder_id
    if item.status == KEY_STATUS_ISSUED:
        flash(translate('keys.errors.cannot_delete_issued'), 'danger')
        return redirect(url_for('keys.directory', folder_id=folder_id))
    db.session.delete(item)
    db.session.commit()
    flash(translate('keys.flash.key_deleted'), 'success')
    return redirect(url_for('keys.directory', folder_id=folder_id))


@keys_bp.route('/item/<int:item_id>/status', methods=['POST'])
@login_required
@check_module_access('module_keys')
def item_status(item_id: int):
    item = KeyItem.query.get_or_404(item_id)
    action = (request.form.get('action') or '').strip()
    next_url = request.form.get('next') or url_for('keys.directory', folder_id=item.folder_id)

    if action == 'mark_inventory':
        item.last_inventory_at = datetime.utcnow()
        item.last_inventory_by_id = current_user.id
        db.session.commit()
        flash(translate('keys.flash.inventory_marked'), 'success')
        return redirect(next_url)

    if action in (KEY_STATUS_IN_VAULT, KEY_STATUS_LOST, KEY_STATUS_DEFECTIVE):
        item.status = action
        if action == KEY_STATUS_IN_VAULT:
            item.current_holder_id = None
        db.session.commit()
        flash(translate('keys.flash.status_updated'), 'success')
        return redirect(next_url)

    flash(translate('keys.errors.invalid_action'), 'danger')
    return redirect(next_url)


@keys_bp.route('/handover/new', methods=['GET', 'POST'])
@login_required
@check_module_access('module_keys')
def handover_new():
    """Create a signed handover (issue) or return protocol with dual canvas signatures + FES PDF."""
    handover_type = request.values.get('type', HANDOVER_TYPE_ISSUE)
    if handover_type not in (HANDOVER_TYPE_ISSUE, HANDOVER_TYPE_RETURN):
        handover_type = HANDOVER_TYPE_ISSUE

    preselected_person_id = request.values.get('person_id', type=int)
    preselected_key_ids = set(request.values.getlist('key_ids', type=int))

    if request.method == 'POST':
        person_mode = request.form.get('person_mode', 'existing')
        person_id = request.form.get('person_id', type=int)
        portal_user_id = request.form.get('portal_user_id', type=int)
        ext_name = (request.form.get('ext_name') or '').strip()
        ext_phone = (request.form.get('ext_phone') or '').strip()
        ext_email = (request.form.get('ext_email') or '').strip() or None
        ext_role = (request.form.get('ext_role') or '').strip() or None
        portal_phone = (request.form.get('portal_phone') or '').strip()

        selected_key_ids = request.form.getlist('key_ids', type=int)
        notes = (request.form.get('notes') or '').strip() or None
        liability_accepted = request.form.get('liability_accepted') == 'on'
        recipient_sig = (request.form.get('recipient_signature') or '').strip()
        issuer_sig = (request.form.get('issuer_signature') or '').strip()

        def _fail(msg_key: str):
            flash(translate(msg_key), 'danger')
            return redirect(url_for('keys.handover_new', type=handover_type, person_id=person_id))

        if not selected_key_ids:
            return _fail('keys.errors.no_keys_selected')

        if not liability_accepted:
            return _fail(
                'keys.errors.liability_required'
                if handover_type == HANDOVER_TYPE_ISSUE
                else 'keys.errors.return_confirm_required'
            )

        if not _DATA_PNG_RE.match(recipient_sig) or not _DATA_PNG_RE.match(issuer_sig):
            return _fail('keys.errors.signatures_required')

        # Resolve or create KeyPerson (phone mandatory for everyone)
        person: KeyPerson | None = None
        if person_mode == 'existing' and person_id:
            person = KeyPerson.query.get(person_id)
            if not person:
                return _fail('keys.errors.person_not_found')
        elif person_mode == 'portal' and portal_user_id:
            u = User.query.get(portal_user_id)
            if not u:
                return _fail('keys.errors.user_not_found')
            person = KeyPerson.query.filter_by(user_id=u.id).first()
            phone_val = portal_phone or (person.phone if person else '') or (u.phone or '').strip()
            if not phone_val:
                return _fail('keys.errors.person_name_phone_required')
            if not person:
                person = KeyPerson(
                    user_id=u.id,
                    full_name=_user_display_name(u),
                    phone=phone_val,
                    email=u.email,
                    created_by=current_user.id,
                )
                db.session.add(person)
                db.session.flush()
            elif portal_phone and portal_phone != person.phone:
                person.phone = portal_phone
        elif person_mode == 'external':
            if not ext_name or not ext_phone:
                return _fail('keys.errors.person_name_phone_required')
            person = KeyPerson(
                full_name=ext_name,
                phone=ext_phone,
                email=ext_email,
                role_or_org=ext_role,
                created_by=current_user.id,
            )
            db.session.add(person)
            db.session.flush()
        else:
            return _fail('keys.errors.person_not_found')

        keys_to_process = KeyItem.query.filter(KeyItem.id.in_(selected_key_ids)).all()
        if len(keys_to_process) != len(set(selected_key_ids)):
            return _fail('keys.errors.key_not_found')

        for k in keys_to_process:
            if handover_type == HANDOVER_TYPE_ISSUE and k.status != KEY_STATUS_IN_VAULT:
                return _fail('keys.errors.key_not_in_vault')
            if handover_type == HANDOVER_TYPE_RETURN and (
                k.status != KEY_STATUS_ISSUED or k.current_holder_id != person.id
            ):
                return _fail('keys.errors.key_not_held_by_person')

        now = datetime.utcnow()
        handover = KeyHandover(
            protocol_number=_next_protocol_number(),
            handover_type=handover_type,
            person_id=person.id,
            issuer_user_id=current_user.id,
            issuer_name=_user_display_name(current_user),
            handover_date=now,
            notes=notes,
            liability_accepted=liability_accepted if handover_type == HANDOVER_TYPE_ISSUE else True,
            recipient_signature_b64=recipient_sig,
            issuer_signature_b64=issuer_sig,
        )
        db.session.add(handover)
        db.session.flush()

        for k in keys_to_process:
            cond = (request.form.get(f'condition_{k.id}') or '').strip() or None
            db.session.add(
                KeyHandoverItem(
                    handover_id=handover.id,
                    key_item_id=k.id,
                    serial_number_snapshot=k.serial_number,
                    locking_authority_snapshot=k.locking_authority,
                    locking_system_number_snapshot=k.locking_system_number,
                    type_number_snapshot=k.type_number,
                    tag_number_snapshot=k.tag_number,
                    vault_location_snapshot=k.vault_location,
                    description_snapshot=k.description,
                    condition_note=cond,
                )
            )
            if handover_type == HANDOVER_TYPE_ISSUE:
                k.status = KEY_STATUS_ISSUED
                k.current_holder_id = person.id
            else:
                k.status = KEY_STATUS_IN_VAULT
                k.current_holder_id = None

        db.session.flush()
        filename, cert_serial = save_key_handover_pdf(handover)
        handover.pdf_filename = filename
        handover.fes_cert_serial = cert_serial
        handover.fes_signed_at = now
        db.session.commit()

        flash(translate('keys.flash.handover_created', number=handover.protocol_number), 'success')
        return redirect(url_for('keys.person_detail', person_id=person.id))

    persons = KeyPerson.query.order_by(KeyPerson.full_name.asc()).all()
    if handover_type == HANDOVER_TYPE_RETURN and preselected_person_id:
        available_keys = (
            KeyItem.query.filter_by(status=KEY_STATUS_ISSUED, current_holder_id=preselected_person_id)
            .order_by(KeyItem.serial_number.asc())
            .all()
        )
    else:
        available_keys = (
            KeyItem.query.options(joinedload(KeyItem.folder))
            .filter_by(status=KEY_STATUS_IN_VAULT)
            .order_by(KeyItem.serial_number.asc())
            .all()
        )

    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'handover_new',
        'handover_type': handover_type,
        'persons': persons,
        'available_keys': available_keys,
        'preselected_person_id': preselected_person_id,
        'preselected_key_ids': preselected_key_ids,
        'issuer_display_name': _user_display_name(current_user),
        'liability_notices': get_keys_liability_notices(),
        'return_notices': get_keys_return_notices(),
    })
    return render_template('keys/handover_form.html', **ctx)


@keys_bp.route('/handovers')
@login_required
@check_module_access('module_keys')
def handovers():
    q = (request.args.get('q') or '').strip()
    type_filter = (request.args.get('type') or '').strip()

    query = KeyHandover.query.options(
        joinedload(KeyHandover.person),
        joinedload(KeyHandover.items),
    )
    if type_filter in (HANDOVER_TYPE_ISSUE, HANDOVER_TYPE_RETURN):
        query = query.filter(KeyHandover.handover_type == type_filter)
    if q:
        like = f'%{q}%'
        query = query.join(KeyPerson).outerjoin(KeyHandoverItem).filter(
            or_(
                KeyHandover.protocol_number.ilike(like),
                KeyPerson.full_name.ilike(like),
                KeyPerson.phone.ilike(like),
                KeyHandoverItem.serial_number_snapshot.ilike(like),
                KeyHandoverItem.locking_system_number_snapshot.ilike(like),
                KeyHandoverItem.type_number_snapshot.ilike(like),
                KeyHandoverItem.tag_number_snapshot.ilike(like),
            )
        ).distinct()

    rows = query.order_by(KeyHandover.handover_date.desc(), KeyHandover.id.desc()).all()
    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'handovers',
        'handovers': rows,
        'search_query': q,
        'type_filter': type_filter,
    })
    return render_template('keys/handovers.html', **ctx)


@keys_bp.route('/handovers/<int:handover_id>/pdf')
@login_required
@check_module_access('module_keys')
def handover_pdf(handover_id: int):
    handover = KeyHandover.query.get_or_404(handover_id)
    if not handover.pdf_filename:
        abort(404)
    upload_dir = key_handover_upload_dir()
    safe_name = os.path.basename(handover.pdf_filename)
    full_path = os.path.join(upload_dir, safe_name)
    if not os.path.isfile(full_path):
        abort(404)
    as_attach = request.args.get('download') == '1'
    return send_from_directory(
        upload_dir,
        safe_name,
        mimetype='application/pdf',
        as_attachment=as_attach,
        download_name=f'{handover.protocol_number}.pdf',
    )


@keys_bp.route('/inventory')
@login_required
@check_module_access('module_keys')
def inventory():
    """Inventur- & Verlust-/Defekt-Übersicht."""
    anomaly_keys = (
        KeyItem.query.options(joinedload(KeyItem.folder), joinedload(KeyItem.current_holder))
        .filter(KeyItem.status.in_([KEY_STATUS_LOST, KEY_STATUS_DEFECTIVE]))
        .order_by(KeyItem.updated_at.desc())
        .all()
    )
    issued_keys = (
        KeyItem.query.options(joinedload(KeyItem.folder), joinedload(KeyItem.current_holder))
        .filter(KeyItem.status == KEY_STATUS_ISSUED)
        .order_by(KeyItem.last_inventory_at.is_(None).desc(), KeyItem.last_inventory_at.asc(), KeyItem.serial_number.asc())
        .all()
    )
    ctx = _sidebar_context()
    ctx.update({
        'active_nav': 'inventory',
        'anomaly_keys': anomaly_keys,
        'issued_keys': issued_keys,
    })
    return render_template('keys/inventory.html', **ctx)


@keys_bp.route('/api/person-keys/<int:person_id>')
@login_required
@check_module_access('module_keys')
def api_person_keys(person_id: int):
    """JSON list of keys currently held by a person (used by return form)."""
    items = (
        KeyItem.query.filter_by(status=KEY_STATUS_ISSUED, current_holder_id=person_id)
        .order_by(KeyItem.serial_number.asc())
        .all()
    )
    return jsonify([
        {
            'id': k.id,
            'serial_number': k.serial_number,
            'tag_number': k.tag_number or '',
            'locking_authority': k.locking_authority,
        }
        for k in items
    ])
