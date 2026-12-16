"""Request hooks and CSRF handling."""


from urllib.parse import urlparse

from flask import flash, jsonify, redirect, request, session, url_for as flask_url_for
from flask_wtf.csrf import CSRFError

from app import db
from app.factory._util import is_same_origin as _is_same_origin
from app.utils.i18n import translate


def _csp_frame_src_extra(app):
    """Origins that may be embedded (e.g. MiroTalk on :3010 / meet.-Host)."""
    extras = []
    enabled = app.config.get('MIROTALK_ENABLED')
    if enabled is False:
        return extras
    for key in ('MIROTALK_URL', 'MIROTALK_API_URL'):
        raw = (app.config.get(key) or '').strip()
        if not raw:
            continue
        parsed = urlparse(raw)
        if parsed.scheme in ('http', 'https') and parsed.netloc:
            origin = f'{parsed.scheme}://{parsed.netloc}'
            if origin not in extras:
                extras.append(origin)
    return extras


def register_request_hooks(app):
    """before_request guards, CSRF error page, indexing headers."""
    @app.before_request
    def maintenance_mode_guard():
        """Zeigt während eines Portal-Updates allen Nutzern einen Wartungsbildschirm."""
        if request.path.startswith('/static/') or request.path == '/healthz':
            return
        from app.utils.portal_updater import is_maintenance_mode_active
        if not is_maintenance_mode_active(app.instance_path):
            return

        # Admin-Updater-Endpunkte & Systemseite für Voll-Admins während des Updates erlauben
        try:
            from flask_login import current_user
            if current_user.is_authenticated and getattr(current_user, 'is_admin', False):
                if (
                    request.path.startswith('/settings/admin/updates')
                    or request.path.startswith('/settings/admin/system/update')
                    or request.path == '/settings/admin/system'
                ):
                    return
        except Exception:
            pass

        wants_json = (
            request.path.startswith('/api/')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or request.accept_mimetypes.best == 'application/json'
        )
        if wants_json:
            resp = jsonify({
                'error': 'maintenance',
                'message': translate('settings.admin.system.updater.maintenance_description'),
            })
            resp.status_code = 503
            resp.headers['Retry-After'] = '15'
            return resp

        from flask import render_template, make_response
        resp = make_response(render_template('errors/maintenance.html'), 503)
        resp.headers['Retry-After'] = '15'
        return resp

    @app.before_request
    def prune_session_bloat():
        """Begrenzt große Session-Keys (Share-Passwords, Auth-Flags, Cart)."""
        if request.path == '/healthz' or request.path.startswith('/socket.io/'):
            return
        try:
            from flask import session as flask_session
            from app.utils.server_session import prune_bulky_session_keys
            prune_bulky_session_keys(flask_session)
        except Exception:
            pass

    @app.before_request
    def disabled_modules_guard():
        """Blockiert alle öffentlichen, privaten, API- und Upload-Routen deaktivierter Module."""
        if request.path.startswith('/static/') or request.path == '/healthz' or request.path.startswith('/socket.io/'):
            return
        from app.utils.module_guard import enforce_enabled_modules_guard
        return enforce_enabled_modules_guard()

    @app.before_request
    def csrf_same_origin_guard():
        """
        CSRF mitigation without breaking existing forms/AJAX:
        enforce same-origin on state-changing requests.
        """
        if app.config.get('TESTING'):
            return

        if request.method in {'GET', 'HEAD', 'OPTIONS', 'TRACE'}:
            return

        # Ignore Socket.IO transport paths.
        if request.path.startswith('/socket.io/'):
            return

        endpoint = request.endpoint or ''

        # Machine callbacks/webhooks and token/public paths are excluded.
        if (
            endpoint.startswith('files.onlyoffice') or
            endpoint.startswith('files.share_onlyoffice') or
            endpoint.startswith('kanban.onlyoffice') or
            request.path.startswith('/onlyoffice') or
            request.path.startswith('/eurooffice') or
            '/onlyoffice-callback' in request.path or
            '/eurooffice-callback' in request.path
        ):
            return

        # Native Mobile/API-Clients: Bearer-Token statt Browser-Origin/CSRF.
        auth = request.headers.get('Authorization', '')
        if auth.startswith('Bearer ') and (
            endpoint.startswith('inventory.api_mobile_')
            or endpoint.startswith('api.')
        ):
            return

        # Native Desktop Client / Windows App
        if request.headers.get('X-Requested-With') == 'com.prismateams.desktop' or (
            request.user_agent and 'Prismateams-NativeClient' in str(request.user_agent)
        ):
            return

        origin = request.headers.get('Origin', '')
        referer = request.headers.get('Referer', '')
        sec_fetch_site = (request.headers.get('Sec-Fetch-Site') or '').strip().lower()
        host = request.host

        if origin:
            if _is_same_origin(origin, host):
                return
            app.logger.warning("CSRF blocked by Origin mismatch: %s -> %s", origin, host)
            return jsonify({'error': 'CSRF validation failed'}), 403

        if referer:
            if _is_same_origin(referer, host):
                return
            app.logger.warning("CSRF blocked by Referer mismatch: %s -> %s", referer, host)
            return jsonify({'error': 'CSRF validation failed'}), 403

        # Einige Reverse-Proxy/Client-Kombinationen senden kein Origin/Referer.
        # Dann greift CSRFProtect (Token). Sec-Fetch-Site allein reicht nicht mehr.
        if sec_fetch_site in {'same-origin', 'same-site'}:
            return

        app.logger.warning("CSRF blocked: missing Origin/Referer for %s %s", request.method, request.path)
        return jsonify({'error': 'CSRF validation failed'}), 403

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        app.logger.warning("CSRFProtect rejected %s %s: %s", request.method, request.path, error.description)
        wants_json = (
            request.is_json
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or 'application/json' in (request.accept_mimetypes.best or '')
        )
        if wants_json:
            return jsonify({'error': 'CSRF validation failed', 'detail': error.description}), 400
        flash('Sicherheitsprüfung fehlgeschlagen. Bitte laden Sie die Seite neu und versuchen Sie es erneut.', 'danger')
        target = request.referrer if request.referrer and _is_same_origin(request.referrer, request.host) else None
        from flask_login import current_user
        if not target and current_user.is_authenticated and not getattr(current_user, 'is_email_confirmed', True):
            target = flask_url_for('auth.confirm_email')
        return redirect(target or flask_url_for('dashboard.index'))

    @app.before_request
    def check_email_confirmation():
        """Prüft E-Mail-Bestätigung für alle Routen außer Auth und Setup."""
        from flask import request, redirect, url_for, flash
        from flask_login import current_user

        if session.get('user_scope') == 'assessment':
            if request.path.startswith('/assessment'):
                return
            if request.endpoint in {'auth.login', 'auth.logout', 'manifest', 'static'}:
                return
            return redirect(url_for('assessment.general.home'))
        
        # WICHTIG: Socket.IO-Requests ausschließen (verhindert 401-Fehler)
        # Socket.IO verwendet /socket.io/ als Pfad und hat keinen normalen Endpoint
        if request.path.startswith('/socket.io/'):
            return
        
        # Öffentliche Musikwunschliste-Route ausschließen (keine Authentifizierung erforderlich)
        if request.path.startswith('/music/wishlist'):
            return

        # Statische Assets, Core-CSS, Healthz und Service-Worker nie blockieren
        if (
            request.path.startswith('/assets/')
            or request.path.startswith('/static/')
            or request.path in {'/healthz', '/sw.js', '/favicon.ico', '/robots.txt', '/sitemap.xml', '/manifest.json', '/offline'}
        ):
            return
        
        if (request.endpoint and 
            (request.endpoint.startswith('auth.') or 
             request.endpoint.startswith('setup.') or
             request.endpoint.startswith('static') or
             request.endpoint.startswith('api.') or
             request.endpoint in {'manifest', 'core_css', 'service_worker', 'robots_txt', 'sitemap_xml', 'offline'} or
             request.endpoint.startswith('files.onlyoffice') or
             request.endpoint.startswith('files.share_onlyoffice') or
             request.endpoint.startswith('booking.public') or
             request.endpoint.startswith('booking.public_') or
             request.endpoint == 'booking.public_booking' or
             request.endpoint == 'booking.public_form' or
             request.endpoint == 'booking.public_view' or
             request.endpoint == 'settings.portal_logo' or
             request.endpoint == 'settings.auth_brand_image' or
             request.endpoint == 'music.public_wishlist' or
             request.endpoint == 'music.public_search' or
             request.endpoint.startswith('surveys.public_') or
             request.endpoint == 'surveys.public_fill' or
             request.endpoint == 'surveys.public_done' or
             request.endpoint == 'surveys.public_header' or
             request.endpoint == 'shortlinks.resolve')):
            return
        
        if request.path == '/healthz':
            return

        if not current_user.is_authenticated:
            return
        
        if not current_user.is_email_confirmed:
            if request.endpoint == 'auth.confirm_email':
                return
            msg = 'Bitte bestätigen Sie Ihre E-Mail-Adresse, um fortzufahren.'
            flashes = session.get('_flashes', [])
            if not any(f[1] == msg for f in flashes):
                flash(msg, 'info')
            return redirect(url_for('auth.confirm_email'))

    @app.before_request
    def ensure_portal_session_tracking():
        """Portal: user_sessions; Assessment: kürzere Session-Lifetime per Flask-Session."""
        from flask import redirect, url_for, flash
        from flask_login import current_user, logout_user

        if request.path == '/healthz':
            return

        if not current_user.is_authenticated:
            return

        # Socket.IO-Handshake/Events sind keine klassischen HTTP-Seitenaufrufe.
        if request.path.startswith('/socket.io/'):
            return

        if (
            (request.endpoint and request.endpoint.startswith('static'))
            or request.path.startswith('/assets/')
            or request.path.startswith('/static/')
        ):
            return

        # Assessment-Logins: separates Tracking (kein FK auf users.id).
        if session.get('user_scope') == 'assessment':
            from datetime import datetime, timedelta
            from app.utils.session_manager import (
                assessment_session_is_expired,
                touch_assessment_session,
                rotate_session_on_login,
            )

            try:
                if not getattr(current_user, 'is_active', True):
                    logout_user()
                    rotate_session_on_login()
                    return redirect(url_for('auth.login'))

                if not session.get('assessment_session_started'):
                    # Remember-/Restored-Session ohne Tracking → neu starten nicht erlaubt
                    logout_user()
                    rotate_session_on_login()
                    flash(translate('settings.admin.system.flash_inactivity_logout'), 'info')
                    return redirect(url_for('auth.login'))

                expired, _reason = assessment_session_is_expired(
                    app.config.get('ASSESSMENT_SESSION_MAX_HOURS', 12),
                    app.config.get('ASSESSMENT_SESSION_INACTIVITY_HOURS', 8),
                )
                if expired:
                    logout_user()
                    rotate_session_on_login()
                    flash(translate('settings.admin.system.flash_inactivity_logout'), 'info')
                    return redirect(url_for('auth.login'))

                last = session.get('assessment_last_activity')
                try:
                    last_dt = datetime.fromisoformat(str(last)) if last else None
                except (TypeError, ValueError):
                    last_dt = None
                if not last_dt or (datetime.utcnow() - last_dt) >= timedelta(minutes=1):
                    touch_assessment_session()
            except Exception as exc:
                app.logger.warning("Assessment-Session-Tracking fehlgeschlagen: %s", exc)
            return

        # Setup-Wizard: Session-Tracking erst nach Abschluss erzwingen.
        # Sonst landet man nach Admin-Anlage (login_user ohne session_id) sofort auf /login.
        if request.endpoint and request.endpoint.startswith('setup.'):
            return

        from app.utils.session_manager import (
            clear_session_preserving_logout,
            revoke_all_sessions,
        )
        from app.utils.common import portal_now_naive
        from datetime import datetime

        try:
            # Abgelaufene Gast-Accounts sofort deaktivieren und abmelden.
            if getattr(current_user, 'is_guest', False) and current_user.guest_expires_at:
                if portal_now_naive() > current_user.guest_expires_at:
                    if current_user.is_active:
                        current_user.is_active = False
                        revoke_all_sessions(current_user.id, exclude_current=False)
                        db.session.commit()
                    logout_user()
                    clear_session_preserving_logout()
                    if request.path.startswith('/api/') or request.path.startswith('/files/api/'):
                        return jsonify({'error': 'Guest access expired'}), 401
                    flash(translate('auth.flash.guest_access_expired_contact_admin'), 'warning')
                    return redirect(url_for('auth.login'))

            # Befristete Accounts nach Ablauf von account_active_until sofort deaktivieren und abmelden.
            if (
                not getattr(current_user, 'is_super_admin', False)
                and getattr(current_user, 'account_active_until', None)
                and portal_now_naive().date() > current_user.account_active_until
            ):
                if current_user.is_active:
                    current_user.is_active = False
                    current_user.auto_deactivated_at = datetime.utcnow()
                    revoke_all_sessions(current_user.id, exclude_current=False)
                    db.session.commit()
                logout_user()
                clear_session_preserving_logout()
                if request.path.startswith('/api/') or request.path.startswith('/files/api/'):
                    return jsonify({'error': 'Account expired'}), 401
                flash(translate('auth.flash.account_expired_contact_admin'), 'warning')
                return redirect(url_for('auth.login'))

            if not getattr(current_user, 'is_active', True):
                logout_user()
                clear_session_preserving_logout()
                if request.path.startswith('/api/') or request.path.startswith('/files/api/'):
                    return jsonify({'error': 'Account deactivated'}), 401
                return redirect(url_for('auth.login'))

            current_session_id = session.get('session_id')
            if not current_session_id:
                logout_user()
                clear_session_preserving_logout()
                if request.path.startswith('/api/') or request.path.startswith('/files/api/'):
                    return jsonify({'error': 'Session invalidated'}), 401
                return redirect(url_for('auth.login'))

            from app.utils.session_manager import touch_portal_session_cached

            status, reason = touch_portal_session_cached(current_user.id)
            if status == 'invalid':
                logout_user()
                clear_session_preserving_logout()
                if request.path.startswith('/api/') or request.path.startswith('/files/api/'):
                    if reason == 'inactivity':
                        err = 'Session expired due to inactivity'
                    elif reason == 'absolute':
                        err = 'Session expired'
                    else:
                        err = 'Session invalidated'
                    return jsonify({'error': err}), 401
                if reason == 'inactivity':
                    flash(translate('settings.admin.system.flash_inactivity_logout'), 'info')
                elif reason == 'absolute':
                    flash(translate('settings.admin.system.flash_absolute_logout'), 'info')
                return redirect(url_for('auth.login'))
        except Exception as exc:
            app.logger.warning("Session-Tracking konnte nicht aktualisiert werden: %s", exc)

    @app.before_request
    def enforce_offline_mode():
        """Blockiert normale Zugriffe im Offline-/Wartungsmodus und zeigt die Wartungsseite."""
        from flask import make_response, render_template
        from flask_login import current_user
        from app.utils.offline_mode import is_offline_mode_enabled

        if request.path == '/healthz':
            return

        if not is_offline_mode_enabled():
            return

        if request.path.startswith('/socket.io/'):
            return

        if (
            request.path.startswith('/assets/')
            or request.path.startswith('/static/')
            or request.path in {'/sw.js', '/favicon.ico', '/robots.txt', '/manifest.json', '/offline'}
        ):
            return

        endpoint = request.endpoint or ''
        if (
            endpoint.startswith('static')
            or endpoint.startswith('setup.')
            or endpoint in {
                'manifest',
                'core_css',
                'service_worker',
                'robots_txt',
                'settings.portal_logo',
                'settings.auth_brand_image',
                'auth.recover',
                'auth.recover_disable',
                'auth.logout',
            }
        ):
            return

        if (
            endpoint in {'auth.login_2fa', 'auth.login_2fa_recovery'}
            and session.get('pending_2fa_user_id')
            and session.get('pending_2fa_recover')
        ):
            return

        if (
            current_user.is_authenticated
            and getattr(current_user, 'is_admin', False)
            and session.get('user_scope') != 'assessment'
        ):
            return

        wants_json = (
            request.path.startswith('/api/')
            or request.path.startswith('/files/api/')
            or request.is_json
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        )
        if wants_json:
            return jsonify({
                'error': translate('auth.maintenance.api_error'),
                'offline_mode': True,
            }), 503

        from app.blueprints.auth import _auth_template_kwargs
        resp = make_response(
            render_template('auth/maintenance.html', **_auth_template_kwargs()),
            503,
        )
        resp.headers['Retry-After'] = '300'
        return resp

    @app.after_request
    def apply_search_indexing_headers(response):
        if request.endpoint in ('robots_txt', 'sitemap_xml'):
            return response
        mimetype = response.mimetype or ''
        if 'html' not in mimetype:
            return response
        try:
            from app.utils.search_indexing import robots_meta_content
            response.headers.setdefault('X-Robots-Tag', robots_meta_content())
        except Exception:
            pass
        return response

    @app.after_request
    def apply_security_headers(response):
        """Baseline security headers (CSP bewusst permissiv / schrittweise)."""
        if request.path.startswith('/socket.io/'):
            return response

        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        # camera/microphone bewusst nicht gesperrt (Meetings / MiroTalk)
        # unload=(self): Chrome sperrt unload sonst; Euro-Office Document Server
        # (app.js) und Editor-Seiten registrieren unload/beforeunload-Handler.
        response.headers.setdefault(
            'Permissions-Policy',
            'geolocation=(), payment=(), usb=(), unload=(self)',
        )

        # HSTS nur hinter HTTPS (Proxy: X-Forwarded-Proto)
        proto = (request.headers.get('X-Forwarded-Proto') or request.scheme or '').lower()
        if proto == 'https':
            response.headers.setdefault(
                'Strict-Transport-Security',
                'max-age=31536000; includeSubDomains',
            )

        # CSP: kein globales unsafe-eval; Scripts nur self + bekannte CDNs.
        # unsafe-inline bleibt bis Nonce-Migration (viele Template-Inline-Scripts).
        # MiroTalk-Join oft http://HOST:3010 → frame-src ergänzen.
        # Euro-Office / Excalidraw / Media-Downloader brauchen lokal noch unsafe-eval.
        frame_src = ["'self'", 'https:', 'http:', 'blob:'] + _csp_frame_src_extra(app)
        script_cdn = (
            "https://cdn.jsdelivr.net "
            "https://cdn.quilljs.com "
            "https://cdn.socket.io "
            "https://www.google.com "
            "https://www.gstatic.com "
            "https://challenges.cloudflare.com "
            "https://esm.sh "
            "https://*.esm.sh "
            "https://unpkg.com"
        )
        path = request.path or ''
        needs_eval = (
            path.startswith('/eurooffice')
            or 'onlyoffice' in path
            or path.startswith('/excalidraw')
            or path.startswith('/media-downloader')
            or path.startswith('/files/media-downloader')
        )
        script_src = f"script-src 'self' 'unsafe-inline' blob: {script_cdn}"
        if needs_eval:
            script_src += " 'unsafe-eval'"
        response.headers.setdefault(
            'Content-Security-Policy',
            "; ".join([
                "default-src 'self'",
                "base-uri 'self'",
                "object-src 'none'",
                "frame-ancestors 'self'",
                script_src,
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdn.quilljs.com https://fonts.googleapis.com https://unpkg.com https://esm.sh https://*.esm.sh",
                "img-src 'self' data: blob: https: http:",
                "font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com https://unpkg.com https://esm.sh https://*.esm.sh",
                "connect-src 'self' https: http: wss: ws: blob:",
                "frame-src " + " ".join(frame_src),
                "media-src 'self' https: blob:",
                "worker-src 'self' blob: https:",
            ]),
        )
        return response
