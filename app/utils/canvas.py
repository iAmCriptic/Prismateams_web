"""Helpers for HyCanvas integration: presets, SSO/avatar sync, REST client & snapshots."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import threading
import time
import uuid
from typing import Any

import jwt
import requests
from flask import current_app, g, has_app_context, has_request_context, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from requests.adapters import HTTPAdapter
from sqlalchemy import create_engine, text
from sqlalchemy.orm import joinedload
from werkzeug.utils import secure_filename

logger = logging.getLogger(__name__)

AVATAR_TOKEN_SALT = 'canvas-avatar-token'
AVATAR_TOKEN_MAX_AGE = 365 * 86400
HYCANVAS_FULL_SYNC_TTL_SECONDS = 300
_HYCANVAS_SYNC_LOCK = threading.Lock()
_HYCANVAS_HTTP_ADAPTER = HTTPAdapter(pool_connections=10, pool_maxsize=20)
_HYCANVAS_SHARED_SESSION: requests.Session | None = None


def _get_shared_http_session() -> requests.Session:
    global _HYCANVAS_SHARED_SESSION
    if _HYCANVAS_SHARED_SESSION is None:
        sess = requests.Session()
        sess.mount('http://', _HYCANVAS_HTTP_ADAPTER)
        sess.mount('https://', _HYCANVAS_HTTP_ADAPTER)
        _HYCANVAS_SHARED_SESSION = sess
    return _HYCANVAS_SHARED_SESSION


def _new_pooled_session() -> requests.Session:
    sess = requests.Session()
    sess.mount('http://', _HYCANVAS_HTTP_ADAPTER)
    sess.mount('https://', _HYCANVAS_HTTP_ADAPTER)
    return sess

CANVAS_PRESET_CATEGORIES = [
    {
        'key': 'workspace',
        'label_key': 'canvas.create.cat.workspace',
        'items': [
            {'key': 'whiteboard', 'type': 'whiteboard', 'width': 1920, 'height': 1080, 'icon': 'bi-grid-1x2', 'label_key': 'canvas.preset.whiteboard'},
            {'key': 'sheet', 'type': 'sheet', 'width': 1280, 'height': 800, 'icon': 'bi-table', 'label_key': 'canvas.preset.sheet'},
        ],
    },
    {
        'key': 'presentation',
        'label_key': 'canvas.create.cat.presentation',
        'items': [
            {'key': 'presentation', 'type': 'presentation', 'width': 1920, 'height': 1080, 'icon': 'bi-easel', 'label_key': 'canvas.preset.presentation'},
            {'key': 'video', 'type': 'video', 'width': 1920, 'height': 1080, 'icon': 'bi-film', 'label_key': 'canvas.preset.video'},
        ],
    },
    {
        'key': 'documents',
        'label_key': 'canvas.create.cat.documents',
        'items': [
            {'key': 'a4_doc', 'type': 'doc', 'width': 1240, 'height': 1754, 'icon': 'bi-book', 'label_key': 'canvas.preset.a4_doc'},
            {'key': 'document', 'type': 'doc', 'width': 816, 'height': 1056, 'icon': 'bi-file-earmark-text', 'label_key': 'canvas.preset.document'},
            {'key': 'poster', 'type': 'graphic', 'width': 1080, 'height': 1350, 'icon': 'bi-file-earmark-richtext', 'label_key': 'canvas.preset.poster'},
            {'key': 'flyer', 'type': 'graphic', 'width': 816, 'height': 1056, 'icon': 'bi-file-earmark', 'label_key': 'canvas.preset.flyer'},
            {'key': 'business_card', 'type': 'graphic', 'width': 1050, 'height': 600, 'icon': 'bi-person-vcard', 'label_key': 'canvas.preset.business_card'},
        ],
    },
    {
        'key': 'web',
        'label_key': 'canvas.create.cat.web',
        'items': [
            {'key': 'banner', 'type': 'graphic', 'width': 1500, 'height': 500, 'icon': 'bi-aspect-ratio', 'label_key': 'canvas.preset.banner'},
            {'key': 'desktop_bg', 'type': 'graphic', 'width': 1920, 'height': 1080, 'icon': 'bi-display', 'label_key': 'canvas.preset.desktop_bg'},
            {'key': 'logo', 'type': 'graphic', 'width': 500, 'height': 500, 'icon': 'bi-image', 'label_key': 'canvas.preset.logo'},
        ],
    },
    {
        'key': 'social',
        'label_key': 'canvas.create.cat.social',
        'items': [
            {'key': 'ig_post', 'type': 'graphic', 'width': 1080, 'height': 1080, 'icon': 'bi-instagram', 'label_key': 'canvas.preset.ig_post'},
            {'key': 'ig_portrait', 'type': 'graphic', 'width': 1080, 'height': 1350, 'icon': 'bi-instagram', 'label_key': 'canvas.preset.ig_portrait'},
            {'key': 'ig_story', 'type': 'graphic', 'width': 1080, 'height': 1920, 'icon': 'bi-phone', 'label_key': 'canvas.preset.ig_story'},
            {'key': 'fb_post', 'type': 'graphic', 'width': 1200, 'height': 630, 'icon': 'bi-facebook', 'label_key': 'canvas.preset.fb_post'},
            {'key': 'li_post', 'type': 'graphic', 'width': 1200, 'height': 627, 'icon': 'bi-linkedin', 'label_key': 'canvas.preset.li_post'},
            {'key': 'yt_thumb', 'type': 'graphic', 'width': 1280, 'height': 720, 'icon': 'bi-youtube', 'label_key': 'canvas.preset.yt_thumb'},
        ],
    },
    {
        'key': 'custom',
        'label_key': 'canvas.create.cat.custom',
        'items': [
            {'key': 'custom', 'type': 'graphic', 'width': 1920, 'height': 1080, 'icon': 'bi-plus-square-dotted', 'label_key': 'canvas.preset.custom'},
        ],
    },
]

CANVAS_PRESET_MAP = {
    item['key']: item
    for cat in CANVAS_PRESET_CATEGORIES
    for item in cat['items']
}


def is_canvas_enabled() -> bool:
    return bool(current_app.config.get('HYCANVAS_ENABLED', True))


def get_hycanvas_browser_url() -> str:
    return (current_app.config.get('HYCANVAS_URL') or '/hycanvas').strip().rstrip('/')


def get_hycanvas_api_url() -> str:
    return (current_app.config.get('HYCANVAS_API_URL') or 'http://hycanvas:8005').strip().rstrip('/')


def get_hycanvas_status() -> tuple[bool, str | None]:
    """Return (is_active, version) for HyCanvas on the About/System page."""
    if not is_canvas_enabled():
        return False, None
    api_url = get_hycanvas_api_url()
    if not api_url:
        return False, None

    sess = _get_shared_http_session()
    reachable = False
    for path in ('/healthz', '/api/v1/health', '/health', '/api/v1/version', '/api/docs/openapi.json', '/'):
        if path == '/' and reachable:
            break
        try:
            resp = sess.get(f'{api_url}{path}', timeout=1.0)
            if resp.status_code < 500:
                reachable = True
            if resp.ok and resp.content:
                try:
                    data = resp.json()
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    nested = data.get('data') if isinstance(data.get('data'), dict) else {}
                    info = data.get('info') if isinstance(data.get('info'), dict) else {}
                    ver = (
                        data.get('version')
                        or nested.get('version')
                        or info.get('version')
                    )
                    if ver:
                        return True, str(ver).strip()
        except requests.RequestException:
            logger.debug('HyCanvas status check failed for %s%s', api_url, path, exc_info=True)
            if not reachable:
                break
        except Exception:
            logger.debug('HyCanvas status check failed for %s%s', api_url, path, exc_info=True)
    return reachable, None


def is_hycanvas_installed() -> bool:
    """Return True if HyCanvas is enabled, configured, and reachable."""
    installed, _ = get_hycanvas_status()
    return installed


def get_hycanvas_db_url() -> str | None:
    from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit
    from app.utils.env_file import read_env_var

    url = (
        current_app.config.get('HYCANVAS_DATABASE_URL')
        or os.environ.get('HYCANVAS_DATABASE_URL')
        or read_env_var('HYCANVAS_DATABASE_URL')
        or ''
    ).strip()

    if not url:
        # Fallback für native Ubuntu-Installation (Docker-Compose-Defaults für hycanvas-db)
        user = read_env_var('HYCANVAS_DB_USER') or 'hycanvas'
        password = read_env_var('HYCANVAS_DB_PASSWORD') or 'changeme-hycanvas-db'
        name = read_env_var('HYCANVAS_DB_NAME') or 'hycanvas'
        host = read_env_var('HYCANVAS_DB_HOST_BIND') or '127.0.0.1'
        if host == '0.0.0.0':
            host = '127.0.0.1'
        port = read_env_var('HYCANVAS_DB_HOST_PORT') or '5433'
        url = f'postgresql+pg8000://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{name}'
    else:
        if url.startswith('postgresql://'):
            url = 'postgresql+pg8000://' + url[len('postgresql://'):]
        elif url.startswith('postgres://'):
            url = 'postgresql+pg8000://' + url[len('postgres://'):]

        # Prisma-Parameter (?schema=public) entfernen, da pg8000 ihn nicht kennt
        parts = urlsplit(url)
        filtered_qs = [(k, v) for k, v in parse_qsl(parts.query) if k.lower() != 'schema']
        if len(filtered_qs) != len(parse_qsl(parts.query)):
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(filtered_qs), parts.fragment))

        # Falls Docker-Hostname außerhalb von Docker in .env steht, auf Host-Port umleiten
        in_docker = os.path.exists('/.dockerenv') or os.environ.get('PRISMATEAMS_IN_DOCKER') == '1'
        if not in_docker and '@hycanvas-db:' in url:
            host_port = read_env_var('HYCANVAS_DB_HOST_PORT') or '5433'
            url = url.replace('@hycanvas-db:5432', f'@127.0.0.1:{host_port}')

    return url


def _get_hycanvas_db_engine():
    db_url = get_hycanvas_db_url()
    if not db_url:
        return None
    engines = current_app.extensions.setdefault('hycanvas_db_engines', {})
    engine = engines.get(db_url)
    if engine is None:
        try:
            engine = create_engine(
                db_url,
                pool_pre_ping=True,
                pool_size=2,
                max_overflow=3,
                pool_recycle=1800,
            )
            engines[db_url] = engine
        except Exception as exc:
            logger.warning('HyCanvas DB engine creation failed: %s', exc)
            return None
    return engine


def _provision_hycanvas_user(user) -> None:
    """Create a HyCanvas user account via signup endpoint if it does not exist yet."""
    api_url = get_hycanvas_api_url()
    if not api_url or not user:
        return
    email, name, password = _hycanvas_user_credentials(user)
    if is_email_hycanvas_blocked(email):
        return
    _allow_hycanvas_portal_signup(email)
    sess = _get_shared_http_session()
    for endpoint in ('/api/v1/auth/signup', '/api/v1/auth/register'):
        try:
            reg = sess.post(
                f'{api_url}{endpoint}',
                json={'email': email, 'password': password, 'name': name},
                headers={'Accept': 'application/json'},
                timeout=4,
            )
            if reg.ok or reg.status_code in (400, 409):
                break
        except Exception:
            continue


def _get_hycanvas_avatar_col(conn) -> str | None:
    cache = current_app.extensions.setdefault('hycanvas_avatar_col_cache', {})
    if 'col' in cache:
        return cache['col']
    cols_rows = conn.execute(
        text(
            'SELECT column_name FROM information_schema.columns '
            "WHERE table_name = 'users' AND table_schema = current_schema()"
        )
    ).fetchall()
    user_cols = {r.column_name for r in cols_rows}
    avatar_col = next(
        (c for c in ('avatar_url', 'avatarUrl', 'avatar', 'image') if c in user_cols),
        None,
    )
    cache['col'] = avatar_col
    return avatar_col


def _get_hycanvas_lang_col(conn) -> str | None:
    cache = current_app.extensions.setdefault('hycanvas_lang_col_cache', {})
    if 'col' in cache:
        return cache['col']
    cols_rows = conn.execute(
        text(
            'SELECT column_name FROM information_schema.columns '
            "WHERE table_name = 'users' AND table_schema = current_schema()"
        )
    ).fetchall()
    user_cols = {r.column_name for r in cols_rows}
    lang_col = next(
        (c for c in ('locale', 'language', 'lang') if c in user_cols),
        None,
    )
    cache['col'] = lang_col
    return lang_col


def get_user_hycanvas_theme(user) -> str:
    return 'dark' if (getattr(user, 'dark_mode', False) or getattr(user, 'oled_mode', False)) else 'light'


def get_user_hycanvas_language(user) -> str:
    lang = (getattr(user, 'language', None) or 'de').strip().lower()
    return lang.split('-')[0].split('_')[0] or 'de'


def _sync_single_hycanvas_user(
    engine,
    user,
    email: str,
    hc_theme: str,
    hc_lang: str | None = None,
) -> None:
    """Fast-path: update only the current user's theme, language, verification and avatar."""
    with engine.begin() as conn:
        conn.execute(
            text(
                'UPDATE users '
                'SET theme = :theme, email_verified = true, updated_at = NOW() '
                'WHERE lower(email) = :email '
                'AND (theme IS DISTINCT FROM :theme OR email_verified = false)'
            ),
            {'email': email, 'theme': hc_theme},
        )
        if hc_lang:
            lang_col = _get_hycanvas_lang_col(conn)
            if lang_col:
                col_ident = f'"{lang_col}"' if lang_col != lang_col.lower() else lang_col
                conn.execute(
                    text(
                        f'UPDATE users '
                        f'SET {col_ident} = :lang, updated_at = NOW() '
                        f'WHERE lower(email) = :email AND {col_ident} IS DISTINCT FROM :lang'
                    ),
                    {'email': email, 'lang': hc_lang},
                )
        if has_request_context():
            avatar_col = _get_hycanvas_avatar_col(conn)
            if avatar_col:
                col_ident = f'"{avatar_col}"' if avatar_col != avatar_col.lower() else avatar_col
                u_avatar = get_user_avatar_external_url(user)
                conn.execute(
                    text(
                        f'UPDATE users '
                        f'SET {col_ident} = :avatar_url, updated_at = NOW() '
                        f'WHERE lower(email) = :email AND {col_ident} IS DISTINCT FROM :avatar_url'
                    ),
                    {'email': email, 'avatar_url': u_avatar},
                )


def sync_hycanvas_user_and_workspaces(user, *, force: bool = False) -> None:
    """Mark user email verified in HyCanvas and sync Teamportal Teams/Admins to HyCanvas workspaces."""
    if not user:
        return
    try:
        engine = _get_hycanvas_db_engine()
    except Exception as exc:
        logger.warning('HyCanvas DB engine init failed: %s', exc)
        return
    if engine is None:
        return

    email = (getattr(user, 'email', None) or f'user-{user.id}@portal.local').strip().lower()
    if is_email_hycanvas_blocked(email):
        return
    hc_theme = get_user_hycanvas_theme(user)
    hc_lang = get_user_hycanvas_language(user)

    ttl = int(current_app.config.get('HYCANVAS_SYNC_TTL_SECONDS', HYCANVAS_FULL_SYNC_TTL_SECONDS) or 0)
    now = time.monotonic()
    last_sync = float(current_app.extensions.get('hycanvas_last_full_sync', 0.0))

    if not force and ttl > 0 and (now - last_sync) < ttl:
        try:
            _sync_single_hycanvas_user(engine, user, email, hc_theme, hc_lang)
        except Exception as exc:
            logger.warning('HyCanvas single-user sync failed: %s', exc)
        return

    if not _HYCANVAS_SYNC_LOCK.acquire(blocking=False):
        # Another request is already running the full workspace sync; only update current user.
        try:
            _sync_single_hycanvas_user(engine, user, email, hc_theme, hc_lang)
        except Exception as exc:
            logger.warning('HyCanvas single-user sync failed: %s', exc)
        return

    try:
        from app.models.team import Team, TeamMember
        from app.models.user import User

        teams = Team.query.options(
            joinedload(Team.members).joinedload(TeamMember.user),
            joinedload(Team.leader),
        ).all()
        all_active_users = User.query.filter_by(is_active=True).all()
        active_users_by_email = {
            u.email.strip().lower(): u
            for u in all_active_users
            if getattr(u, 'email', None)
        }
        portal_admins = [u for u in all_active_users if getattr(u, 'is_admin', False)]
        admin_emails = {
            u.email.strip().lower()
            for u in portal_admins
            if getattr(u, 'email', None)
        }

        blocked_emails = get_hycanvas_blocked_emails()
        relevant_users_by_email: dict[str, Any] = {}
        if email not in blocked_emails:
            relevant_users_by_email[email] = user
        for adm in portal_admins:
            if getattr(adm, 'email', None):
                adm_email = adm.email.strip().lower()
                if adm_email not in blocked_emails:
                    relevant_users_by_email[adm_email] = adm
        for team in teams:
            if team.leader and getattr(team.leader, 'is_active', True) and getattr(team.leader, 'email', None):
                l_email = team.leader.email.strip().lower()
                if l_email not in blocked_emails:
                    relevant_users_by_email[l_email] = team.leader
            for tm in team.members or []:
                u = tm.user
                if u and getattr(u, 'is_active', True) and getattr(u, 'email', None):
                    u_email = u.email.strip().lower()
                    if u_email not in blocked_emails:
                        relevant_users_by_email[u_email] = u

        with engine.connect() as check_conn:
            existing_rows = check_conn.execute(
                text('SELECT lower(email) AS email FROM users')
            ).fetchall()
            existing_emails = {r.email for r in existing_rows}
            inv_rows = check_conn.execute(
                text(
                    'SELECT DISTINCT lower(email) AS email '
                    'FROM invitations '
                    'WHERE accepted_at IS NULL AND expires_at > NOW()'
                )
            ).fetchall()
            for inv_r in inv_rows:
                if inv_r.email in active_users_by_email:
                    relevant_users_by_email[inv_r.email] = active_users_by_email[inv_r.email]

        for u_email, u_obj in relevant_users_by_email.items():
            if u_email not in existing_emails:
                _provision_hycanvas_user(u_obj)

        with engine.begin() as conn:
            conn.execute(
                text(
                    'UPDATE users '
                    'SET theme = :theme, updated_at = NOW() '
                    'WHERE lower(email) = :email AND theme IS DISTINCT FROM :theme'
                ),
                {'email': email, 'theme': hc_theme},
            )
            if hc_lang:
                lang_col = _get_hycanvas_lang_col(conn)
                if lang_col:
                    col_ident = f'"{lang_col}"' if lang_col != lang_col.lower() else lang_col
                    conn.execute(
                        text(
                            f'UPDATE users '
                            f'SET {col_ident} = :lang, updated_at = NOW() '
                            f'WHERE lower(email) = :email AND {col_ident} IS DISTINCT FROM :lang'
                        ),
                        {'email': email, 'lang': hc_lang},
                    )
            conn.execute(
                text(
                    'UPDATE users '
                    'SET email_verified = true, updated_at = NOW() '
                    'WHERE email_verified = false AND lower(email) = ANY(:emails)'
                ),
                {'emails': list(relevant_users_by_email.keys())},
            )

            if has_request_context() and relevant_users_by_email:
                avatar_col = _get_hycanvas_avatar_col(conn)
                if avatar_col:
                    col_ident = f'"{avatar_col}"' if avatar_col != avatar_col.lower() else avatar_col
                    avatar_updates = [
                        {'email': u_email, 'avatar_url': get_user_avatar_external_url(u_obj)}
                        for u_email, u_obj in relevant_users_by_email.items()
                    ]
                    if avatar_updates:
                        conn.execute(
                            text(
                                f'UPDATE users '
                                f'SET {col_ident} = :avatar_url, updated_at = NOW() '
                                f'WHERE lower(email) = :email AND {col_ident} IS DISTINCT FROM :avatar_url'
                            ),
                            avatar_updates,
                        )

            rows = conn.execute(text('SELECT id::text AS id, lower(email) AS email FROM users')).fetchall()
            hc_users = {row.email: row.id for row in rows}
            if not hc_users:
                return

            first_admin_hc_id = next(
                (hc_users[e] for e in admin_emails if e in hc_users),
                None,
            )

            for team in teams:
                leader_email = (
                    (team.leader.email or '').strip().lower()
                    if team.leader and getattr(team.leader, 'is_active', True) and getattr(team.leader, 'email', None)
                    else ''
                )
                member_hc_ids = []
                for tm in team.members or []:
                    u = tm.user
                    if u and getattr(u, 'is_active', True) and getattr(u, 'email', None):
                        uid_val = hc_users.get(u.email.strip().lower())
                        if uid_val:
                            member_hc_ids.append(uid_val)

                owner_hc_id = (
                    hc_users.get(leader_email)
                    or (member_hc_ids[0] if member_hc_ids else None)
                    or first_admin_hc_id
                    or hc_users.get(email)
                )
                if not owner_hc_id:
                    continue

                slug = f'team-{team.id}'
                ws_row = conn.execute(
                    text(
                        'INSERT INTO workspaces (id, kind, name, slug, owner_id, created_at, updated_at) '
                        'VALUES (CAST(:id AS uuid), CAST(:kind AS "WorkspaceKind"), :name, :slug, CAST(:owner_id AS uuid), NOW(), NOW()) '
                        'ON CONFLICT (slug) DO UPDATE '
                        'SET name = EXCLUDED.name, owner_id = EXCLUDED.owner_id, updated_at = NOW() '
                        'RETURNING id::text AS id'
                    ),
                    {
                        'id': str(uuid.uuid4()),
                        'kind': 'TEAM',
                        'name': (team.name or f'Team {team.id}')[:100],
                        'slug': slug,
                        'owner_id': owner_hc_id,
                    },
                ).fetchone()
                if not ws_row:
                    continue
                ws_id = ws_row.id

                desired_roles: dict[str, str] = {}
                for tm in team.members or []:
                    u = tm.user
                    if not u or not getattr(u, 'is_active', True) or not getattr(u, 'email', None):
                        continue
                    hc_uid = hc_users.get(u.email.strip().lower())
                    if not hc_uid:
                        continue
                    if hc_uid == owner_hc_id:
                        desired_roles[hc_uid] = 'OWNER'
                    elif getattr(u, 'is_admin', False) or u.id == team.leader_id:
                        desired_roles[hc_uid] = 'ADMIN'
                    else:
                        desired_roles[hc_uid] = 'MEMBER'

                if leader_email and leader_email in hc_users:
                    l_uid = hc_users[leader_email]
                    desired_roles[l_uid] = 'OWNER' if l_uid == owner_hc_id else 'ADMIN'

                if desired_roles:
                    member_rows = [
                        {
                            'id': str(uuid.uuid4()),
                            'ws_id': ws_id,
                            'uid': hc_uid,
                            'role': role,
                            'status': 'ACTIVE',
                        }
                        for hc_uid, role in desired_roles.items()
                    ]
                    conn.execute(
                        text(
                            'INSERT INTO workspace_members (id, workspace_id, user_id, role, status, joined_at, created_at, updated_at) '
                            'VALUES (CAST(:id AS uuid), CAST(:ws_id AS uuid), CAST(:uid AS uuid), '
                            'CAST(:role AS "Role"), CAST(:status AS "MembershipStatus"), NOW(), NOW(), NOW()) '
                            'ON CONFLICT (workspace_id, user_id) DO UPDATE '
                            'SET role = EXCLUDED.role, status = EXCLUDED.status, updated_at = NOW()'
                        ),
                        member_rows,
                    )

                existing_members = conn.execute(
                    text(
                        'SELECT wm.user_id::text AS uid '
                        'FROM workspace_members wm '
                        'WHERE wm.workspace_id = CAST(:ws_id AS uuid)'
                    ),
                    {'ws_id': ws_id},
                ).fetchall()
                stale_uids = [m.uid for m in existing_members if m.uid not in desired_roles]
                if stale_uids:
                    conn.execute(
                        text(
                            'DELETE FROM workspace_members '
                            'WHERE workspace_id = CAST(:ws_id AS uuid) '
                            'AND user_id = ANY(CAST(:uids AS uuid[]))'
                        ),
                        {'ws_id': ws_id, 'uids': stale_uids},
                    )

            pending_invs = conn.execute(
                text(
                    'SELECT id::text AS inv_id, workspace_id::text AS ws_id, '
                    'lower(email) AS email, role::text AS role, invited_by_id::text AS invited_by_id '
                    'FROM invitations '
                    'WHERE accepted_at IS NULL AND expires_at > NOW()'
                )
            ).fetchall()
            for inv in pending_invs:
                if inv.email not in active_users_by_email:
                    continue
                hc_uid = hc_users.get(inv.email)
                if not hc_uid:
                    continue
                conn.execute(
                    text(
                        'INSERT INTO workspace_members (id, workspace_id, user_id, role, status, invited_by_id, joined_at, created_at, updated_at) '
                        'VALUES (CAST(:id AS uuid), CAST(:ws_id AS uuid), CAST(:uid AS uuid), '
                        'CAST(:role AS "Role"), CAST(:status AS "MembershipStatus"), CAST(:invited_by_id AS uuid), NOW(), NOW(), NOW()) '
                        'ON CONFLICT (workspace_id, user_id) DO UPDATE '
                        'SET status = EXCLUDED.status, updated_at = NOW()'
                    ),
                    {
                        'id': str(uuid.uuid4()),
                        'ws_id': inv.ws_id,
                        'uid': hc_uid,
                        'role': inv.role,
                        'status': 'ACTIVE',
                        'invited_by_id': inv.invited_by_id,
                    },
                )
                conn.execute(
                    text(
                        'UPDATE invitations SET accepted_at = NOW() '
                        'WHERE id = CAST(:inv_id AS uuid)'
                    ),
                    {'inv_id': inv.inv_id},
                )
        current_app.extensions['hycanvas_last_full_sync'] = time.monotonic()
    except Exception as exc:
        logger.warning('HyCanvas workspace/user sync failed: %s', exc)
    finally:
        _HYCANVAS_SYNC_LOCK.release()


def sign_canvas_avatar_token(user_id: int) -> str:
    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    return s.dumps({'uid': int(user_id)}, salt=AVATAR_TOKEN_SALT)


def load_canvas_avatar_user_id(token: str) -> int | None:
    if not token:
        return None
    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    try:
        data = s.loads(token, salt=AVATAR_TOKEN_SALT, max_age=AVATAR_TOKEN_MAX_AGE)
        return int(data['uid'])
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        return None


def get_user_avatar_external_url(user) -> str | None:
    if not user or not getattr(user, 'profile_picture', None):
        return None
    return url_for('canvas.avatar', token=sign_canvas_avatar_token(user.id), _external=True)


def build_hycanvas_sso_jwt(user) -> str | None:
    """Build a short-lived JWT signed with HYCANVAS_JWT_SECRET for seamless SSO."""
    secret = (current_app.config.get('HYCANVAS_JWT_SECRET') or '').strip()
    if not secret:
        return None
    now = int(time.time())
    hc_lang = get_user_hycanvas_language(user)
    payload = {
        'sub': str(user.id),
        'email': getattr(user, 'email', None) or f'user-{user.id}@portal.local',
        'name': getattr(user, 'full_name', None) or getattr(user, 'username', None) or f'User {user.id}',
        'avatar_url': get_user_avatar_external_url(user),
        'theme': get_user_hycanvas_theme(user),
        'locale': hc_lang,
        'language': hc_lang,
        'iat': now,
        'exp': now + 3600 * 8,
    }
    return jwt.encode(payload, secret, algorithm='HS256')


def _hycanvas_headers(user=None) -> dict[str, str]:
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    api_key = (current_app.config.get('HYCANVAS_API_KEY') or '').strip()
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    elif user is not None:
        token = build_hycanvas_sso_jwt(user)
        if token:
            headers['Authorization'] = f'Bearer {token}'
    return headers


def _hycanvas_user_credentials(user) -> tuple[str, str, str]:
    email = getattr(user, 'email', None) or f'user-{user.id}@portal.local'
    name = getattr(user, 'full_name', None) or getattr(user, 'username', None) or f'User {user.id}'
    secret = (current_app.config.get('SECRET_KEY') or 'prismateams-hycanvas').encode('utf-8')
    digest = hmac.new(secret, f'hycanvas:{user.id}:{email}'.encode('utf-8'), hashlib.sha256).hexdigest()
    password = f'{digest[:20]}!Aa1'
    return email, name, password


def authenticate_hycanvas_session(user) -> requests.Session | None:
    """
    Ensure user exists in HyCanvas and return an authenticated requests.Session
    holding HyCanvas's real session cookies (or None if HyCanvas is unreachable).
    Cached on flask.g for the duration of the current request to avoid duplicate logins.
    """
    api_url = get_hycanvas_api_url()
    if not api_url or not user:
        return None

    uid = getattr(user, 'id', None)
    if has_app_context() and uid is not None:
        g_cache = getattr(g, '_hycanvas_auth_sessions', None)
        if g_cache is not None and uid in g_cache:
            return g_cache[uid]

    email, name, password = _hycanvas_user_credentials(user)
    if is_email_hycanvas_blocked(email):
        return None
    sess = _new_pooled_session()
    sess.headers.update({'Accept': 'application/json'})

    try:
        resp = sess.post(
            f'{api_url}/api/v1/auth/login',
            json={'email': email, 'password': password},
            timeout=5,
        )
        if not resp.ok:
            _allow_hycanvas_portal_signup(email)
            for endpoint in ('/api/v1/auth/signup', '/api/v1/auth/register', '/api/v1/setup'):
                reg = sess.post(
                    f'{api_url}{endpoint}',
                    json={'email': email, 'password': password, 'name': name},
                    timeout=5,
                )
                if reg.ok:
                    break
            if not sess.cookies:
                sess.post(
                    f'{api_url}/api/v1/auth/login',
                    json={'email': email, 'password': password},
                    timeout=5,
                )

        if sess.cookies:
            sync_hycanvas_user_and_workspaces(user)
            avatar_url = get_user_avatar_external_url(user)
            hc_theme = get_user_hycanvas_theme(user)
            hc_lang = get_user_hycanvas_language(user)
            patch_payload: dict[str, Any] = {'name': name, 'theme': hc_theme}
            if avatar_url:
                patch_payload['avatar_url'] = avatar_url
                patch_payload['avatarUrl'] = avatar_url
            try:
                patch_resp = sess.patch(
                    f'{api_url}/api/v1/me',
                    json=patch_payload,
                    timeout=3,
                )
                if not patch_resp.ok:
                    logger.debug('HyCanvas PATCH /api/v1/me returned %s: %s', patch_resp.status_code, patch_resp.text[:200])
            except Exception as exc:
                logger.debug('HyCanvas PATCH /api/v1/me failed: %s', exc)
            if hc_lang:
                for lang_field in ('locale', 'language'):
                    try:
                        lang_resp = sess.patch(
                            f'{api_url}/api/v1/me',
                            json={lang_field: hc_lang},
                            timeout=2,
                        )
                        if lang_resp.ok:
                            break
                    except Exception:
                        pass
            if has_app_context() and uid is not None:
                g.setdefault('_hycanvas_auth_sessions', {})[uid] = sess
            return sess
    except Exception as exc:
        logger.debug('HyCanvas session auth skipped/failed: %s', exc)
    if has_app_context() and uid is not None:
        g.setdefault('_hycanvas_auth_sessions', {})[uid] = None
    return None


def hycanvas_create_design(
    *,
    title: str,
    design_type: str,
    width: int,
    height: int,
    user=None,
) -> str | None:
    """Create a design in HyCanvas and return its remote design_id (or None if offline)."""
    api_url = get_hycanvas_api_url()
    if not api_url:
        return None
    sess = authenticate_hycanvas_session(user)
    payload: dict[str, Any] = {
        'title': title,
        'type': design_type,
        'width': int(width),
        'height': int(height),
    }
    try:
        client = sess or _get_shared_http_session()
        resp = client.post(
            f'{api_url}/api/v1/designs',
            json=payload,
            headers=_hycanvas_headers(user) if sess is None else None,
            timeout=6,
        )
        if resp.ok:
            data = resp.json() if resp.content else {}
            design_id = data.get('id') or (data.get('data') or {}).get('id')
            if design_id:
                return str(design_id)
    except Exception as exc:
        logger.warning('HyCanvas create design failed: %s', exc)
    return None


def hycanvas_export_hyc(design_id: str, user=None) -> bytes | None:
    if not design_id:
        return None
    api_url = get_hycanvas_api_url()
    sess = authenticate_hycanvas_session(user)
    client = sess or _get_shared_http_session()
    headers = None if sess is not None else _hycanvas_headers(user)
    try:
        resp = client.get(
            f'{api_url}/api/v1/designs/{design_id}/file',
            headers=headers,
            timeout=10,
        )
        if resp.ok and resp.content:
            return resp.content
    except Exception as exc:
        logger.warning('HyCanvas .hyc export failed for %s: %s', design_id, exc)
    return None


def hycanvas_export_thumbnail(design_id: str, user=None) -> bytes | None:
    if not design_id:
        return None
    api_url = get_hycanvas_api_url()
    sess = authenticate_hycanvas_session(user)
    client = sess or _get_shared_http_session()
    headers = None if sess is not None else _hycanvas_headers(user)
    try:
        resp = client.get(
            f'{api_url}/api/v1/designs/{design_id}/render.png',
            params={'width': 640},
            headers=headers,
            timeout=10,
        )
        if resp.ok and resp.content:
            return resp.content
    except Exception as exc:
        logger.warning('HyCanvas thumbnail export failed for %s: %s', design_id, exc)
    return None


def hycanvas_delete_design(design_id: str, user=None) -> None:
    if not design_id:
        return
    api_url = get_hycanvas_api_url()
    try:
        _get_shared_http_session().delete(
            f'{api_url}/api/v1/designs/{design_id}',
            headers=_hycanvas_headers(user),
            timeout=5,
        )
    except Exception as exc:
        logger.warning('HyCanvas delete design failed for %s: %s', design_id, exc)


def get_hycanvas_embed_url(doc, user=None) -> str:
    base = get_hycanvas_browser_url()
    if doc.hycanvas_design_id:
        return f'{base}/design/{doc.hycanvas_design_id}'
    return f'{base}/'


def _canvas_upload_dir() -> str:
    root = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    path = os.path.join(root, 'canvas')
    os.makedirs(path, exist_ok=True)
    return path


def save_canvas_hyc_file(doc_id: int, name: str, raw_bytes: bytes) -> str:
    slug = secure_filename(re.sub(r'\s+', '_', name or 'canvas')) or 'canvas'
    filename = f'canvas_{doc_id}_{int(time.time())}_{slug[:40]}.hyc'
    full_path = os.path.join(_canvas_upload_dir(), filename)
    with open(full_path, 'wb') as fh:
        fh.write(raw_bytes)
    return full_path


def save_canvas_thumbnail(doc_id: int, raw_bytes: bytes) -> str:
    filename = f'canvas_{doc_id}_thumb.png'
    full_path = os.path.join(_canvas_upload_dir(), filename)
    with open(full_path, 'wb') as fh:
        fh.write(raw_bytes)
    return full_path


def remove_file_quietly(path: str | None) -> None:
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


SETTING_HYCANVAS_REGISTRATION = 'hycanvas_registration_enabled'
SETTING_HYCANVAS_BLOCKED_EMAILS = 'hycanvas_blocked_emails'
SETTING_HYCANVAS_BLOCKED_PW_HASHES = 'hycanvas_blocked_pw_hashes'
SETTING_HYCANVAS_QUOTA_MB = 'hycanvas_asset_quota_mb'
DEFAULT_HYCANVAS_QUOTA_BYTES = 1099511627776  # 1 TB
_HYCANVAS_LOCKED_PW_SENTINEL = '!PRISMATEAMS_BLOCKED!'


def is_hycanvas_registration_enabled() -> bool:
    """Gibt zurück, ob die öffentliche HyCanvas-Registrierung erlaubt ist (Standard: False)."""
    from app.utils.system_settings_cache import setting_bool
    return setting_bool(SETTING_HYCANVAS_REGISTRATION, default=False)


def set_hycanvas_registration_enabled(enabled: bool) -> None:
    """Aktiviert oder deaktiviert die öffentliche HyCanvas-Registrierung in SystemSettings & HyCanvas-DB."""
    from app import db
    from app.utils.bot_protection import upsert_setting
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    upsert_setting(
        SETTING_HYCANVAS_REGISTRATION,
        'true' if enabled else 'false',
        'HyCanvas öffentliche Registrierung erlaubt',
    )
    db.session.commit()
    invalidate_system_settings_cache()
    try:
        sync_hycanvas_registration_db_guard(bool(enabled))
    except Exception as exc:
        logger.debug('HyCanvas DB registration guard sync skipped: %s', exc)


def _get_hycanvas_blocked_pw_hashes() -> dict[str, str]:
    import json
    from app.utils.system_settings_cache import get_setting

    raw = get_setting(SETTING_HYCANVAS_BLOCKED_PW_HASHES)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if k and v}
    except Exception:
        pass
    return {}


def _save_hycanvas_blocked_pw_hashes(hashes: dict[str, str]) -> None:
    import json
    from app import db
    from app.utils.bot_protection import upsert_setting
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    upsert_setting(
        SETTING_HYCANVAS_BLOCKED_PW_HASHES,
        json.dumps(hashes),
        'Gesicherte Passwort-Hashes gesperrter HyCanvas-Accounts',
    )
    db.session.commit()
    invalidate_system_settings_cache()


def _ensure_hycanvas_guard_tables(conn) -> None:
    from sqlalchemy import text

    conn.execute(
        text(
            'CREATE TABLE IF NOT EXISTS _prismateams_allowed_signups ('
            'email TEXT PRIMARY KEY, '
            'expires_at TIMESTAMPTZ NOT NULL'
            ')'
        )
    )
    conn.execute(
        text(
            'CREATE TABLE IF NOT EXISTS _prismateams_blocked_emails ('
            'email TEXT PRIMARY KEY, '
            'blocked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()'
            ')'
        )
    )


def _allow_hycanvas_portal_signup(email: str) -> None:
    """Erlaubt die einmalige Portal-Provisionierung einer E-Mail trotz aktivem Postgres-Signup-Guard."""
    if not email:
        return
    try:
        engine = _get_hycanvas_db_engine()
        if engine is None:
            return
        with engine.begin() as conn:
            _ensure_hycanvas_guard_tables(conn)
            conn.execute(
                text(
                    'INSERT INTO _prismateams_allowed_signups (email, expires_at) '
                    "VALUES (:email, NOW() + INTERVAL '5 minutes') "
                    "ON CONFLICT (email) DO UPDATE SET expires_at = NOW() + INTERVAL '5 minutes'"
                ),
                {'email': email.strip().lower()},
            )
    except Exception as exc:
        logger.debug('HyCanvas allow portal signup skipped: %s', exc)


def sync_hycanvas_registration_db_guard(enabled: bool | None = None) -> bool:
    """Synchronisiert den Postgres-Trigger auf HyCanvas users, der öffentliche Registrierungen direkt blockiert."""
    if enabled is None:
        enabled = is_hycanvas_registration_enabled()
    engine = _get_hycanvas_db_engine()
    if engine is None:
        return False
    try:
        with engine.begin() as conn:
            tables = _hycanvas_tables(conn)
            if 'users' not in tables:
                return False
            _ensure_hycanvas_guard_tables(conn)
            if enabled:
                conn.execute(text('DROP TRIGGER IF EXISTS trg_prismateams_block_public_signup ON users'))
            else:
                conn.execute(
                    text(
                        'CREATE OR REPLACE FUNCTION _prismateams_guard_signup_insert() '
                        'RETURNS TRIGGER AS $$ '
                        'DECLARE allowed BOOLEAN; '
                        'BEGIN '
                        '  DELETE FROM _prismateams_allowed_signups WHERE expires_at <= NOW(); '
                        '  SELECT EXISTS('
                        '    SELECT 1 FROM _prismateams_allowed_signups '
                        '    WHERE email = lower(COALESCE(NEW.email, \'\')) AND expires_at > NOW()'
                        '  ) INTO allowed; '
                        '  IF allowed THEN '
                        '    DELETE FROM _prismateams_allowed_signups WHERE email = lower(COALESCE(NEW.email, \'\')); '
                        '    RETURN NEW; '
                        '  END IF; '
                        '  RAISE EXCEPTION \'Public registration is disabled by Prismateams\' USING ERRCODE = \'42501\'; '
                        'END; '
                        '$$ LANGUAGE plpgsql'
                    )
                )
                conn.execute(text('DROP TRIGGER IF EXISTS trg_prismateams_block_public_signup ON users'))
                conn.execute(
                    text(
                        'CREATE TRIGGER trg_prismateams_block_public_signup '
                        'BEFORE INSERT ON users '
                        'FOR EACH ROW EXECUTE FUNCTION _prismateams_guard_signup_insert()'
                    )
                )
        return True
    except Exception as exc:
        logger.debug('HyCanvas DB registration guard sync failed: %s', exc)
        return False


def _ensure_hycanvas_blocked_triggers(conn, tables: set[str], user_cols: set[str]) -> None:
    """Installiert Postgres-Trigger, die Login/Session-Erstellung & Passwort-Reset für gesperrte Accounts blockieren."""
    _ensure_hycanvas_guard_tables(conn)
    pw_col = next((c for c in ('password_hash', 'passwordHash', 'password') if c in user_cols), None)
    pw_ident = f'"{pw_col}"' if pw_col and pw_col != pw_col.lower() else pw_col

    update_conds: list[str] = []
    if pw_ident:
        update_conds.append(f'NEW.{pw_ident} IS DISTINCT FROM OLD.{pw_ident}')
    if 'email_verified' in user_cols:
        update_conds.append('NEW.email_verified IS TRUE')
    cond_sql = ' OR '.join(update_conds) if update_conds else 'FALSE'

    conn.execute(
        text(
            'CREATE OR REPLACE FUNCTION _prismateams_guard_blocked_user() '
            'RETURNS TRIGGER AS $$ '
            'BEGIN '
            '  IF EXISTS(SELECT 1 FROM _prismateams_blocked_emails WHERE email = lower(COALESCE(NEW.email, \'\'))) THEN '
            '    IF TG_OP = \'INSERT\' THEN '
            '      RAISE EXCEPTION \'Account is blocked by Prismateams\' USING ERRCODE = \'42501\'; '
            '    END IF; '
            f'    IF {cond_sql} THEN '
            '      RAISE EXCEPTION \'Account is blocked by Prismateams\' USING ERRCODE = \'42501\'; '
            '    END IF; '
            '  END IF; '
            '  RETURN NEW; '
            'END; '
            '$$ LANGUAGE plpgsql'
        )
    )
    conn.execute(text('DROP TRIGGER IF EXISTS trg_prismateams_block_locked_user ON users'))
    conn.execute(
        text(
            'CREATE TRIGGER trg_prismateams_block_locked_user '
            'BEFORE INSERT OR UPDATE ON users '
            'FOR EACH ROW EXECUTE FUNCTION _prismateams_guard_blocked_user()'
        )
    )

    conn.execute(
        text(
            'CREATE OR REPLACE FUNCTION _prismateams_guard_blocked_session() '
            'RETURNS TRIGGER AS $$ '
            'BEGIN '
            '  IF EXISTS('
            '    SELECT 1 FROM users u '
            '    JOIN _prismateams_blocked_emails b ON b.email = lower(COALESCE(u.email, \'\')) '
            '    WHERE u.id = NEW.user_id'
            '  ) THEN '
            '    RAISE EXCEPTION \'Account is blocked by Prismateams\' USING ERRCODE = \'42501\'; '
            '  END IF; '
            '  RETURN NEW; '
            'END; '
            '$$ LANGUAGE plpgsql'
        )
    )
    for sess_tbl in ('sessions', 'refresh_tokens'):
        if sess_tbl in tables:
            s_cols = _hycanvas_table_columns(conn, sess_tbl)
            if 'user_id' in s_cols:
                trig_name = f'trg_prismateams_block_{sess_tbl}'
                conn.execute(text(f'DROP TRIGGER IF EXISTS {trig_name} ON "{sess_tbl}"'))
                conn.execute(
                    text(
                        f'CREATE TRIGGER {trig_name} '
                        f'BEFORE INSERT ON "{sess_tbl}" '
                        'FOR EACH ROW EXECUTE FUNCTION _prismateams_guard_blocked_session()'
                    )
                )


_QUOTA_UNITS: dict[str, int] = {
    'MB': 1024 * 1024,
    'GB': 1024 * 1024 * 1024,
    'TB': 1024 * 1024 * 1024 * 1024,
    'PB': 1024 * 1024 * 1024 * 1024 * 1024,
}


def get_hycanvas_asset_quota_bytes() -> int:
    """Liest das konfigurierte HyCanvas-Speicherlimit in Bytes (aus SystemSettings oder .env)."""
    from app.utils.env_file import read_env_var
    from app.utils.system_settings_cache import get_setting

    raw_bytes = read_env_var('HYCANVAS_ASSET_QUOTA_BYTES')
    if raw_bytes:
        try:
            b = int(raw_bytes)
            if b >= 0:
                return b
        except (TypeError, ValueError):
            pass

    db_val = get_setting(SETTING_HYCANVAS_QUOTA_MB)
    if db_val:
        try:
            parsed = int(db_val)
            if parsed >= 0:
                return parsed * _QUOTA_UNITS['MB']
        except (TypeError, ValueError):
            pass

    return DEFAULT_HYCANVAS_QUOTA_BYTES


def get_hycanvas_asset_quota_mb() -> int:
    """Liest das konfigurierte HyCanvas-Speicherlimit in MB."""
    b = get_hycanvas_asset_quota_bytes()
    return max(1, b // _QUOTA_UNITS['MB']) if b > 0 else 0


def get_hycanvas_asset_quota_display() -> tuple[int, str]:
    """Gibt (Wert, Einheit) für das Speicherlimit in MB/GB/TB/PB zurück."""
    total_bytes = get_hycanvas_asset_quota_bytes()
    if total_bytes <= 0:
        return 0, 'GB'
    for unit in ('PB', 'TB', 'GB', 'MB'):
        factor = _QUOTA_UNITS[unit]
        if total_bytes >= factor and total_bytes % factor == 0:
            return total_bytes // factor, unit
    return max(1, total_bytes // _QUOTA_UNITS['MB']), 'MB'


def set_hycanvas_asset_quota(value: int, unit: str = 'MB') -> bool:
    """Speichert das HyCanvas-Speicherlimit (MB/GB/TB/PB) in SystemSettings und als HYCANVAS_ASSET_QUOTA_BYTES in .env."""
    from app import db
    from app.utils.bot_protection import upsert_setting
    from app.utils.env_file import update_env_vars
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    unit_key = str(unit or 'MB').strip().upper()
    factor = _QUOTA_UNITS.get(unit_key, _QUOTA_UNITS['MB'])
    safe_val = max(0, int(value))
    quota_bytes = safe_val * factor
    quota_mb = quota_bytes // _QUOTA_UNITS['MB']
    upsert_setting(
        SETTING_HYCANVAS_QUOTA_MB,
        str(quota_mb),
        'HyCanvas Asset-Speicherlimit in MB',
    )
    db.session.commit()
    invalidate_system_settings_cache()
    return update_env_vars({'HYCANVAS_ASSET_QUOTA_BYTES': str(quota_bytes)})


def set_hycanvas_asset_quota_mb(quota_mb: int) -> bool:
    """Speichert das HyCanvas-Speicherlimit in MB."""
    return set_hycanvas_asset_quota(quota_mb, 'MB')


def restart_hycanvas_container() -> tuple[bool, str]:
    """Startet den HyCanvas-Container per docker compose up -d --force-recreate hycanvas neu."""
    import shutil
    import subprocess

    docker_bin = shutil.which('docker') or ('/usr/bin/docker' if os.path.exists('/usr/bin/docker') else None)
    if not docker_bin:
        return False, 'Docker CLI nicht gefunden (läuft Prismateams im Container ohne Docker-Socket?)'

    project_root = os.path.dirname(current_app.root_path)
    commands: list[list[str]] = [
        [docker_bin, 'compose', 'up', '-d', '--force-recreate', 'hycanvas'],
    ]
    sudo_bin = shutil.which('sudo') or ('/usr/bin/sudo' if os.path.exists('/usr/bin/sudo') else None)
    if sudo_bin:
        commands.append([sudo_bin, '-n', docker_bin, 'compose', 'up', '-d', '--force-recreate', 'hycanvas'])

    errors: list[str] = []
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd,
                cwd=project_root,
                capture_output=True,
                text=True,
                timeout=90,
            )
            if proc.returncode == 0:
                return True, ''
            msg = (proc.stderr or proc.stdout or f'Exit {proc.returncode}').strip()
            if msg:
                errors.append(msg)
        except Exception as exc:
            errors.append(str(exc))

    combined = errors[0] if errors else 'Unbekannter Fehler'
    if 'permission denied' in combined.lower():
        combined += ' (Tipp: sudo usermod -aG docker <service-user> && sudo systemctl restart teamportal)'
    return False, combined


def get_hycanvas_blocked_emails() -> set[str]:
    """Gibt die Menge der für HyCanvas gesperrten E-Mail-Adressen (kleingeschrieben) zurück."""
    import json
    from app.utils.system_settings_cache import get_setting

    raw = get_setting(SETTING_HYCANVAS_BLOCKED_EMAILS)
    if not raw:
        return set()
    try:
        items = json.loads(raw)
        if isinstance(items, list):
            return {str(x).strip().lower() for x in items if str(x).strip()}
    except Exception:
        pass
    return set()


def _save_hycanvas_blocked_emails(emails: set[str]) -> None:
    import json
    from app import db
    from app.utils.bot_protection import upsert_setting
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    sorted_list = sorted({e.strip().lower() for e in emails if e and e.strip()})
    upsert_setting(
        SETTING_HYCANVAS_BLOCKED_EMAILS,
        json.dumps(sorted_list),
        'Gesperrte HyCanvas-E-Mail-Adressen',
    )
    db.session.commit()
    invalidate_system_settings_cache()


def is_email_hycanvas_blocked(email: str | None) -> bool:
    if not email:
        return False
    return email.strip().lower() in get_hycanvas_blocked_emails()


def _hycanvas_table_columns(conn, table_name: str) -> set[str]:
    from sqlalchemy import text
    rows = conn.execute(
        text(
            'SELECT column_name FROM information_schema.columns '
            "WHERE table_schema = 'public' AND table_name = :t"
        ),
        {'t': table_name},
    ).fetchall()
    return {str(r[0]) for r in rows}


def _hycanvas_tables(conn) -> set[str]:
    from sqlalchemy import text
    rows = conn.execute(
        text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
    ).fetchall()
    return {str(r[0]) for r in rows}


def _set_portal_canvas_access(email: str, allowed: bool) -> None:
    """Aktualisiert die module_canvas-Berechtigung für einen passenden Portal-Benutzer."""
    from sqlalchemy import func
    from app import db
    from app.models.role import UserModuleRole
    from app.models.user import User

    user = User.query.filter(func.lower(User.email) == email.strip().lower()).first()
    if not user:
        return
    role = UserModuleRole.query.filter_by(user_id=user.id, module_key='module_canvas').first()
    if role:
        role.has_access = bool(allowed)
    else:
        db.session.add(UserModuleRole(user_id=user.id, module_key='module_canvas', has_access=bool(allowed)))
    db.session.commit()


def _hycanvas_fk_references(conn, target_table: str) -> list[tuple[str, str, bool]]:
    """Gibt alle (table_name, column_name, is_nullable) im Schema public zurück, die target_table referenzieren."""
    from sqlalchemy import text

    rows = conn.execute(
        text(
            'SELECT kcu.table_name, kcu.column_name, col.is_nullable '
            'FROM information_schema.table_constraints tc '
            'JOIN information_schema.key_column_usage kcu '
            '  ON tc.constraint_name = kcu.constraint_name '
            ' AND tc.table_schema = kcu.table_schema '
            'JOIN information_schema.constraint_column_usage ccu '
            '  ON ccu.constraint_name = tc.constraint_name '
            ' AND ccu.table_schema = tc.table_schema '
            'JOIN information_schema.columns col '
            '  ON col.table_schema = kcu.table_schema '
            ' AND col.table_name = kcu.table_name '
            ' AND col.column_name = kcu.column_name '
            "WHERE tc.constraint_type = 'FOREIGN KEY' "
            "  AND tc.table_schema = 'public' "
            '  AND ccu.table_name = :target'
        ),
        {'target': target_table},
    ).fetchall()
    refs: list[tuple[str, str, bool]] = []
    seen: set[tuple[str, str]] = set()
    for r in rows:
        tbl = str(r[0])
        col = str(r[1])
        if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', tbl) or not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', col):
            continue
        if (tbl, col) in seen:
            continue
        seen.add((tbl, col))
        is_nullable = str(r[2]).upper() == 'YES'
        refs.append((tbl, col, is_nullable))
    return refs


def list_hycanvas_accounts() -> tuple[list[dict], str | None]:
    """Liest alle HyCanvas-Benutzer inkl. Design-/Speichernutzung aus der HyCanvas-Postgres-DB."""
    from sqlalchemy import text
    from app.models.user import User

    engine = _get_hycanvas_db_engine()
    if engine is None:
        return [], 'no_db'

    blocked_emails = get_hycanvas_blocked_emails()
    portal_users_by_email = {
        (u.email or '').strip().lower(): u
        for u in User.query.all()
        if getattr(u, 'email', None)
    }

    try:
        with engine.connect() as conn:
            tables = _hycanvas_tables(conn)
            if 'users' not in tables:
                return [], 'no_users_table'

            user_cols = _hycanvas_table_columns(conn, 'users')
            select_parts = ['id::text AS id', 'email', "COALESCE(name, '') AS name"]
            select_parts.append('email_verified' if 'email_verified' in user_cols else 'true AS email_verified')
            select_parts.append('created_at' if 'created_at' in user_cols else 'NULL AS created_at')
            if 'is_active' in user_cols:
                select_parts.append('is_active')
            if 'disabled' in user_cols:
                select_parts.append('disabled')

            order_col = 'created_at DESC' if 'created_at' in user_cols else 'email ASC'
            rows = conn.execute(
                text(f'SELECT {", ".join(select_parts)} FROM users ORDER BY {order_col}')
            ).fetchall()

            design_counts: dict[str, int] = {}
            if 'designs' in tables:
                d_cols = _hycanvas_table_columns(conn, 'designs')
                owner_col = 'user_id' if 'user_id' in d_cols else ('created_by_id' if 'created_by_id' in d_cols else None)
                if owner_col:
                    for dr in conn.execute(
                        text(f'SELECT {owner_col}::text AS uid, COUNT(*) AS cnt FROM designs GROUP BY {owner_col}')
                    ).fetchall():
                        if dr.uid:
                            design_counts[dr.uid] = int(dr.cnt or 0)

            asset_bytes: dict[str, int] = {}
            if 'assets' in tables:
                a_cols = _hycanvas_table_columns(conn, 'assets')
                owner_col = 'user_id' if 'user_id' in a_cols else ('uploaded_by_id' if 'uploaded_by_id' in a_cols else None)
                size_col = next((c for c in ('size_bytes', 'size', 'file_size', 'bytes') if c in a_cols), None)
                if owner_col and size_col:
                    for ar in conn.execute(
                        text(f'SELECT {owner_col}::text AS uid, COALESCE(SUM({size_col}), 0) AS total FROM assets GROUP BY {owner_col}')
                    ).fetchall():
                        if ar.uid:
                            asset_bytes[ar.uid] = int(ar.total or 0)

            accounts: list[dict] = []
            for row in rows:
                mapping = row._mapping
                uid = str(mapping['id'])
                email_raw = str(mapping['email'] or '').strip()
                email_low = email_raw.lower()
                portal_user = portal_users_by_email.get(email_low)

                is_blocked = email_low in blocked_emails
                if 'is_active' in mapping and mapping['is_active'] is False:
                    is_blocked = True
                if 'disabled' in mapping and mapping['disabled'] is True:
                    is_blocked = True

                created_val = mapping.get('created_at')
                created_str = created_val.strftime('%d.%m.%Y %H:%M') if hasattr(created_val, 'strftime') else ''

                used_b = asset_bytes.get(uid, 0)
                accounts.append({
                    'id': uid,
                    'email': email_raw,
                    'name': str(mapping.get('name') or ''),
                    'email_verified': bool(mapping.get('email_verified', True)),
                    'created_at': created_str,
                    'is_portal_user': portal_user is not None,
                    'portal_username': (
                        getattr(portal_user, 'full_name', None)
                        or getattr(portal_user, 'guest_username', None)
                        or getattr(portal_user, 'email', '')
                    ) if portal_user else '',
                    'portal_is_admin': bool(getattr(portal_user, 'is_admin', False)) if portal_user else False,
                    'is_blocked': is_blocked,
                    'design_count': design_counts.get(uid, 0),
                    'used_bytes': used_b,
                    'used_mb': round(used_b / (1024 * 1024), 2) if used_b else 0,
                })
            return accounts, None
    except Exception as exc:
        logger.warning('HyCanvas accounts query failed: %s', exc)
        return [], str(exc)


def set_hycanvas_account_blocked(hycanvas_user_id: str, blocked: bool) -> tuple[bool, str]:
    """Sperrt oder entsperrt einen HyCanvas-Account in Postgres (inkl. Passwort-Lock & Trigger) + Prismateams."""
    from sqlalchemy import text

    engine = _get_hycanvas_db_engine()
    if engine is None:
        return False, 'no_db'

    pw_hashes = _get_hycanvas_blocked_pw_hashes()
    pw_hashes_changed = False

    try:
        with engine.begin() as conn:
            tables = _hycanvas_tables(conn)
            if 'users' not in tables:
                return False, 'no_users_table'
            user_cols = _hycanvas_table_columns(conn, 'users')
            pw_col = next((c for c in ('password_hash', 'passwordHash', 'password') if c in user_cols), None)
            pw_ident = f'"{pw_col}"' if pw_col and pw_col != pw_col.lower() else pw_col

            select_pw = f', {pw_ident} AS pw_hash' if pw_ident else ''
            row = conn.execute(
                text(f'SELECT id::text AS id, email{select_pw} FROM users WHERE id::text = :uid'),
                {'uid': hycanvas_user_id},
            ).fetchone()
            if not row:
                return False, 'not_found'
            email_low = str(row.email or '').strip().lower()
            current_pw = str(getattr(row, 'pw_hash', '') or '') if pw_ident else ''

            # Beim Entsperren zuerst aus _prismateams_blocked_emails entfernen, damit der UPDATE-Trigger erlaubt
            if not blocked:
                try:
                    _ensure_hycanvas_guard_tables(conn)
                    conn.execute(
                        text('DELETE FROM _prismateams_blocked_emails WHERE email = :email'),
                        {'email': email_low},
                    )
                except Exception as exc:
                    logger.debug('HyCanvas blocked table cleanup skipped: %s', exc)

            updates: list[str] = []
            params: dict = {'uid': hycanvas_user_id}
            if pw_ident:
                if blocked:
                    if current_pw and current_pw != _HYCANVAS_LOCKED_PW_SENTINEL:
                        pw_hashes[hycanvas_user_id] = current_pw
                        pw_hashes_changed = True
                    updates.append(f'{pw_ident} = :pw_hash')
                    params['pw_hash'] = _HYCANVAS_LOCKED_PW_SENTINEL
                else:
                    saved_pw = pw_hashes.pop(hycanvas_user_id, None)
                    if saved_pw:
                        pw_hashes_changed = True
                        updates.append(f'{pw_ident} = :pw_hash')
                        params['pw_hash'] = saved_pw
            if 'email_verified' in user_cols:
                updates.append('email_verified = :verified')
                params['verified'] = not blocked
            if 'is_active' in user_cols:
                updates.append('is_active = :active')
                params['active'] = not blocked
            if 'disabled' in user_cols:
                updates.append('disabled = :disabled')
                params['disabled'] = blocked
            if 'updated_at' in user_cols:
                updates.append('updated_at = NOW()')

            if updates:
                conn.execute(
                    text(f'UPDATE users SET {", ".join(updates)} WHERE id::text = :uid'),
                    params,
                )

            if blocked:
                for tok_table in (
                    'sessions',
                    'refresh_tokens',
                    'magic_link_tokens',
                    'password_reset_tokens',
                    'verification_tokens',
                ):
                    if tok_table in tables:
                        t_cols = _hycanvas_table_columns(conn, tok_table)
                        if 'user_id' in t_cols:
                            conn.execute(
                                text(f'DELETE FROM "{tok_table}" WHERE user_id::text = :uid'),
                                {'uid': hycanvas_user_id},
                            )
                        elif 'email' in t_cols:
                            conn.execute(
                                text(f'DELETE FROM "{tok_table}" WHERE lower(email) = :email'),
                                {'email': email_low},
                            )
                try:
                    _ensure_hycanvas_blocked_triggers(conn, tables, user_cols)
                    conn.execute(
                        text(
                            'INSERT INTO _prismateams_blocked_emails (email) VALUES (:email) '
                            'ON CONFLICT (email) DO NOTHING'
                        ),
                        {'email': email_low},
                    )
                except Exception as exc:
                    logger.debug('HyCanvas blocked trigger setup skipped: %s', exc)

        if pw_hashes_changed:
            _save_hycanvas_blocked_pw_hashes(pw_hashes)

        blocked_set = get_hycanvas_blocked_emails()
        if blocked:
            blocked_set.add(email_low)
        else:
            blocked_set.discard(email_low)
        _save_hycanvas_blocked_emails(blocked_set)
        _set_portal_canvas_access(email_low, allowed=not blocked)
        return True, 'ok'
    except Exception as exc:
        logger.warning('HyCanvas account block/unblock failed: %s', exc)
        return False, str(exc)


def delete_hycanvas_account(hycanvas_user_id: str) -> tuple[bool, str]:
    """Löscht einen HyCanvas-Account inkl. persönlicher Workspaces & FK-Referenzen aus der HyCanvas-Postgres-DB."""
    from sqlalchemy import text

    engine = _get_hycanvas_db_engine()
    if engine is None:
        return False, 'no_db'

    try:
        with engine.begin() as conn:
            tables = _hycanvas_tables(conn)
            if 'users' not in tables:
                return False, 'no_users_table'

            row = conn.execute(
                text('SELECT id::text AS id, email FROM users WHERE id::text = :uid'),
                {'uid': hycanvas_user_id},
            ).fetchone()
            if not row:
                return False, 'not_found'
            email_low = str(row.email or '').strip().lower()

            # 1. Workspaces behandeln, deren Owner dieser User ist
            if 'workspaces' in tables:
                ws_cols = _hycanvas_table_columns(conn, 'workspaces')
                if 'owner_id' in ws_cols:
                    kind_expr = 'kind::text AS kind' if 'kind' in ws_cols else "'PERSONAL' AS kind"
                    owned_ws = conn.execute(
                        text(f'SELECT id::text AS id, {kind_expr} FROM workspaces WHERE owner_id::text = :uid'),
                        {'uid': hycanvas_user_id},
                    ).fetchall()
                    ws_refs = _hycanvas_fk_references(conn, 'workspaces')
                    for ws in owned_ws:
                        ws_id = str(ws.id)
                        ws_kind = str(getattr(ws, 'kind', '') or '').upper()
                        new_owner_id = None
                        if ws_kind != 'PERSONAL' and 'workspace_members' in tables:
                            other = conn.execute(
                                text(
                                    'SELECT user_id::text AS uid FROM workspace_members '
                                    'WHERE workspace_id::text = :ws_id AND user_id::text != :uid '
                                    'LIMIT 1'
                                ),
                                {'ws_id': ws_id, 'uid': hycanvas_user_id},
                            ).fetchone()
                            if other and other.uid:
                                new_owner_id = str(other.uid)
                        if new_owner_id:
                            conn.execute(
                                text('UPDATE workspaces SET owner_id = CAST(:new_owner AS uuid) WHERE id::text = :ws_id'),
                                {'new_owner': new_owner_id, 'ws_id': ws_id},
                            )
                        else:
                            for ref_tbl, ref_col, is_nullable in ws_refs:
                                if ref_tbl == 'workspaces':
                                    continue
                                if is_nullable:
                                    conn.execute(
                                        text(f'UPDATE "{ref_tbl}" SET "{ref_col}" = NULL WHERE "{ref_col}"::text = :ws_id'),
                                        {'ws_id': ws_id},
                                    )
                                else:
                                    conn.execute(
                                        text(f'DELETE FROM "{ref_tbl}" WHERE "{ref_col}"::text = :ws_id'),
                                        {'ws_id': ws_id},
                                    )
                            conn.execute(
                                text('DELETE FROM workspaces WHERE id::text = :ws_id'),
                                {'ws_id': ws_id},
                            )

            # 2. Alle weiteren FK-Referenzen auf users(id) auflösen (nullable -> NULL, sonst DELETE)
            user_refs = _hycanvas_fk_references(conn, 'users')
            for ref_tbl, ref_col, is_nullable in user_refs:
                if ref_tbl == 'users':
                    continue
                if is_nullable:
                    conn.execute(
                        text(f'UPDATE "{ref_tbl}" SET "{ref_col}" = NULL WHERE "{ref_col}"::text = :uid'),
                        {'uid': hycanvas_user_id},
                    )
                else:
                    conn.execute(
                        text(f'DELETE FROM "{ref_tbl}" WHERE "{ref_col}"::text = :uid'),
                        {'uid': hycanvas_user_id},
                    )

            # Fallback für Tabellen ohne expliziten FK-Constraint
            for tok_table in ('sessions', 'refresh_tokens', 'workspace_members'):
                if tok_table in tables:
                    t_cols = _hycanvas_table_columns(conn, tok_table)
                    if 'user_id' in t_cols:
                        conn.execute(
                            text(f'DELETE FROM "{tok_table}" WHERE user_id::text = :uid'),
                            {'uid': hycanvas_user_id},
                        )

            try:
                _ensure_hycanvas_guard_tables(conn)
                conn.execute(
                    text('DELETE FROM _prismateams_blocked_emails WHERE email = :email'),
                    {'email': email_low},
                )
            except Exception:
                pass

            conn.execute(
                text('DELETE FROM users WHERE id::text = :uid'),
                {'uid': hycanvas_user_id},
            )

        pw_hashes = _get_hycanvas_blocked_pw_hashes()
        if hycanvas_user_id in pw_hashes:
            pw_hashes.pop(hycanvas_user_id, None)
            _save_hycanvas_blocked_pw_hashes(pw_hashes)

        blocked_set = get_hycanvas_blocked_emails()
        if email_low in blocked_set:
            blocked_set.discard(email_low)
            _save_hycanvas_blocked_emails(blocked_set)
        return True, 'ok'
    except Exception as exc:
        logger.warning('HyCanvas account delete failed: %s', exc)
        return False, str(exc)
