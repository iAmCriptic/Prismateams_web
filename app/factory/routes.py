"""Top-level app routes."""


import json
import os

from flask import Response, jsonify, make_response, request, url_for
from flask_login import current_user

from app.factory._util import asset_version as _asset_version

def register_app_routes(app):
    """App-level routes (healthz, manifest, service worker, robots, sitemap, uploads)."""
    @app.route('/healthz')
    def healthz():
        """Lightweight liveness check without DB, Redis, or session access."""
        return jsonify({'status': 'ok'}), 200

    @app.route('/manifest.json')
    def manifest():
        import json
        from flask import url_for
        from app.utils.system_settings_cache import get_setting

        portal_name = get_setting('portal_name') or app.config.get('APP_NAME', 'Prismateams')

        # Standard Logo-URL
        logo_url = url_for('static', filename='img/logo.png')

        # Portal-Logo prüfen
        portal_logo = get_setting('portal_logo')
        if portal_logo:
            logo_url = url_for('settings.portal_logo', filename=portal_logo)
        
        manifest_path = os.path.join(app.static_folder, 'manifest.json')
        try:
            with open(manifest_path, 'r', encoding='utf-8') as f:
                manifest_data = json.load(f)
            
            manifest_data['name'] = portal_name
            manifest_data['short_name'] = portal_name[:12]  # short_name sollte max 12 Zeichen haben

            # Statusleisten-/PWA-Farbe an Dark/OLED anpassen
            theme_color = '#f0f2f5'
            from flask_login import current_user
            if getattr(current_user, 'is_authenticated', False):
                if getattr(current_user, 'oled_mode', False) and getattr(current_user, 'dark_mode', False):
                    theme_color = '#000000'
                elif getattr(current_user, 'dark_mode', False):
                    theme_color = '#1a1a1a'
            manifest_data['theme_color'] = theme_color
            manifest_data['background_color'] = theme_color
            
            # Logo in allen Icon-Einträgen aktualisieren
            for icon in manifest_data.get('icons', []):
                icon['src'] = logo_url
            
            # Logo auch in Screenshots aktualisieren (falls vorhanden)
            for screenshot in manifest_data.get('screenshots', []):
                screenshot['src'] = logo_url
            
            return jsonify(manifest_data)
        except:
            # Fallback: Statische Datei senden, aber trotzdem Portalnamen verwenden
            try:
                with open(manifest_path, 'r', encoding='utf-8') as f:
                    manifest_data = json.load(f)
                manifest_data['name'] = portal_name
                manifest_data['short_name'] = portal_name[:12]
                for icon in manifest_data.get('icons', []):
                    icon['src'] = logo_url
                return jsonify(manifest_data)
            except:
                return app.send_static_file('manifest.json')
    
    @app.route('/api/portal-info')
    def portal_info():
        """API-Endpoint für Portal-Informationen (für Service Worker)."""
        from flask import url_for
        from app.utils.system_settings_cache import get_setting

        portal_name = get_setting('portal_name') or app.config.get('APP_NAME', 'Prismateams')

        # Standard Logo-URL
        logo_url = url_for('static', filename='img/logo.png', _external=False)

        # Portal-Logo prüfen
        portal_logo = get_setting('portal_logo')
        if portal_logo:
            logo_url = url_for('settings.portal_logo', filename=portal_logo, _external=False)
        
        return jsonify({
            'name': portal_name,
            'logo': logo_url
        })
    
    @app.route('/sw.js')
    def service_worker():
        """Serve SW with release-bound cache name and no-cache headers."""
        from flask import Response, make_response

        sw_path = os.path.join(app.static_folder, 'sw.js')
        with open(sw_path, 'r', encoding='utf-8') as f:
            content = f.read()

        release = str(app.config.get('ABOUT_RELEASE_VERSION') or 'v0.0.0').strip().lstrip('vV') or '0.0.0'
        build = str(app.config.get('ABOUT_BUILD_NUMBER') or '').strip()
        cache_name = f"team-portal-v{release}"
        if build:
            cache_name = f"{cache_name}-{build}"

        content = content.replace('__SW_CACHE_NAME__', cache_name)
        content = content.replace('__SW_ASSET_VERSION__', _asset_version(app))

        response = make_response(Response(content, mimetype='application/javascript'))
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        response.headers['Service-Worker-Allowed'] = '/'
        return response

    @app.route('/assets/core.css')
    def core_css():
        """One stylesheet for always-on chrome CSS (P04)."""
        from flask import Response, make_response, request
        from app.utils.static_packs import build_core_css

        body, etag = build_core_css(app.static_folder)
        response = make_response(Response(body, mimetype='text/css'))
        response.set_etag(etag)
        if app.debug:
            response.headers['Cache-Control'] = 'no-cache'
        else:
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        return response.make_conditional(request)

    @app.route('/robots.txt')
    def robots_txt():
        from flask import Response
        from app.utils.search_indexing import build_robots_txt
        response = Response(build_robots_txt(), mimetype='text/plain; charset=utf-8')
        response.headers['Cache-Control'] = 'public, max-age=300'
        return response

    @app.route('/sitemap.xml')
    def sitemap_xml():
        from flask import Response
        from app.utils.search_indexing import build_sitemap_xml
        response = Response(build_sitemap_xml(), mimetype='application/xml; charset=utf-8')
        response.headers['Cache-Control'] = 'public, max-age=300'
        return response

    @app.route('/uploads/<path:filename>')
    def serve_uploads(filename):
        """Serve uploaded media/files (e.g. during development or non-nginx setups)."""
        import os
        from urllib.parse import unquote
        from flask import abort, send_from_directory

        upload_folder = app.config.get('UPLOAD_FOLDER') or 'uploads'
        if not os.path.isabs(upload_folder):
            project_root = os.path.dirname(app.root_path)
            upload_folder = os.path.join(project_root, upload_folder)

        decoded_name = unquote(filename).replace('\\', '/')
        parts = [p for p in decoded_name.split('/') if p]
        if not parts or any(p.startswith('.') for p in parts):
            abort(404)

        # Only booking_personal uploads are served via /uploads/; all other modules
        # use dedicated access-controlled download routes.
        if parts[0] != 'booking_personal':
            abort(404)

        from app.utils.common import is_module_enabled
        if not is_module_enabled('module_booking_personal'):
            abort(404)

        safe_rel_path = '/'.join(parts)
        full_path = os.path.abspath(os.path.join(upload_folder, *parts))
        base_folder = os.path.abspath(upload_folder)
        if os.path.commonpath([base_folder, full_path]) != base_folder or not os.path.isfile(full_path):
            abort(404)

        from flask_login import current_user
        from app.models.booking_personal import BookingPersonalEvent
        from app.utils.access_control import has_module_access

        rel_url = f'/uploads/{safe_rel_path}'
        is_public_header = (
            BookingPersonalEvent.query.filter_by(header_image_path=rel_url).first() is not None
        )
        if not is_public_header:
            if not getattr(current_user, 'is_authenticated', False) or not has_module_access(
                current_user, 'module_booking_personal'
            ):
                abort(403)

        import mimetypes
        from app.utils.upload_scanner import matches_safe_inline_magic

        guessed_mime = (mimetypes.guess_type(full_path)[0] or 'application/octet-stream').lower()
        safe_inline_image = (
            guessed_mime in {'image/png', 'image/jpeg', 'image/jpg', 'image/gif', 'image/webp'}
            and matches_safe_inline_magic(full_path, guessed_mime)
        )
        resp = send_from_directory(
            upload_folder,
            safe_rel_path,
            as_attachment=not safe_inline_image,
            mimetype=guessed_mime if safe_inline_image else 'application/octet-stream',
        )
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        return resp
