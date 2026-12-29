"""Nextcloud WebDAV storage bridge, shadow-index sync, and cross-system locking."""

from __future__ import annotations

import logging
import mimetypes
import threading
import time
from datetime import datetime
from typing import Optional

from app import db
from app.models.file import File, Folder
from app.utils.cloud_import.nextcloud import NextcloudLockError, NextcloudProvider
from app.utils.integrations import get_nextcloud_credentials
from app.utils.nextcloud_settings import is_nextcloud_webdav_locks_enabled

logger = logging.getLogger(__name__)

# Short in-process TTL cache (folder_id:remote_dir -> timestamp) to avoid redundant PROPFINDs
_SYNC_CACHE: dict[str, float] = {}
_SYNC_TTL_SECONDS = 5.0
_FOLDER_SYNC_LOCKS: dict[str, threading.Lock] = {}
_FOLDER_SYNC_LOCK_GUARD = threading.Lock()
_ROOT_ENSURE_LOCK = threading.Lock()
_PORTAL_SYNC_CACHE: dict[int, float] = {}
_PORTAL_SYNC_TTL_SECONDS = 30.0
_PORTAL_SYNC_IN_PROGRESS: set[int] = set()
_PORTAL_SYNC_LOCK = threading.Lock()


def _get_folder_sync_lock(cache_key: str) -> threading.Lock:
    with _FOLDER_SYNC_LOCK_GUARD:
        lock = _FOLDER_SYNC_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _FOLDER_SYNC_LOCKS[cache_key] = lock
        return lock


def is_nextcloud_folder(folder: Folder | None) -> bool:
    return bool(folder is not None and getattr(folder, 'storage_backend', 'local') == 'nextcloud')


def is_nextcloud_file(file_obj: File | None) -> bool:
    return bool(file_obj is not None and getattr(file_obj, 'storage_backend', 'local') == 'nextcloud')


def get_portal_nextcloud_provider() -> NextcloudProvider:
    creds = get_nextcloud_credentials(include_password=True)
    return NextcloudProvider(
        server_url=creds.get('server_url') or '',
        username=creds.get('username') or '',
        app_password=creds.get('app_password') or '',
    )


def _norm_remote(path: str | None) -> str:
    return (path or '').strip('/')


def join_remote_path(base: str | None, name: str) -> str:
    b = _norm_remote(base)
    n = (name or '').strip('/')
    if not b:
        return n
    if not n:
        return b
    return f'{b}/{n}'


def invalidate_sync_cache(remote_dir: str | None = None) -> None:
    _PORTAL_SYNC_CACHE.clear()
    if remote_dir is None:
        _SYNC_CACHE.clear()
    else:
        norm = _norm_remote(remote_dir)
        for key in [k for k in _SYNC_CACHE if k == norm or k.endswith(f':{norm}')]:
            _SYNC_CACHE.pop(key, None)


def ensure_nextcloud_root_folder(
    *,
    space: str,
    user_id: int,
    remote_path: str,
    team_id: int | None = None,
    name: str | None = None,
    create_remote_if_missing: bool = False,
) -> Folder:
    """Find or create the DB shadow root Folder for a Nextcloud space."""
    norm = _norm_remote(remote_path)
    with _ROOT_ENSURE_LOCK:
        q = Folder.query.filter(
            Folder.storage_backend == 'nextcloud',
            Folder.space == space,
            Folder.parent_id.is_(None),
            Folder.deleted_at.is_(None),
        )
        if space == 'team' and team_id is not None:
            q = q.filter(Folder.team_id == int(team_id), Folder.is_team_root.is_(True))
        elif space == 'personal':
            q = q.filter(Folder.created_by == int(user_id), Folder.is_personal_root.is_(True))
        else:
            q = q.filter(Folder.is_personal_root.is_(False), Folder.is_team_root.is_(False), Folder.remote_path == norm)

        root = q.first()
        if root:
            if root.remote_path != norm:
                root.remote_path = norm
                db.session.flush()
            return root

        if create_remote_if_missing and norm:
            try:
                provider = get_portal_nextcloud_provider()
                provider.create_folder(norm)
            except Exception as exc:
                logger.warning('Could not ensure Nextcloud folder %s: %s', norm, exc)

        display_name = name or (norm.rsplit('/', 1)[-1] if norm else 'Nextcloud')
        root = Folder(
            name=display_name,
            parent_id=None,
            created_by=int(user_id),
            space=space,
            is_personal_root=(space == 'personal'),
            is_team_root=(space == 'team'),
            team_id=int(team_id) if (space == 'team' and team_id is not None) else None,
            storage_backend='nextcloud',
            remote_path=norm,
        )
        db.session.add(root)
        db.session.flush()
        return root


def _delete_shadow_folder_tree(folder_row: Folder) -> None:
    for child_dir in list(folder_row.subfolders):
        _delete_shadow_folder_tree(child_dir)
    db.session.delete(folder_row)


def _merge_duplicate_shadow_folders(rows: list[Folder]) -> Folder:
    """Keep one canonical Folder row and clean up duplicate alive shadow rows."""
    rows.sort(key=lambda f: (f.deleted_at is not None, f.id or 0))
    canonical = rows[0]
    dups = [r for r in rows[1:] if r.deleted_at is None]
    if not dups:
        return canonical

    from app.models.booking import BookingRequest
    from app.models.cloud_import import CloudImportJob
    from app.models.event import Event
    from app.models.file import FolderFavorite, UserFolderAccess

    for dup in dups:
        Event.query.filter(Event.folder_id == dup.id).update({'folder_id': canonical.id}, synchronize_session=False)
        BookingRequest.query.filter(BookingRequest.folder_id == dup.id).update(
            {'folder_id': canonical.id}, synchronize_session=False
        )
        CloudImportJob.query.filter(CloudImportJob.target_folder_id == dup.id).update(
            {'target_folder_id': canonical.id}, synchronize_session=False
        )
        for ufa in UserFolderAccess.query.filter(UserFolderAccess.folder_id == dup.id).all():
            exists = UserFolderAccess.query.filter_by(user_id=ufa.user_id, folder_id=canonical.id).first()
            if exists:
                db.session.delete(ufa)
            else:
                ufa.folder_id = canonical.id
        for fav in FolderFavorite.query.filter(FolderFavorite.folder_id == dup.id).all():
            exists = FolderFavorite.query.filter_by(user_id=fav.user_id, folder_id=canonical.id).first()
            if exists:
                db.session.delete(fav)
            else:
                fav.folder_id = canonical.id
        _delete_shadow_folder_tree(dup)
    return canonical


def _merge_duplicate_shadow_files(rows: list[File]) -> File:
    """Keep one canonical File row and clean up duplicate alive shadow rows."""
    rows.sort(key=lambda f: (f.deleted_at is not None, f.id or 0))
    canonical = rows[0]
    dups = [r for r in rows[1:] if r.deleted_at is None]
    if not dups:
        return canonical

    from app.models.file import FileEditLock, FileFavorite
    from app.models.onlyoffice_session import OnlyOfficeSession

    for dup in dups:
        OnlyOfficeSession.query.filter(OnlyOfficeSession.file_id == dup.id).update(
            {'file_id': canonical.id}, synchronize_session=False
        )
        for fav in FileFavorite.query.filter(FileFavorite.file_id == dup.id).all():
            exists = FileFavorite.query.filter_by(user_id=fav.user_id, file_id=canonical.id).first()
            if exists:
                db.session.delete(fav)
            else:
                fav.file_id = canonical.id
        for lock in FileEditLock.query.filter(FileEditLock.file_id == dup.id).all():
            exists = FileEditLock.query.filter_by(file_id=canonical.id).first()
            if exists:
                db.session.delete(lock)
            else:
                lock.file_id = canonical.id
        db.session.delete(dup)
    return canonical


def sync_folder_children(
    parent_folder: Folder,
    *,
    user_id: int,
    force: bool = False,
) -> None:
    """Synchronize direct children of a Nextcloud-backed Folder from WebDAV PROPFIND."""
    if not parent_folder or not is_nextcloud_folder(parent_folder):
        return
    remote_dir = _norm_remote(parent_folder.remote_path)
    cache_key = f'{parent_folder.id}:{remote_dir}'
    with _get_folder_sync_lock(cache_key):
        now_ts = time.monotonic()
        if not force and (now_ts - _SYNC_CACHE.get(cache_key, 0.0)) < _SYNC_TTL_SECONDS:
            return

        provider = get_portal_nextcloud_provider()
        entries = provider.list_children(remote_dir)
        _SYNC_CACHE[cache_key] = time.monotonic()

        folders_by_path: dict[str, list[Folder]] = {}
        for f in Folder.query.filter(
            Folder.parent_id == parent_folder.id,
            Folder.storage_backend == 'nextcloud',
        ).all():
            if f.remote_path is not None:
                folders_by_path.setdefault(_norm_remote(f.remote_path), []).append(f)

        files_by_path: dict[str, list[File]] = {}
        for f in File.query.filter(
            File.folder_id == parent_folder.id,
            File.storage_backend == 'nextcloud',
            File.is_current.is_(True),
        ).all():
            if f.remote_path is not None:
                files_by_path.setdefault(_norm_remote(f.remote_path), []).append(f)

        existing_folders: dict[str, Folder] = {
            rpath: (_merge_duplicate_shadow_folders(rows) if len(rows) > 1 else rows[0])
            for rpath, rows in folders_by_path.items()
        }
        existing_files: dict[str, File] = {
            rpath: (_merge_duplicate_shadow_files(rows) if len(rows) > 1 else rows[0])
            for rpath, rows in files_by_path.items()
        }

        seen_dirs: set[str] = set()
        seen_files: set[str] = set()

        for entry in entries:
            rpath = _norm_remote(entry.path or entry.id)
            if not rpath:
                continue
            if entry.is_dir:
                seen_dirs.add(rpath)
                row = existing_folders.get(rpath)
                if row is None:
                    now = datetime.utcnow()
                    row = Folder(
                        name=entry.name,
                        parent_id=parent_folder.id,
                        created_by=int(user_id),
                        space=parent_folder.space,
                        team_id=parent_folder.team_id,
                        storage_backend='nextcloud',
                        remote_path=rpath,
                        remote_etag=entry.etag or None,
                        remote_owner=entry.owner or None,
                        created_at=entry.created_at or now,
                        updated_at=entry.modified_at or entry.created_at or now,
                    )
                    db.session.add(row)
                    existing_folders[rpath] = row
                else:
                    # Keep portal trash state untouched until permanently deleted or restored
                    if row.name != entry.name:
                        row.name = entry.name
                    if entry.etag and row.remote_etag != entry.etag:
                        row.remote_etag = entry.etag
                    if entry.owner and row.remote_owner != entry.owner:
                        row.remote_owner = entry.owner
                    if entry.created_at and row.created_at != entry.created_at:
                        row.created_at = entry.created_at
                    if entry.modified_at and row.updated_at != entry.modified_at:
                        row.updated_at = entry.modified_at
            else:
                seen_files.add(rpath)
                row = existing_files.get(rpath)
                mime = entry.content_type or mimetypes.guess_type(entry.name)[0] or 'application/octet-stream'
                if row is None:
                    now = datetime.utcnow()
                    row = File(
                        name=entry.name,
                        original_name=entry.name,
                        folder_id=parent_folder.id,
                        uploaded_by=int(user_id),
                        file_path=f'nextcloud://{rpath}',
                        file_size=int(entry.size or 0),
                        mime_type=mime,
                        version_number=1,
                        is_current=True,
                        space=parent_folder.space,
                        team_id=parent_folder.team_id,
                        storage_backend='nextcloud',
                        remote_path=rpath,
                        remote_etag=entry.etag or None,
                        remote_owner=entry.owner or None,
                        created_at=entry.created_at or now,
                        updated_at=entry.modified_at or entry.created_at or now,
                    )
                    db.session.add(row)
                    existing_files[rpath] = row
                else:
                    if row.name != entry.name:
                        row.name = entry.name
                        row.original_name = entry.name
                    if int(entry.size or 0) != int(row.file_size or 0):
                        row.file_size = int(entry.size or 0)
                    if mime and row.mime_type != mime:
                        row.mime_type = mime
                    if entry.etag and row.remote_etag != entry.etag:
                        row.remote_etag = entry.etag
                        if not entry.modified_at:
                            row.updated_at = datetime.utcnow()
                    if entry.owner and row.remote_owner != entry.owner:
                        row.remote_owner = entry.owner
                    if entry.created_at and row.created_at != entry.created_at:
                        row.created_at = entry.created_at
                    if entry.modified_at and row.updated_at != entry.modified_at:
                        row.updated_at = entry.modified_at

        # Remove shadow rows that no longer exist on Nextcloud (and are not in portal trash)
        for rpath, row in existing_folders.items():
            if rpath not in seen_dirs and row.deleted_at is None:
                _delete_shadow_folder_tree(row)
        for rpath, row in existing_files.items():
            if rpath not in seen_files and row.deleted_at is None:
                db.session.delete(row)

        db.session.commit()


def sync_accessible_nextcloud_files(
    user,
    *,
    max_depth: int = 4,
    max_folders: int = 50,
    max_seconds: float | None = None,
    force: bool = False,
) -> None:
    """Sync accessible Nextcloud root folders and their subfolders into shadow tables."""
    if not user or not getattr(user, 'is_authenticated', False):
        return
    from app.utils.nextcloud_settings import (
        can_access_nextcloud_public,
        get_nextcloud_private_user_path,
        get_nextcloud_public_path,
        get_team_nextcloud_mapping,
        is_nextcloud_active,
        is_nextcloud_private_enabled,
    )
    if not is_nextcloud_active():
        return

    now_ts = time.monotonic()
    uid = int(user.id)
    with _PORTAL_SYNC_LOCK:
        if not force and (
            uid in _PORTAL_SYNC_IN_PROGRESS
            or (now_ts - _PORTAL_SYNC_CACHE.get(uid, 0.0)) < _PORTAL_SYNC_TTL_SECONDS
        ):
            return
        _PORTAL_SYNC_IN_PROGRESS.add(uid)

    deadline = (now_ts + max_seconds) if (max_seconds is not None and max_seconds > 0) else None
    try:
        from collections import deque
        from app.models.team import Team
        from app.utils.private_files import (
            is_private_folders_enabled,
            is_team_folders_enabled,
            user_file_teams,
        )
        from app.utils.user_content_access import (
            user_bypasses_content_restrictions,
            user_may_access_private,
            user_may_access_team,
        )

        roots: list[Folder] = []
        try:
            if is_nextcloud_private_enabled() and is_private_folders_enabled() and (
                user_bypasses_content_restrictions(user) or user_may_access_private(user)
            ):
                roots.append(
                    ensure_nextcloud_root_folder(
                        space='personal',
                        user_id=uid,
                        remote_path=get_nextcloud_private_user_path(user),
                        name='Meine Ablage',
                    )
                )
            if is_team_folders_enabled() and (
                user_bypasses_content_restrictions(user) or user_may_access_team(user)
            ):
                for team in user_file_teams(user):
                    mapping = get_team_nextcloud_mapping(team.id)
                    if not mapping:
                        continue
                    roots.append(
                        ensure_nextcloud_root_folder(
                            space='team',
                            user_id=uid,
                            remote_path=mapping['path'],
                            team_id=team.id,
                            name=team.name if getattr(team, 'name', None) else f'Team {team.id}',
                        )
                    )
            if can_access_nextcloud_public(user, write=False):
                roots.append(
                    ensure_nextcloud_root_folder(
                        space='public',
                        user_id=uid,
                        remote_path=get_nextcloud_public_path(),
                        name='Public',
                    )
                )
        except Exception as exc:
            logger.warning('Failed to resolve Nextcloud roots for user %s: %s', uid, exc)

        queue: deque[tuple[Folder, int]] = deque((r, 0) for r in roots if r is not None)
        visited: set[int] = set()
        synced_count = 0

        while queue and synced_count < max_folders:
            if deadline is not None and time.monotonic() >= deadline:
                break
            folder, depth = queue.popleft()
            if folder.id in visited or folder.deleted_at is not None:
                continue
            visited.add(folder.id)
            synced_count += 1
            try:
                sync_folder_children(folder, user_id=uid, force=force)
            except Exception as exc:
                logger.warning('Nextcloud sync failed for folder %s (%s): %s', folder.id, folder.remote_path, exc)
                continue

            if depth < max_depth:
                children = Folder.query.filter(
                    Folder.parent_id == folder.id,
                    Folder.storage_backend == 'nextcloud',
                    Folder.deleted_at.is_(None),
                ).all()
                for child in children:
                    if child.id not in visited:
                        queue.append((child, depth + 1))
    finally:
        with _PORTAL_SYNC_LOCK:
            _PORTAL_SYNC_CACHE[uid] = time.monotonic()
            _PORTAL_SYNC_IN_PROGRESS.discard(uid)


def read_file_bytes(file_obj: File) -> bytes:
    provider = get_portal_nextcloud_provider()
    return provider.download_bytes(_norm_remote(file_obj.remote_path))


def write_file_bytes(
    file_obj: File,
    data: bytes,
    *,
    content_type: str | None = None,
) -> str:
    provider = get_portal_nextcloud_provider()
    token = _active_token_for(file_obj)
    etag = provider.upload_bytes(
        _norm_remote(file_obj.remote_path),
        data,
        content_type=content_type or file_obj.mime_type,
        lock_token=token,
    )
    file_obj.file_size = len(data)
    file_obj.updated_at = datetime.utcnow()
    if etag:
        file_obj.remote_etag = etag
    db.session.commit()
    return etag


def create_nextcloud_folder(
    parent_folder: Folder,
    name: str,
    *,
    user_id: int,
) -> Folder:
    provider = get_portal_nextcloud_provider()
    rpath = join_remote_path(parent_folder.remote_path, name)
    provider.create_folder(rpath)
    invalidate_sync_cache(parent_folder.remote_path)
    existing = Folder.query.filter(
        Folder.parent_id == parent_folder.id,
        Folder.storage_backend == 'nextcloud',
        Folder.remote_path == rpath,
        Folder.deleted_at.is_(None),
    ).first()
    if existing is not None:
        return existing
    folder = Folder(
        name=name,
        parent_id=parent_folder.id,
        created_by=int(user_id),
        space=parent_folder.space,
        team_id=parent_folder.team_id,
        storage_backend='nextcloud',
        remote_path=rpath,
    )
    db.session.add(folder)
    db.session.commit()
    return folder


def upload_nextcloud_file(
    parent_folder: Folder,
    filename: str,
    data: bytes,
    *,
    user_id: int,
    mime_type: str | None = None,
    existing_file: File | None = None,
) -> File:
    provider = get_portal_nextcloud_provider()
    rpath = join_remote_path(parent_folder.remote_path, filename)
    mime = mime_type or mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    token = _active_token_for(existing_file) if existing_file else None
    etag = provider.upload_bytes(rpath, data, content_type=mime, lock_token=token)
    invalidate_sync_cache(parent_folder.remote_path)

    if existing_file is not None:
        existing_file.file_size = len(data)
        existing_file.mime_type = mime
        existing_file.remote_etag = etag or existing_file.remote_etag
        existing_file.updated_at = datetime.utcnow()
        existing_file.version_number = (existing_file.version_number or 1) + 1
        db.session.commit()
        return existing_file

    file_obj = File(
        name=filename,
        original_name=filename,
        folder_id=parent_folder.id,
        uploaded_by=int(user_id),
        file_path=f'nextcloud://{rpath}',
        file_size=len(data),
        mime_type=mime,
        version_number=1,
        is_current=True,
        space=parent_folder.space,
        team_id=parent_folder.team_id,
        storage_backend='nextcloud',
        remote_path=rpath,
        remote_etag=etag or None,
    )
    db.session.add(file_obj)
    db.session.commit()
    return file_obj


def rename_nextcloud_file(file_obj: File, new_name: str) -> None:
    provider = get_portal_nextcloud_provider()
    old_path = _norm_remote(file_obj.remote_path)
    parent_dir = old_path.rsplit('/', 1)[0] if '/' in old_path else ''
    new_path = join_remote_path(parent_dir, new_name)
    if new_path != old_path:
        provider.move_entry(old_path, new_path, lock_token=_active_token_for(file_obj))
        invalidate_sync_cache(parent_dir)
    file_obj.name = new_name
    file_obj.original_name = new_name
    file_obj.remote_path = new_path
    file_obj.file_path = f'nextcloud://{new_path}'
    file_obj.updated_at = datetime.utcnow()


def rename_nextcloud_folder(folder: Folder, new_name: str) -> None:
    provider = get_portal_nextcloud_provider()
    old_path = _norm_remote(folder.remote_path)
    parent_dir = old_path.rsplit('/', 1)[0] if '/' in old_path else ''
    new_path = join_remote_path(parent_dir, new_name)
    if new_path != old_path:
        provider.move_entry(old_path, new_path)
        invalidate_sync_cache(parent_dir)
        _update_descendant_remote_paths(folder, old_path, new_path)
    folder.name = new_name
    folder.remote_path = new_path
    folder.updated_at = datetime.utcnow()


def move_nextcloud_file(file_obj: File, dest_folder: Folder) -> None:
    provider = get_portal_nextcloud_provider()
    old_path = _norm_remote(file_obj.remote_path)
    new_path = join_remote_path(dest_folder.remote_path, file_obj.name)
    if new_path != old_path:
        provider.move_entry(old_path, new_path, lock_token=_active_token_for(file_obj))
        invalidate_sync_cache(old_path.rsplit('/', 1)[0] if '/' in old_path else '')
        invalidate_sync_cache(dest_folder.remote_path)
    file_obj.folder_id = dest_folder.id
    file_obj.space = dest_folder.space
    file_obj.team_id = dest_folder.team_id
    file_obj.remote_path = new_path
    file_obj.file_path = f'nextcloud://{new_path}'
    file_obj.updated_at = datetime.utcnow()


def move_nextcloud_folder(folder: Folder, dest_folder: Folder) -> None:
    provider = get_portal_nextcloud_provider()
    old_path = _norm_remote(folder.remote_path)
    new_path = join_remote_path(dest_folder.remote_path, folder.name)
    if new_path != old_path:
        provider.move_entry(old_path, new_path)
        invalidate_sync_cache(old_path.rsplit('/', 1)[0] if '/' in old_path else '')
        invalidate_sync_cache(dest_folder.remote_path)
        _update_descendant_remote_paths(folder, old_path, new_path)
    folder.parent_id = dest_folder.id
    folder.space = dest_folder.space
    folder.team_id = dest_folder.team_id
    folder.remote_path = new_path
    folder.updated_at = datetime.utcnow()


def _update_descendant_remote_paths(folder: Folder, old_prefix: str, new_prefix: str) -> None:
    old_slash = old_prefix.rstrip('/') + '/'
    for sub in Folder.query.filter(
        Folder.storage_backend == 'nextcloud',
        Folder.remote_path.like(f'{old_slash}%'),
    ).all():
        sub.remote_path = new_prefix.rstrip('/') + '/' + sub.remote_path[len(old_slash):]
    for f in File.query.filter(
        File.storage_backend == 'nextcloud',
        File.remote_path.like(f'{old_slash}%'),
    ).all():
        new_rp = new_prefix.rstrip('/') + '/' + f.remote_path[len(old_slash):]
        f.remote_path = new_rp
        f.file_path = f'nextcloud://{new_rp}'


def delete_nextcloud_file_permanently(file_obj: File) -> None:
    if not file_obj or not file_obj.remote_path:
        return
    provider = get_portal_nextcloud_provider()
    try:
        provider.delete_entry(_norm_remote(file_obj.remote_path), lock_token=_active_token_for(file_obj))
    except NextcloudLockError:
        raise
    except Exception as exc:
        logger.warning('Failed to delete Nextcloud file %s: %s', file_obj.remote_path, exc)
    invalidate_sync_cache(_norm_remote(file_obj.remote_path).rsplit('/', 1)[0] if '/' in _norm_remote(file_obj.remote_path) else '')


def delete_nextcloud_folder_permanently(folder: Folder) -> None:
    if not folder or not folder.remote_path:
        return
    provider = get_portal_nextcloud_provider()
    try:
        provider.delete_entry(_norm_remote(folder.remote_path))
    except Exception as exc:
        logger.warning('Failed to delete Nextcloud folder %s: %s', folder.remote_path, exc)
    invalidate_sync_cache(_norm_remote(folder.remote_path).rsplit('/', 1)[0] if '/' in _norm_remote(folder.remote_path) else '')


# ---------------------------------------------------------------------------
# Cross-system WebDAV Locking
# ---------------------------------------------------------------------------

def _active_token_for(file_obj: File | None) -> Optional[str]:
    if not file_obj or not file_obj.remote_lock_token:
        return None
    if file_obj.remote_lock_expires_at and file_obj.remote_lock_expires_at <= datetime.utcnow():
        return None
    return file_obj.remote_lock_token


def acquire_nextcloud_lock(file_obj: File, owner_label: str = 'PrismaTeams') -> tuple[bool, Optional[str]]:
    """Acquire or refresh a Nextcloud WebDAV LOCK for this file."""
    if not is_nextcloud_file(file_obj) or not is_nextcloud_webdav_locks_enabled():
        return True, None
    provider = get_portal_nextcloud_provider()
    rpath = _norm_remote(file_obj.remote_path)
    existing = _active_token_for(file_obj)
    if existing:
        try:
            expires_at = provider.refresh_lock(rpath, existing, timeout_seconds=300)
            file_obj.remote_lock_expires_at = expires_at
            db.session.commit()
            return True, None
        except NextcloudLockError as exc:
            owner = exc.owner or 'einem externen Nextcloud-Nutzer'
            return False, f'Die Datei ist aktuell in Nextcloud durch {owner} gesperrt.'
        except Exception:
            # Token might have expired on server; fall through to acquire fresh lock
            file_obj.remote_lock_token = None
            file_obj.remote_lock_expires_at = None

    try:
        token, expires_at = provider.lock_resource(rpath, owner=f'PrismaTeams ({owner_label})', timeout_seconds=300)
        file_obj.remote_lock_token = token
        file_obj.remote_lock_expires_at = expires_at
        db.session.commit()
        return True, None
    except NextcloudLockError as exc:
        owner = exc.owner or 'einem externen Nextcloud-Nutzer'
        return False, f'Die Datei wird aktuell in Nextcloud von {owner} bearbeitet.'
    except Exception as exc:
        logger.warning('Could not acquire Nextcloud WebDAV lock for %s: %s', rpath, exc)
        return True, None


def refresh_nextcloud_lock(file_obj: File) -> bool:
    if not is_nextcloud_file(file_obj) or not is_nextcloud_webdav_locks_enabled():
        return True
    token = _active_token_for(file_obj)
    if not token:
        return False
    provider = get_portal_nextcloud_provider()
    try:
        expires_at = provider.refresh_lock(_norm_remote(file_obj.remote_path), token, timeout_seconds=300)
        file_obj.remote_lock_expires_at = expires_at
        db.session.commit()
        return True
    except Exception as exc:
        logger.warning('Failed to refresh Nextcloud WebDAV lock for %s: %s', file_obj.remote_path, exc)
        return False


def release_nextcloud_lock_if_unused(file_obj: File) -> None:
    """Release Nextcloud WebDAV LOCK when no portal edit sessions remain."""
    if not is_nextcloud_file(file_obj) or not file_obj.remote_lock_token:
        return
    try:
        from app.utils import file_edit_lock as file_edit_lock_util
        from app.utils.onlyoffice_presence import cleanup_stale_sessions, presence_for_file_ids

        cleanup_stale_sessions()
        oo_active = bool(presence_for_file_ids([file_obj.id]).get(file_obj.id))
        md_active = file_edit_lock_util.get_active_lock(file_obj.id) is not None
        if oo_active or md_active:
            return
    except Exception:
        pass

    token = file_obj.remote_lock_token
    file_obj.remote_lock_token = None
    file_obj.remote_lock_expires_at = None
    db.session.commit()

    if not token:
        return
    try:
        provider = get_portal_nextcloud_provider()
        provider.unlock_resource(_norm_remote(file_obj.remote_path), token)
    except Exception as exc:
        logger.warning('Failed to unlock Nextcloud resource %s: %s', file_obj.remote_path, exc)
