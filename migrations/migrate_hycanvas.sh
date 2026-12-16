#!/usr/bin/env bash
# ==============================================================================
# Prismateams – Automatische HyCanvas ("Canvas") Migration (Natives Portal + Docker HyCanvas)
#
# Geht immer davon aus, dass Prismateams nativ auf dem Host läuft und
# HyCanvas + hycanvas-db als Docker-Container auf 127.0.0.1:8005 bereitgestellt werden.
#
# Führt alle Schritte idempotent aus, ohne bestehende Anpassungen zu überschreiben:
#   1. .env ergänzen (HYCANVAS_*, COMPOSE_PROFILES, sichere Secrets)
#   2. Host-Nginx (/etc/nginx/sites-available/*) & docker/nginx/default.conf prüfen/ergänzen
#   3. Nur Docker-Container hycanvas & hycanvas-db starten (ohne app/db anzufassen)
#   4. Tabelle canvas_documents & module_canvas_enabled über lokales .venv anlegen
#
# Verwendung:
#   sudo bash migrations/migrate_hycanvas.sh
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

ENV_FILE="${PROJECT_ROOT}/.env"
ENV_EXAMPLE="${PROJECT_ROOT}/docs/env.docker.example"
DOCKER_NGINX_CONF="${PROJECT_ROOT}/docker/nginx/default.conf"

echo "[1/4] Prüfe und aktualisiere .env..."
if [[ ! -f "${ENV_FILE}" ]]; then
    if [[ -f "${ENV_EXAMPLE}" ]]; then
        cp "${ENV_EXAMPLE}" "${ENV_FILE}"
        echo "  -> .env aus docs/env.docker.example erstellt."
    else
        touch "${ENV_FILE}"
        echo "  -> Leere .env erstellt."
    fi
fi

gen_hex() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    elif command -v python3 >/dev/null 2>&1; then
        python3 -c "import secrets; print(secrets.token_hex(32))"
    else
        head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'
    fi
}

upsert_env() {
    local key="$1"
    local value="$2"
    if grep -qE "^${key}=" "${ENV_FILE}"; then
        sed -i.bak -E "s|^${key}=.*|${key}=${value}|" "${ENV_FILE}" && rm -f "${ENV_FILE}.bak"
    else
        printf '%s=%s\n' "${key}" "${value}" >> "${ENV_FILE}"
    fi
}

get_env() {
    local key="$1"
    grep -E "^${key}=" "${ENV_FILE}" | head -n1 | cut -d'=' -f2- | tr -d '\r' || true
}

# COMPOSE_PROFILES um hycanvas erweitern (bestehende Profile bleiben erhalten)
CURRENT_PROFILES="$(get_env COMPOSE_PROFILES)"
if [[ -z "${CURRENT_PROFILES}" ]]; then
    upsert_env "COMPOSE_PROFILES" "hycanvas"
elif [[ ",${CURRENT_PROFILES}," != *",hycanvas,"* ]]; then
    upsert_env "COMPOSE_PROFILES" "${CURRENT_PROFILES},hycanvas"
fi

# Natives Portal spricht HyCanvas immer über 127.0.0.1:8005 an
[[ -z "$(get_env HYCANVAS_ENABLED)" ]] && upsert_env "HYCANVAS_ENABLED" "True"
[[ -z "$(get_env HYCANVAS_URL)" ]] && upsert_env "HYCANVAS_URL" "/hycanvas"
upsert_env "HYCANVAS_API_URL" "http://127.0.0.1:8005"
[[ -z "$(get_env HYCANVAS_HOST_BIND)" ]] && upsert_env "HYCANVAS_HOST_BIND" "127.0.0.1"
[[ -z "$(get_env HYCANVAS_HOST_PORT)" ]] && upsert_env "HYCANVAS_HOST_PORT" "8005"
[[ -z "$(get_env HYCANVAS_DB_USER)" ]] && upsert_env "HYCANVAS_DB_USER" "hycanvas"
[[ -z "$(get_env HYCANVAS_DB_NAME)" ]] && upsert_env "HYCANVAS_DB_NAME" "hycanvas"
[[ -z "$(get_env HYCANVAS_COOKIE_SECURE)" ]] && upsert_env "HYCANVAS_COOKIE_SECURE" "False"

CUR_DB_PASS="$(get_env HYCANVAS_DB_PASSWORD)"
if [[ -z "${CUR_DB_PASS}" || "${CUR_DB_PASS}" == *"change-me"* || "${CUR_DB_PASS}" == *"changeme"* ]]; then
    CUR_DB_PASS="$(gen_hex)"
    upsert_env "HYCANVAS_DB_PASSWORD" "${CUR_DB_PASS}"
fi
HYCANVAS_DB_PORT_VAL="$(get_env HYCANVAS_DB_HOST_PORT)"
[[ -z "${HYCANVAS_DB_PORT_VAL}" ]] && HYCANVAS_DB_PORT_VAL="5433" && upsert_env "HYCANVAS_DB_HOST_PORT" "${HYCANVAS_DB_PORT_VAL}"
upsert_env "HYCANVAS_DATABASE_URL" "postgresql://$(get_env HYCANVAS_DB_USER):${CUR_DB_PASS}@127.0.0.1:${HYCANVAS_DB_PORT_VAL}/$(get_env HYCANVAS_DB_NAME)"

CUR_JWT="$(get_env HYCANVAS_JWT_SECRET)"
if [[ -z "${CUR_JWT}" || "${CUR_JWT}" == *"change-me"* || "${CUR_JWT}" == *"changeme"* ]]; then
    upsert_env "HYCANVAS_JWT_SECRET" "$(gen_hex)"
fi
echo "  -> .env aktualisiert (HYCANVAS_API_URL=http://127.0.0.1:8005)."

echo "[2/4] Prüfe Nginx-Konfiguration..."
patch_nginx_file() {
    local conf_file="$1"
    local upstream="$2"
    local app_upstream="$3"
    python3 - "${conf_file}" "${upstream}" "${app_upstream}" << 'PYEOF'
import sys, pathlib, re
p = pathlib.Path(sys.argv[1])
upstream = sys.argv[2]
app_upstream = sys.argv[3]
text = p.read_text(encoding='utf-8')
guard_regex = 'location ~ ^/(?:hycanvas/(?:register|signup|auth/register|auth/signup|api/(?:v1/)?auth/(?:register|signup))|signup|auth/register|auth/signup|api/(?:v1/)?auth/(?:register|signup))(/|$)'
if (
    'location = /_hycanvas_register_guard' in text
    and 'proxy_method GET;' in text
    and guard_regex in text
    and 'location /hycanvas/' in text
    and 'location /api/v1/' in text
    and 'location /_next/' in text
    and 'location /realtime' in text
    and 'location /shared/' in text
    and 'location ~ ^/(verify-email|magic-link|invitations)(/|$)' in text
    and 'location ~ ^/(signup|verify-email' not in text
    and 'verify-email|magic-link|forgot-password' not in text
    and 'proxy_redirect / /hycanvas/' in text
):
    sys.exit(0)

block = f"""    # HyCanvas (Canvas-Modul) – API & Subpath-Proxy per sub_filter
    location = /_hycanvas_register_guard {{
        internal;
        proxy_method GET;
        proxy_pass http://{app_upstream}/canvas/hycanvas-register-guard;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-URI $request_uri;
    }}

    location ~ ^/(?:hycanvas/(?:register|signup|auth/register|auth/signup|api/(?:v1/)?auth/(?:register|signup))|signup|auth/register|auth/signup|api/(?:v1/)?auth/(?:register|signup))(/|$) {{
        auth_request /_hycanvas_register_guard;
        rewrite ^/hycanvas/(.*)$ /$1 break;
        proxy_pass http://{upstream};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Accept-Encoding "";
        proxy_hide_header X-Frame-Options;
        proxy_redirect / /hycanvas/;

        sub_filter_once off;
        sub_filter_types text/html application/javascript text/javascript text/css application/json;
        sub_filter '"/_next/' '"/hycanvas/_next/';
        sub_filter "'/_next/" "'/hycanvas/_next/";
        sub_filter '"/api/' '"/hycanvas/api/';
        sub_filter "'/api/" "'/hycanvas/api/";
        sub_filter '`/api/' '`/hycanvas/api/';
        sub_filter '"/locales/' '"/hycanvas/locales/';
        sub_filter "'/locales/" "'/hycanvas/locales/";
        sub_filter '`/locales/' '`/hycanvas/locales/';
        sub_filter '"/brand/' '"/hycanvas/brand/';
        sub_filter "'/brand/" "'/hycanvas/brand/";
        sub_filter '`/brand/' '`/hycanvas/brand/';
        sub_filter '"/visitor-loader.svg"' '"/hycanvas/visitor-loader.svg"';
        sub_filter '"/manifest.webmanifest"' '"/hycanvas/manifest.webmanifest"';
        sub_filter '"/favicon.ico"' '"/hycanvas/favicon.ico"';
    }}

    location /api/v1/ {{
        proxy_pass http://{upstream}/api/v1/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 600;
    }}

    location /_next/ {{
        proxy_pass http://{upstream}/_next/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Accept-Encoding "";
        proxy_buffering off;
        proxy_read_timeout 600;
    }}

    location /design/ {{
        proxy_pass http://{upstream}/design/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Accept-Encoding "";
        proxy_hide_header X-Frame-Options;
        proxy_redirect / /hycanvas/;
        proxy_buffering off;
        proxy_read_timeout 600;
    }}

    location /realtime {{
        proxy_pass http://{upstream}/realtime;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 600;
    }}

    location ~ ^/(verify-email|magic-link|invitations)(/|$) {{
        proxy_pass http://{upstream};
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Accept-Encoding "";
        proxy_buffering off;
        proxy_read_timeout 600;

        sub_filter_once off;
        sub_filter_types text/html application/javascript text/javascript text/css application/json;
        sub_filter '"/_next/' '"/hycanvas/_next/';
        sub_filter "'/_next/" "'/hycanvas/_next/";
        sub_filter '"/api/' '"/hycanvas/api/';
        sub_filter "'/api/" "'/hycanvas/api/";
        sub_filter '`/api/' '`/hycanvas/api/';
        sub_filter '"/locales/' '"/hycanvas/locales/';
        sub_filter "'/locales/" "'/hycanvas/locales/";
        sub_filter '`/locales/' '`/hycanvas/locales/';
        sub_filter '"/brand/' '"/hycanvas/brand/';
        sub_filter "'/brand/" "'/hycanvas/brand/";
        sub_filter '`/brand/' '`/hycanvas/brand/';
        sub_filter '"/visitor-loader.svg"' '"/hycanvas/visitor-loader.svg"';
        sub_filter '"/manifest.webmanifest"' '"/hycanvas/manifest.webmanifest"';
        sub_filter '"/favicon.ico"' '"/hycanvas/favicon.ico"';
    }}

    location /shared/ {{
        proxy_pass http://{upstream}/shared/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Accept-Encoding "";
        proxy_buffering off;
        proxy_read_timeout 600;

        sub_filter_once off;
        sub_filter_types text/html application/javascript text/javascript text/css application/json;
        sub_filter '"/_next/' '"/hycanvas/_next/';
        sub_filter "'/_next/" "'/hycanvas/_next/";
        sub_filter '"/api/' '"/hycanvas/api/';
        sub_filter "'/api/" "'/hycanvas/api/";
        sub_filter '`/api/' '`/hycanvas/api/';
        sub_filter '"/locales/' '"/hycanvas/locales/';
        sub_filter "'/locales/" "'/hycanvas/locales/";
        sub_filter '`/locales/' '`/hycanvas/locales/';
        sub_filter '"/brand/' '"/hycanvas/brand/';
        sub_filter "'/brand/" "'/hycanvas/brand/";
        sub_filter '`/brand/' '`/hycanvas/brand/';
        sub_filter '"/visitor-loader.svg"' '"/hycanvas/visitor-loader.svg"';
        sub_filter '"/manifest.webmanifest"' '"/hycanvas/manifest.webmanifest"';
        sub_filter '"/favicon.ico"' '"/hycanvas/favicon.ico"';
    }}

    location /hycanvas/ {{
        proxy_pass http://{upstream}/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Accept-Encoding "";
        proxy_hide_header X-Frame-Options;
        proxy_redirect / /hycanvas/;
        proxy_buffering off;
        proxy_read_timeout 600;

        sub_filter_once off;
        sub_filter_types text/html application/javascript text/javascript text/css application/json;
        sub_filter '"/_next/' '"/hycanvas/_next/';
        sub_filter "'/_next/" "'/hycanvas/_next/";
        sub_filter '"/api/' '"/hycanvas/api/';
        sub_filter "'/api/" "'/hycanvas/api/";
        sub_filter '`/api/' '`/hycanvas/api/';
        sub_filter '"/locales/' '"/hycanvas/locales/';
        sub_filter "'/locales/" "'/hycanvas/locales/";
        sub_filter '`/locales/' '`/hycanvas/locales/';
        sub_filter '"/brand/' '"/hycanvas/brand/';
        sub_filter "'/brand/" "'/hycanvas/brand/";
        sub_filter '`/brand/' '`/hycanvas/brand/';
        sub_filter '"/visitor-loader.svg"' '"/hycanvas/visitor-loader.svg"';
        sub_filter '"/manifest.webmanifest"' '"/hycanvas/manifest.webmanifest"';
        sub_filter '"/favicon.ico"' '"/hycanvas/favicon.ico"';
    }}

"""

# Falls ein alter HyCanvas-Block existiert, ALLE Vorkommen (z. B. HTTP + HTTPS server-Blöcke) sauber ersetzen
_hc_loc = (
    r'[ \t]*location\s+'
    r'(?:=\s*/_hycanvas_register_guard'
    r'|~\s*\^/[^\n{]*(?:hycanvas|signup|verify-email)[^\n{]*'
    r'|/(?:api/v1|_next(?:/static)?|hycanvas/_next/static|design|realtime|shared|hycanvas)/?)'
    r'\s*\{[^}]*\}\s*'
)
old_hc_pattern = re.compile(r'[ \t]*# HyCanvas[^\n]*\n(?:' + _hc_loc + r')+')

new_text, replaced = old_hc_pattern.subn(lambda _m: block, text)
if replaced:
    # Eventuelle verbliebene alte ungeschützte signup-/forgot-password-Regeln bereinigen
    new_text = new_text.replace(
        'location ~ ^/(signup|verify-email|magic-link|forgot-password|invitations)(/|$)',
        'location ~ ^/(verify-email|magic-link|invitations)(/|$)',
    )
    new_text = new_text.replace(
        'location ~ ^/(verify-email|magic-link|forgot-password|invitations)(/|$)',
        'location ~ ^/(verify-email|magic-link|invitations)(/|$)',
    )
    p.write_text(new_text, encoding='utf-8')
    print(f"  -> /hycanvas/ Block in {p} ({replaced}x) auf sub_filter + Register-Guard aktualisiert.")
    sys.exit(0)

for anchor in ("    # WebSockets für Socket.IO", "    location /socket.io/"):
    if anchor in text:
        text = text.replace(anchor, block + anchor)
        p.write_text(text, encoding='utf-8')
        print(f"  -> /hycanvas/ Proxy-Block in {p} eingefügt.")
        sys.exit(0)
m = re.search(r'^([ \t]*)location\s+/\s*\{', text, re.MULTILINE)
if m:
    indent = m.group(1)
    indented_block = "\n".join((indent + line.lstrip() if line.strip() else "") for line in block.splitlines()) + "\n"
    text = text[:m.start()] + indented_block + text[m.start():]
    p.write_text(text, encoding='utf-8')
    print(f"  -> /hycanvas/ Proxy-Block in {p} eingefügt.")
    sys.exit(0)
print(f"  -> Hinweis: Kein passender Anker in {p} gefunden, bitte manuell prüfen.")
PYEOF
}

if [[ -f "${DOCKER_NGINX_CONF}" ]]; then
    patch_nginx_file "${DOCKER_NGINX_CONF}" "hycanvas:8005" "app:5000"
fi

NGINX_RELOAD_NEEDED=0
for conf_dir in /etc/nginx/sites-available /etc/nginx/conf.d; do
    if [[ -d "${conf_dir}" ]]; then
        for site_conf in "${conf_dir}"/*; do
            [[ -f "${site_conf}" ]] || continue
            [[ "${site_conf}" == *.bak* ]] && continue
            if grep -qE "127\.0\.0\.1:5000|localhost:5000|teamportal|hycanvas" "${site_conf}"; then
                patch_nginx_file "${site_conf}" "127.0.0.1:8005" "127.0.0.1:5000"
                NGINX_RELOAD_NEEDED=1
            fi
        done
    fi
done
if [[ "${NGINX_RELOAD_NEEDED}" -eq 1 ]] && command -v nginx >/dev/null 2>&1 && nginx -t >/dev/null 2>&1; then
    systemctl reload nginx >/dev/null 2>&1 || true
    echo "  -> Host-Nginx neu geladen."
fi

echo "[3/4] Starte HyCanvas Docker-Container (hycanvas & hycanvas-db)..."
if command -v docker >/dev/null 2>&1; then
    docker compose pull hycanvas hycanvas-db || true
    docker compose --profile hycanvas up -d hycanvas hycanvas-db
else
    echo "  -> FEHLER: Docker nicht gefunden!" >&2
    exit 1
fi

echo "[4/4] Stelle Datenbank-Tabelle canvas_documents und Modul-Aktivierung sicher..."
PY_BIN=""
for candidate in \
    "${PROJECT_ROOT}/venv/bin/python" \
    "${PROJECT_ROOT}/.venv/bin/python" \
    "${PROJECT_ROOT}/venv/bin/python3" \
    "${PROJECT_ROOT}/.venv/bin/python3" \
    "$(command -v python3 || true)"; do
    if [[ -n "${candidate}" && -x "${candidate}" ]] && "${candidate}" -c "import flask" >/dev/null 2>&1; then
        PY_BIN="${candidate}"
        break
    fi
done

if [[ -z "${PY_BIN}" ]]; then
    echo "  -> FEHLER: Kein Python mit installiertem Flask gefunden (venv/.venv geprüft)." >&2
    exit 1
fi
echo "  -> Nutze Python: ${PY_BIN}"

if ! "${PY_BIN}" -c "import pg8000" >/dev/null 2>&1; then
    echo "  -> Installiere pg8000 in ${PY_BIN}..."
    "${PY_BIN}" -m pip install -q pg8000==1.31.2 || true
fi

"${PY_BIN}" -c "
import os
os.environ['PRISMATEAMS_RUNNING_MIGRATIONS'] = '1'
os.environ['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
from app import create_app, db
from app.models.canvas import CanvasDocument
from app.models.settings import SystemSettings
from app.utils.main_mail_config import get_main_mail_config
app = create_app()
with app.app_context():
    db.create_all()
    if not SystemSettings.query.filter_by(key='module_canvas_enabled').first():
        db.session.add(SystemSettings(key='module_canvas_enabled', value='true', description='Canvas (HyCanvas) Modul'))
        db.session.commit()
    mail_cfg = get_main_mail_config()
    if mail_cfg.get('smtp_server'):
        env_path = '${ENV_FILE}'
        lines = open(env_path, encoding='utf-8').read().splitlines() if os.path.exists(env_path) else []
        updates = {
            'HYCANVAS_SMTP_HOST': str(mail_cfg.get('smtp_server') or ''),
            'HYCANVAS_SMTP_PORT': str(mail_cfg.get('smtp_port') or 587),
            'HYCANVAS_SMTP_USER': str(mail_cfg.get('smtp_username') or ''),
            'HYCANVAS_SMTP_PASS': str(mail_cfg.get('smtp_password') or ''),
            'HYCANVAS_SMTP_FROM': str(mail_cfg.get('default_sender') or mail_cfg.get('smtp_username') or ''),
            'HYCANVAS_SMTP_SECURE': 'true' if mail_cfg.get('smtp_use_ssl') else 'false',
        }
        existing_keys = set()
        new_lines = []
        for ln in lines:
            k = ln.split('=', 1)[0].strip() if '=' in ln else ''
            if k in updates:
                new_lines.append(f'{k}={updates[k]}')
                existing_keys.add(k)
            else:
                new_lines.append(ln)
        for k, v in updates.items():
            if k not in existing_keys:
                new_lines.append(f'{k}={v}')
        with open(env_path, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(new_lines) + '\n')
        print('  -> Teamportal-SMTP-Daten in .env für HyCanvas übernommen.')
print('  -> canvas_documents & module_canvas_enabled bereit.')
"

if command -v docker >/dev/null 2>&1; then
    docker compose --profile hycanvas up -d hycanvas || true
fi

for svc in teamportal prismateams; do
    if systemctl is-active --quiet "${svc}" 2>/dev/null; then
        systemctl restart "${svc}"
        echo "  -> Service ${svc} neu gestartet."
        break
    fi
done

echo "Fertig! HyCanvas läuft auf 127.0.0.1:8005 und das Canvas-Modul ist unter /canvas erreichbar."
