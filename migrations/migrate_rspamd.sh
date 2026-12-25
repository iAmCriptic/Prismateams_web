#!/usr/bin/env bash
# ==============================================================================
# Prismateams – Automatische Rspamd Spamfilter Migration (Docker Container)
#
# Stellt Rspamd als Docker-Container (Profil "rspamd") bereit und bindet ihn
# idempotent in .env, docker/nginx/default.conf sowie die Datenbank ein:
#   1. .env ergänzen (COMPOSE_PROFILES+=rspamd, RSPAMD_ENABLED, RSPAMD_URL, RSPAMD_WEB_URL)
#   2. docker/nginx/default.conf prüfen/ergänzen (location /rspamd/)
#   3. Rspamd-Container starten (docker compose --profile rspamd up -d rspamd)
#   4. DB-Schema prüfen (mailboxes.rspamd_enabled)
#
# Verwendung:
#   sudo bash migrations/migrate_rspamd.sh
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

ENV_FILE="${PROJECT_ROOT}/.env"
ENV_EXAMPLE="${PROJECT_ROOT}/docs/Installation/env.docker.example"
DOCKER_NGINX_CONF="${PROJECT_ROOT}/docker/nginx/default.conf"

echo "[1/4] Prüfe und aktualisiere .env..."
if [[ ! -f "${ENV_FILE}" ]]; then
    if [[ -f "${ENV_EXAMPLE}" ]]; then
        cp "${ENV_EXAMPLE}" "${ENV_FILE}"
        echo "  -> .env aus docs/Installation/env.docker.example erstellt."
    else
        touch "${ENV_FILE}"
        echo "  -> Leere .env erstellt."
    fi
fi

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

CURRENT_PROFILES="$(get_env COMPOSE_PROFILES)"
if [[ -z "${CURRENT_PROFILES}" ]]; then
    upsert_env "COMPOSE_PROFILES" "rspamd"
elif [[ ",${CURRENT_PROFILES}," != *",rspamd,"* ]]; then
    upsert_env "COMPOSE_PROFILES" "${CURRENT_PROFILES},rspamd"
fi

[[ -z "$(get_env RSPAMD_ENABLED)" ]] && upsert_env "RSPAMD_ENABLED" "True"
[[ -z "$(get_env RSPAMD_URL)" ]] && upsert_env "RSPAMD_URL" "http://rspamd:11334"
[[ -z "$(get_env RSPAMD_WEB_URL)" ]] && upsert_env "RSPAMD_WEB_URL" "/rspamd/"
[[ -z "$(get_env RSPAMD_HOST_BIND)" ]] && upsert_env "RSPAMD_HOST_BIND" "127.0.0.1"
[[ -z "$(get_env RSPAMD_HOST_PORT)" ]] && upsert_env "RSPAMD_HOST_PORT" "11334"
echo "  -> .env aktualisiert (COMPOSE_PROFILES+=rspamd)."

echo "[2/4] Prüfe Nginx-Konfiguration..."
if [[ -f "${DOCKER_NGINX_CONF}" ]] && ! grep -q "location /rspamd/" "${DOCKER_NGINX_CONF}"; then
    python3 - "${DOCKER_NGINX_CONF}" << 'PYEOF'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
text = p.read_text(encoding='utf-8')
block = """    # Rspamd Web-UI (Picture-in-Picture im Portal)
    location /rspamd/ {
        proxy_pass http://rspamd:11334/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_hide_header X-Frame-Options;
        proxy_buffering off;
    }

"""
if "location / {" in text:
    text = text.replace("    # Hauptanwendung", block + "    # Hauptanwendung", 1)
    p.write_text(text, encoding='utf-8')
    print("  -> location /rspamd/ in docker/nginx/default.conf ergänzt.")
PYEOF
else
    echo "  -> Docker-Nginx-Konfiguration bereits aktuell."
fi

HOST_RSPAMD_PORT="$(get_env RSPAMD_HOST_PORT)"
HOST_RSPAMD_PORT="${HOST_RSPAMD_PORT:-11334}"
HOST_NGINX_UPDATED=0
HOST_NGINX_BACKUPS=()
for HOST_NGINX_CONF in "/etc/nginx/sites-available/teamportal" "/etc/nginx/sites-available/prismateams"; do
    if [[ -f "${HOST_NGINX_CONF}" ]] && ! grep -q "location /rspamd/" "${HOST_NGINX_CONF}"; then
        if [[ -w "${HOST_NGINX_CONF}" ]]; then
            BACKUP_FILE="${HOST_NGINX_CONF}.rspamd-mig.bak"
            cp -p "${HOST_NGINX_CONF}" "${BACKUP_FILE}"
            if python3 - "${HOST_NGINX_CONF}" "${HOST_RSPAMD_PORT}" << 'PYEOF'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
port = sys.argv[2]
text = p.read_text(encoding='utf-8')
matches = list(re.finditer(r'^([ \t]*)location\s+/\s*\{', text, flags=re.MULTILINE))
if matches:
    m = matches[-1]
    indent = m.group(1)
    inner = indent + '    '
    block = (
        f"{indent}# Rspamd Web-UI (Picture-in-Picture im Portal)\n"
        f"{indent}location /rspamd/ {{\n"
        f"{inner}proxy_pass http://127.0.0.1:{port}/;\n"
        f"{inner}proxy_http_version 1.1;\n"
        f"{inner}proxy_set_header Host $host;\n"
        f"{inner}proxy_set_header X-Real-IP $remote_addr;\n"
        f"{inner}proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        f"{inner}proxy_set_header X-Forwarded-Proto $scheme;\n"
        f"{inner}proxy_hide_header X-Frame-Options;\n"
        f"{inner}proxy_buffering off;\n"
        f"{indent}}}\n\n"
    )
    text = text[:m.start()] + block + text[m.start():]
    p.write_text(text, encoding='utf-8')
    print(f"  -> location /rspamd/ in {p} ergänzt.")
    sys.exit(0)
else:
    print(f"  -> WARNUNG: Kein 'location / {{' in {p} gefunden – bitte manuell ergänzen.")
    sys.exit(2)
PYEOF
            then
                HOST_NGINX_UPDATED=1
                HOST_NGINX_BACKUPS+=("${HOST_NGINX_CONF}|${BACKUP_FILE}")
            else
                rm -f "${BACKUP_FILE}"
            fi
        else
            echo "  -> WARNUNG: ${HOST_NGINX_CONF} nicht beschreibbar (kein Root). Für Host-Nginx bitte 'sudo bash migrations/migrate_rspamd.sh' ausführen."
        fi
    fi
done

if [[ "${HOST_NGINX_UPDATED}" -eq 1 ]]; then
    if command -v nginx >/dev/null 2>&1; then
        if nginx -t >/dev/null 2>&1; then
            for entry in "${HOST_NGINX_BACKUPS[@]}"; do
                rm -f "${entry#*|}"
            done
            systemctl reload nginx 2>/dev/null || service nginx reload 2>/dev/null || true
            echo "  -> Host-Nginx erfolgreich geprüft und neu geladen."
        else
            echo "  -> FEHLER: nginx -t fehlgeschlagen – stelle ursprüngliche Host-Nginx-Konfiguration wieder her..."
            for entry in "${HOST_NGINX_BACKUPS[@]}"; do
                orig="${entry%%|*}"
                bak="${entry#*|}"
                [[ -f "${bak}" ]] && mv -f "${bak}" "${orig}"
            done
        fi
    else
        for entry in "${HOST_NGINX_BACKUPS[@]}"; do
            rm -f "${entry#*|}"
        done
    fi
fi

echo "[3/4] Starte Rspamd-Docker-Container..."
_dc() {
    (
        for _req_var in \
            MYSQL_PASSWORD MYSQL_ROOT_PASSWORD \
            ONLYOFFICE_SECRET_KEY \
            MIROTALK_HOST_PASSWORD MIROTALK_API_KEY MIROTALK_JWT_SECRET \
            HYCANVAS_DB_PASSWORD HYCANVAS_JWT_SECRET; do
            _cur="${!_req_var:-}"
            [[ -z "${_cur}" ]] && _cur="$(get_env "${_req_var}")"
            [[ -z "${_cur}" ]] && export "${_req_var}=unused-for-rspamd-only"
        done
        docker compose "$@"
    )
}

if command -v docker >/dev/null 2>&1; then
    _dc --profile rspamd up -d rspamd
    if _dc ps --services --status running 2>/dev/null | grep -q "^proxy$"; then
        _dc exec -T proxy nginx -s reload || true
    fi
else
    echo "  -> WARNUNG: docker nicht gefunden, Container-Start übersprungen."
fi

echo "[4/4] Prüfe Datenbank-Schema & Rspamd-Standardsettings..."
DB_SYNC_PY="from app import create_app, db; from app.utils.schema_init import ensure_schema_ready; from app.utils.rspamd import _upsert_setting, SETTING_RSPAMD_ENABLED, SETTING_RSPAMD_MAIN_MAILBOX, SETTING_RSPAMD_URL, SETTING_RSPAMD_WEB_URL; app = create_app(); ctx = app.app_context(); ctx.push(); ensure_schema_ready(); _upsert_setting(SETTING_RSPAMD_ENABLED, 'True', 'Rspamd aktiviert'); _upsert_setting(SETTING_RSPAMD_MAIN_MAILBOX, 'True', 'Rspamd Hauptpostfach'); _upsert_setting(SETTING_RSPAMD_URL, '$(get_env RSPAMD_URL || echo http://rspamd:11334)', 'Rspamd API URL'); _upsert_setting(SETTING_RSPAMD_WEB_URL, '$(get_env RSPAMD_WEB_URL || echo /rspamd/)', 'Rspamd Web URL'); db.session.commit()"
if command -v docker >/dev/null 2>&1 && _dc ps --services --status running 2>/dev/null | grep -q "^app$"; then
    _dc exec -T app python -c "${DB_SYNC_PY}" || true
elif [[ -x "${PROJECT_ROOT}/.venv/bin/python" ]]; then
    "${PROJECT_ROOT}/.venv/bin/python" -c "${DB_SYNC_PY}" || true
fi

echo "Rspamd-Migration abgeschlossen."
