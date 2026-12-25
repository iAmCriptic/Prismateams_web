"""Browse-Hot-Path for the files module."""

from flask import flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from app.models.file import File, Folder
from app.models.settings import SystemSettings
from app.models.user import User
from app.utils.access_control import check_module_access
from app.utils.file_storage_limits import get_global_max_file_size, resolve_limits_for_user
from app.utils.private_files import (
    can_edit_folder,
    can_view_folder,
    ensure_personal_root,
    ensure_team_root,
    folder_is_under_personal_root,
    get_user_accessible_folder_ids,
    is_private_folders_enabled,
    is_team_folders_enabled,
    is_public_folders_enabled,
    is_user_folder_restricted,
    list_folder_favorites,
    list_restricted_user_contents,
    list_view_contents,
    natural_name_key,
    normalize_view,
    parse_team_id,
    user_file_teams,
    user_may_use_file_team,
    _folder_is_team_space,
    _folder_team_id,
)


def register_browse_routes(files_bp):
    @files_bp.route('/', defaults={'folder_id': None}, endpoint='index')
    @files_bp.route('/folder/<int:folder_id>')
    @login_required
    @check_module_access('module_files')
    def browse_folder(folder_id=None):
        """Browse the files root or a specific folder."""
        from app.blueprints.files import FILES_BROWSE_PAGE_SIZE, _is_guest_user, _paginate_browse_items
        from app.utils.private_files import window_folders_then_files

        accessible_folder_ids = set()
        is_guest = _is_guest_user()
        is_folder_restricted = (not is_guest) and is_user_folder_restricted(current_user)
        from app.utils.nextcloud_settings import (
            can_access_nextcloud_public,
            get_files_storage_mode,
            get_nextcloud_team_mappings,
            get_team_nextcloud_mapping,
            is_nextcloud_active,
            is_nextcloud_private_enabled,
            is_portal_storage_active,
        )
        storage_mode = get_files_storage_mode()
        portal_storage_active = is_portal_storage_active()
        nc_active = is_nextcloud_active() and not is_guest and not is_folder_restricted

        private_enabled = is_private_folders_enabled() and not is_guest and not is_folder_restricted
        team_enabled = is_team_folders_enabled() and not is_guest and not is_folder_restricted
        public_enabled = is_public_folders_enabled() and not is_folder_restricted
        spaces_enabled = (private_enabled or team_enabled or nc_active)
        files_team_id = parse_team_id(request.args.get('team_id')) if (not is_guest and not is_folder_restricted) else None
        # Gäste und ordnerbeschränkte Portalbenutzer behalten die Root-Ansicht ohne Sidebar-Nav
        if is_guest or is_folder_restricted:
            files_view = None
        else:
            files_view = normalize_view(
                request.args.get('view'),
                private_enabled=private_enabled,
                team_enabled=team_enabled,
                public_enabled=public_enabled,
                user=current_user,
            )

        # Öffentliche / Team-Ordner landen ohne ?view= default in Ablage → kein Zugriff.
        if not is_guest and not is_folder_restricted and not request.args.get('view') and folder_id:
            target = Folder.query.get(folder_id)
            if target and target.deleted_at is None:
                if getattr(target, 'storage_backend', 'local') == 'nextcloud':
                    if target.space == 'team' and target.team_id:
                        return redirect(url_for('files.browse_folder', folder_id=folder_id, view='nc_team', team_id=target.team_id))
                    if target.space == 'personal':
                        return redirect(url_for('files.browse_folder', folder_id=folder_id, view='nc_ablage'))
                    return redirect(url_for('files.browse_folder', folder_id=folder_id, view='nc_public'))
                if team_enabled and _folder_is_team_space(target):
                    tid = _folder_team_id(target)
                    if tid:
                        return redirect(url_for('files.browse_folder', folder_id=folder_id, view='team', team_id=tid))
                if private_enabled and files_view == 'ablage':
                    personal_root = ensure_personal_root(current_user.id)
                    if not folder_is_under_personal_root(target, personal_root.id):
                        return redirect(url_for('files.browse_folder', folder_id=folder_id, view='public'))

        if files_view in ('team', 'nc_team'):
            if not files_team_id:
                files_team_id = parse_team_id(session.get('files_last_team_id'))
            valid_team = user_may_use_file_team(current_user, files_team_id)
            if files_view == 'nc_team' and valid_team:
                valid_team = bool(get_team_nextcloud_mapping(files_team_id))
            if not valid_team:
                flash('Sie haben keinen Zugriff auf diese Team-Ablage.', 'danger')
                fallback = 'ablage' if (private_enabled and portal_storage_active) else ('nc_ablage' if (nc_active and is_nextcloud_private_enabled()) else 'public')
                return redirect(url_for('files.index', view=fallback))

        if not is_guest and not is_folder_restricted and files_view:
            session['files_last_view'] = files_view
            session['files_last_folder_id'] = folder_id
            if files_view in ('team', 'nc_team') and files_team_id:
                session['files_last_team_id'] = files_team_id
            elif files_view not in ('team', 'nc_team'):
                session.pop('files_last_team_id', None)

        browse_offset = max(0, request.args.get('offset', 0, type=int) or 0)
        files_has_more = False
        files_total_count = 0
        browse_windowed = False

        # Gast-Accounts: Nur Freigabelinks anzeigen
        if is_guest:
            from app.utils.access_control import get_guest_accessible_items, get_guest_directly_shared_folders
            accessible_files, accessible_folders = get_guest_accessible_items(current_user)
            accessible_folder_ids = {folder.id for folder in accessible_folders}
        
            # Filtere nach aktuell angezeigtem Ordner
            current_folder = None
            if folder_id:
                # Prüfe ob Gast Zugriff auf diesen Ordner hat
                folder_with_access = next((f for f in accessible_folders if f.id == folder_id), None)
                if not folder_with_access:
                    flash('Sie haben keinen Zugriff auf diesen Ordner.', 'danger')
                    return redirect(url_for('files.index'))
                current_folder = folder_with_access
        
            # Zeige nur zugängliche Unterordner des aktuellen Ordners
            if folder_id:
                subfolders = [f for f in accessible_folders if f.parent_id == folder_id]
            else:
                # Root zeigt explizit freigegebene Ordner als Einstiegspunkte
                # sowie Fallback-Roots (wenn ein Parent nicht zugänglich ist).
                directly_shared_folders = get_guest_directly_shared_folders(current_user)
                root_like_folders = [
                    f for f in accessible_folders
                    if f.parent_id is None or f.parent_id not in accessible_folder_ids
                ]
                unique_folders = {}
                for folder in directly_shared_folders + root_like_folders:
                    unique_folders[folder.id] = folder
                subfolders = list(unique_folders.values())
        
            # Zeige nur zugängliche Dateien im aktuellen Ordner
            # (get_guest_accessible_items gibt bereits alle Dateien inkl. Unterordnern zurück)
            if folder_id:
                files = [f for f in accessible_files if f.folder_id == folder_id]
            else:
                # Root zeigt auch direkt freigegebene Dateien, wenn ihr Ordner nicht zugänglich ist
                files = [
                    f for f in accessible_files
                    if f.folder_id is None or f.folder_id not in accessible_folder_ids
                ]
        
            # Sortiere
            subfolders = sorted(subfolders, key=natural_name_key)
            files = sorted(files, key=natural_name_key)
            subfolders, files, files_has_more, files_total_count = _paginate_browse_items(
                subfolders, files, offset=browse_offset, limit=FILES_BROWSE_PAGE_SIZE,
            )
            browse_windowed = True
        elif is_folder_restricted:
            accessible_folder_ids = get_user_accessible_folder_ids(current_user)
            window_meta = {}
            current_folder, subfolders, files, _view_key = list_restricted_user_contents(
                folder_id,
                current_user,
                offset=browse_offset,
                limit=FILES_BROWSE_PAGE_SIZE,
                window_meta=window_meta,
            )
            if current_folder == 'forbidden':
                flash('Sie haben keinen Zugriff auf diesen Ordner.', 'danger')
                return redirect(url_for('files.index'))
            files_has_more = bool(window_meta.get('has_more'))
            files_total_count = int(window_meta.get('total') or 0)
            browse_windowed = True
        elif spaces_enabled:
            if files_view == 'ablage':
                ensure_personal_root(current_user.id)
            if files_view == 'team' and files_team_id:
                ensure_team_root(files_team_id, current_user.id)
            window_meta = {}
            result = list_view_contents(
                files_view,
                folder_id,
                current_user,
                team_id=files_team_id,
                offset=browse_offset,
                limit=FILES_BROWSE_PAGE_SIZE,
                window_meta=window_meta,
            )
            current_folder, subfolders, files, _view_key = result
            if current_folder == 'forbidden':
                flash('Sie haben keinen Zugriff auf diesen Ordner.', 'danger')
                view_kwargs = {'view': files_view}
                if files_view == 'team' and files_team_id:
                    view_kwargs['team_id'] = files_team_id
                return redirect(url_for('files.index', **view_kwargs))
            files_has_more = bool(window_meta.get('has_more'))
            files_total_count = int(window_meta.get('total') or 0)
            browse_windowed = True
        else:
            # Ohne Private-/Team-Ordner: Public-Baum + optional Papierkorb (Sidebar bleibt)
            current_folder = None
            if files_view == 'trash':
                folder_q = (
                    Folder.query.filter(
                        Folder.deleted_at.isnot(None),
                        Folder.created_by == current_user.id,
                        Folder.is_personal_root.is_(False),
                        Folder.is_team_root.is_(False),
                    )
                    .order_by(Folder.deleted_at.desc())
                )
                file_q = (
                    File.query.filter(
                        File.deleted_at.isnot(None),
                        File.uploaded_by == current_user.id,
                        File.is_current.is_(True),
                    )
                    .order_by(File.deleted_at.desc())
                )
            else:
                if folder_id:
                    current_folder = Folder.query.get_or_404(folder_id)
                    if current_folder.deleted_at is not None:
                        flash('Dieser Ordner wurde gelöscht.', 'warning')
                        return redirect(url_for('files.index', view=files_view or 'public'))
                    if (
                        (getattr(current_folder, 'space', None) or '') == 'team'
                        or getattr(current_folder, 'is_team_root', False)
                        or not can_view_folder(current_folder, current_user)
                    ):
                        flash('Sie haben keinen Zugriff auf diesen Ordner.', 'danger')
                        return redirect(url_for('files.index', view='public'))

                if folder_id:
                    folder_q = Folder.query.filter(
                        Folder.parent_id == folder_id,
                        Folder.deleted_at.is_(None),
                        Folder.is_personal_root.is_(False),
                        Folder.is_team_root.is_(False),
                    ).order_by(Folder.name)
                    file_q = File.query.filter(
                        File.folder_id == folder_id,
                        File.is_current.is_(True),
                        File.deleted_at.is_(None),
                    ).order_by(File.name)
                else:
                    folder_q = Folder.query.filter(
                        Folder.parent_id.is_(None),
                        Folder.deleted_at.is_(None),
                        Folder.is_personal_root.is_(False),
                        Folder.is_team_root.is_(False),
                        Folder.space != 'team',
                    ).order_by(Folder.name)
                    file_q = File.query.filter(
                        File.folder_id.is_(None),
                        File.is_current.is_(True),
                        File.deleted_at.is_(None),
                        File.space != 'team',
                    ).order_by(File.name)

            subfolders, files, files_has_more, files_total_count = window_folders_then_files(
                folder_q, file_q, browse_offset, FILES_BROWSE_PAGE_SIZE,
                natural_sort=(files_view != 'trash'),
            )
            browse_windowed = True

        if not browse_windowed:
            subfolders, files, files_has_more, files_total_count = _paginate_browse_items(
                subfolders, files, offset=browse_offset, limit=FILES_BROWSE_PAGE_SIZE,
            )

        # Build breadcrumbs starting from root to current folder
        breadcrumb_folders = []
        view_kwargs = {'view': files_view} if files_view else {}
        if files_view == 'team' and files_team_id:
            view_kwargs['team_id'] = files_team_id
        if current_folder and current_folder != 'forbidden':
            ancestors = []
            node = current_folder
            personal_root_id = None
            team_root_id = None
            if private_enabled and files_view == 'ablage':
                personal_root_id = ensure_personal_root(current_user.id).id
            if team_enabled and files_view == 'team' and files_team_id:
                team_root = ensure_team_root(files_team_id, current_user.id)
                team_root_id = team_root.id if team_root else None
            while node:
                if personal_root_id and node.id == personal_root_id:
                    break
                if team_root_id and node.id == team_root_id:
                    break
                if getattr(node, 'storage_backend', 'local') == 'nextcloud' and node.parent_id is None:
                    break
                ancestors.append(node)
                node = node.parent
            ancestors.reverse()
            if _is_guest_user() or is_folder_restricted:
                ancestors = [folder for folder in ancestors if folder.id in accessible_folder_ids]
            breadcrumb_folders = [
                {
                    'id': folder.id,
                    'name': folder.name,
                    'url': url_for('files.browse_folder', folder_id=folder.id, **view_kwargs)
                }
                for folder in ancestors
            ]

        # Feature flags
        dropbox_setting = SystemSettings.query.filter_by(key='files_dropbox_enabled').first()
        sharing_setting = SystemSettings.query.filter_by(key='files_sharing_enabled').first()
        files_dropbox_enabled = (dropbox_setting and str(dropbox_setting.value).lower() == 'true') or False
        files_sharing_enabled = (sharing_setting and str(sharing_setting.value).lower() == 'true') or False

        from app.utils.document_formats import get_create_type_map
        create_types = get_create_type_map()
    
        # Check ONLYOFFICE availability
        from app.utils.onlyoffice import is_onlyoffice_enabled
        onlyoffice_available = is_onlyoffice_enabled()

        file_preview_map = {}

        uploader_ids = {f.uploaded_by for f in files if f.uploaded_by}
        creator_ids = {folder.created_by for folder in subfolders if folder.created_by}
        user_ids = uploader_ids | creator_ids
        users_by_id = {
            u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()
        } if user_ids else {}

        root_url = url_for('files.index', **view_kwargs) if view_kwargs else url_for('files.index')

        folder_favorites = []
        favorite_folder_ids = set()
        if not is_guest and not is_folder_restricted:
            folder_favorites = list_folder_favorites(current_user, url_for)
            favorite_folder_ids = {f['id'] for f in folder_favorites}

        nav_teams = user_file_teams(current_user) if team_enabled else []
        nc_mappings = get_nextcloud_team_mappings() if nc_active else {}
        nc_nav_teams = [t for t in nav_teams if nc_mappings.get(t.id, {}).get('enabled')] if (nc_active and team_enabled) else []
        files_team_name = None
        if files_view in ('team', 'nc_team') and files_team_id:
            files_team_name = next((t.name for t in nav_teams if t.id == files_team_id), None)

        nc_private_enabled = nc_active and is_nextcloud_private_enabled() and private_enabled
        nc_public_enabled = nc_active and can_access_nextcloud_public(current_user, write=False)
        sidebar_order = session.get('files_sidebar_order')
        if not isinstance(sidebar_order, list) or set(sidebar_order) != {'portal', 'nextcloud'}:
            sidebar_order = ['portal', 'nextcloud']
        sidebar_collapsed = session.get('files_sidebar_collapsed')
        if not isinstance(sidebar_collapsed, dict):
            sidebar_collapsed = {'portal': False, 'nextcloud': False}

        from app.utils.webdav import is_webdav_enabled
        files_webdav_enabled = is_webdav_enabled()
        webdav_url = f"{request.url_root.rstrip('/')}/webdav"

        from app.utils.files_trash_retention import get_trash_retention_days
        files_trash_retention_days = get_trash_retention_days()

        files_can_create_in_current = True
        if is_folder_restricted:
            files_can_create_in_current = bool(
                current_folder
                and current_folder != 'forbidden'
                and can_edit_folder(current_folder, current_user)
            )

        return render_template(
            'files/index.html',
            files_folder_restricted=is_folder_restricted,
            files_can_create_in_current=files_can_create_in_current,
            current_folder=current_folder if current_folder != 'forbidden' else None,
            subfolders=subfolders,
            files=files,
            file_preview_map=file_preview_map,
            files_browse_offset=browse_offset,
            files_browse_next_offset=browse_offset + FILES_BROWSE_PAGE_SIZE,
            files_has_more=files_has_more,
            files_total_count=files_total_count,
            files_dropbox_enabled=files_dropbox_enabled,
            files_sharing_enabled=files_sharing_enabled,
            files_private_folders_enabled=private_enabled,
            files_team_folders_enabled=team_enabled,
            files_public_folders_enabled=public_enabled,
            files_webdav_enabled=files_webdav_enabled,
            webdav_url=webdav_url,
            files_nav_teams=nav_teams,
            files_nc_teams=nc_nav_teams,
            files_team_id=files_team_id,
            files_team_name=files_team_name,
            files_view=files_view,
            files_storage_mode=storage_mode,
            files_portal_storage_active=portal_storage_active,
            files_nextcloud_active=nc_active,
            files_nc_private_enabled=nc_private_enabled,
            files_nc_public_enabled=nc_public_enabled,
            files_sidebar_order=sidebar_order,
            files_sidebar_collapsed=sidebar_collapsed,
            current_view_is_nextcloud=bool(files_view and files_view.startswith('nc_')),
            create_types=create_types,
            onlyoffice_available=onlyoffice_available,
            breadcrumb_folders=breadcrumb_folders,
            users_by_id=users_by_id,
            files_root_url=root_url,
            is_trash_view=(files_view == 'trash'),
            folder_favorites=folder_favorites,
            favorite_folder_ids=favorite_folder_ids,
            files_max_upload_bytes=(
                resolve_limits_for_user(current_user.id)['max_file_size']
                if not is_guest else get_global_max_file_size()
            ),
            files_trash_retention_days=files_trash_retention_days,
        )

    @files_bp.route('/api/sidebar-prefs', methods=['POST'])
    @login_required
    @check_module_access('module_files')
    def api_sidebar_prefs():
        from flask import jsonify
        data = request.get_json(silent=True) or {}
        order = data.get('order')
        if isinstance(order, list) and set(order) == {'portal', 'nextcloud'}:
            session['files_sidebar_order'] = list(order)
        collapsed = data.get('collapsed')
        if isinstance(collapsed, dict):
            session['files_sidebar_collapsed'] = {
                'portal': bool(collapsed.get('portal', False)),
                'nextcloud': bool(collapsed.get('nextcloud', False)),
            }
        return jsonify({'success': True})


