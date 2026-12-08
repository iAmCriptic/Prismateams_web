#!/bin/bash
# Gemeinsame Hilfsfunktionen für den Ubuntu-Installer

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

DEFAULT_REPO_URL="https://github.com/iAmCriptic/Prismateams_web.git"

log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

log_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

log_manual() {
    echo -e "${YELLOW}[MANUELL]${NC} $1"
}

error_exit() {
    log_error "$1"
    INSTALL_ABORTED=1
    if declare -f print_summary >/dev/null 2>&1; then
        print_summary || true
    fi
    exit 1
}

is_yes() {
    [[ "$1" =~ ^[JjYy]$ ]] || [[ "$1" == "1" ]] || [[ "$1" == "true" ]] || [[ "$1" == "True" ]]
}

is_no() {
    [[ "$1" =~ ^[Nn]$ ]] || [[ "$1" == "0" ]] || [[ "$1" == "false" ]] || [[ "$1" == "False" ]]
}

generate_password() {
    openssl rand -base64 32 | tr -d "=+/" | cut -c1-32
}

generate_secret() {
    openssl rand -hex 32
}

require_value() {
    local name="$1"
    local value="$2"
    if [ -z "$value" ]; then
        if is_yes "$NON_INTERACTIVE"; then
            error_exit "Pflichtwert fehlt (non-interactive): $name"
        fi
        return 1
    fi
    return 0
}

prompt_or_default() {
    # prompt_or_default VAR "Frage" "Default"
    local var_name="$1"
    local prompt_text="$2"
    local default_val="${3:-}"
    local current
    eval "current=\$$var_name"
    if [ -n "$current" ]; then
        log_info "${prompt_text%:*} (via Option/Vorgabe): $current"
        return 0
    fi
    if is_yes "$NON_INTERACTIVE"; then
        if [ -n "$default_val" ]; then
            eval "$var_name=\"\$default_val\""
            log_info "${prompt_text%:*} (Default, non-interactive): $default_val"
            return 0
        fi
        error_exit "Pflichtwert fehlt (non-interactive): $var_name"
    fi
    local answer
    if [ -n "$default_val" ]; then
        read -r -p "$prompt_text [$default_val]: " answer
        answer=${answer:-$default_val}
    else
        read -r -p "$prompt_text: " answer
    fi
    eval "$var_name=\"\$answer\""
}

prompt_yes_no() {
    # prompt_yes_no VAR "Frage" "Default j|n"
    local var_name="$1"
    local prompt_text="$2"
    local default_val="${3:-j}"
    local current
    eval "current=\$$var_name"
    if [ -n "$current" ]; then
        if is_yes "$current"; then
            log_info "$prompt_text: ja (via Option)"
            eval "$var_name=j"
        else
            log_info "$prompt_text: nein (via Option)"
            eval "$var_name=n"
        fi
        return 0
    fi
    if is_yes "$NON_INTERACTIVE"; then
        eval "$var_name=\"\$default_val\""
        log_info "$prompt_text: $default_val (Default, non-interactive)"
        return 0
    fi
    local answer
    read -r -p "$prompt_text (j/n) [$default_val]: " answer
    answer=${answer:-$default_val}
    if is_yes "$answer"; then
        eval "$var_name=j"
    else
        eval "$var_name=n"
    fi
}

prompt_secret() {
    local var_name="$1"
    local prompt_text="$2"
    local current
    eval "current=\$$var_name"
    if [ -n "$current" ]; then
        log_info "${prompt_text%:*}: (gesetzt via Option)"
        return 0
    fi
    if is_yes "$NON_INTERACTIVE"; then
        return 0
    fi
    local answer
    read -r -sp "$prompt_text: " answer
    echo
    eval "$var_name=\"\$answer\""
}

set_env_var() {
    # set_env_var KEY VALUE [file]
    local key="$1"
    local value="$2"
    local file="${3:-.env}"
    local tmp
    tmp=$(mktemp)
    if [ -f "$file" ] && grep -q "^${key}=" "$file" 2>/dev/null; then
        awk -v k="$key" -v v="$value" '
            BEGIN { done=0 }
            index($0, k "=") == 1 && !done { print k "=" v; done=1; next }
            { print }
            END { if (!done) print k "=" v }
        ' "$file" > "$tmp"
        mv "$tmp" "$file"
    else
        echo "${key}=${value}" >> "$file"
        rm -f "$tmp"
    fi
}

set_env_var_if_absent() {
    # set_env_var_if_absent KEY VALUE [file] — bestehende Werte nicht überschreiben
    local key="$1"
    local value="$2"
    local file="${3:-.env}"
    if [ -f "$file" ] && grep -q "^${key}=" "$file" 2>/dev/null; then
        return 0
    fi
    set_env_var "$key" "$value" "$file"
}

check_root() {
    if [ "$EUID" -ne 0 ]; then
        log_error "Dieses Skript muss als root ausgeführt werden!"
        log_info "Verwenden Sie: sudo $0"
        exit 1
    fi
}

# APT-Timeout: frische Cloud-VMs halten dpkg oft Minuten (cloud-init / unattended-upgrades)
APT_LOCK_TIMEOUT="${APT_LOCK_TIMEOUT:-180}"
UBUNTU_VERSION_ID=""
UBUNTU_CODENAME=""

prepare_apt_environment() {
    export DEBIAN_FRONTEND=noninteractive
    export NEEDRESTART_MODE=a
    export NEEDRESTART_SUSPEND=1
    mkdir -p /etc/needrestart/conf.d
    cat > /etc/needrestart/conf.d/99-prismateams-auto.conf <<'EOF'
# Installer: Dienste nicht interaktiv nach apt neu starten
$nrconf{restart} = 'a';
EOF

    # Frische Ubuntu-VMs: cloud-init hält apt/dpkg – ohne Warten scheitert der erste apt-get
    if command -v cloud-init >/dev/null 2>&1; then
        log_info "Warte auf cloud-init (typisch auf frischen VMs, no-op wenn fertig)..."
        if command -v timeout >/dev/null 2>&1; then
            timeout 300 cloud-init status --wait >/dev/null 2>&1 || true
        else
            cloud-init status --wait >/dev/null 2>&1 || true
        fi
    fi
    systemctl stop unattended-upgrades.service >/dev/null 2>&1 || true
    systemctl stop apt-daily.service apt-daily-upgrade.service >/dev/null 2>&1 || true
}

apt_update() {
    DEBIAN_FRONTEND=noninteractive apt-get \
        -o DPkg::Lock::Timeout="${APT_LOCK_TIMEOUT}" \
        update "$@"
}

apt_install() {
    DEBIAN_FRONTEND=noninteractive apt-get \
        -o DPkg::Lock::Timeout="${APT_LOCK_TIMEOUT}" \
        install -y "$@"
}

enable_ubuntu_components() {
    # mysql-server / mscorefonts liegen in universe/multiverse (26.04: MySQL 8.4 in universe)
    if command -v add-apt-repository >/dev/null 2>&1; then
        add-apt-repository -y universe >/dev/null 2>&1 || true
        add-apt-repository -y restricted >/dev/null 2>&1 || true
        add-apt-repository -y multiverse >/dev/null 2>&1 || true
        return 0
    fi
    local src
    for src in /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list; do
        [ -f "$src" ] || continue
        if grep -qE '^Components:' "$src" 2>/dev/null; then
            sed -i -E 's/^(Components:).*/\1 main restricted universe multiverse/' "$src"
        fi
    done
}

ubuntu_codename() {
    if [ -n "${UBUNTU_CODENAME:-}" ]; then
        echo "$UBUNTU_CODENAME"
        return 0
    fi
    # shellcheck source=/dev/null
    . /etc/os-release
    echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}"
}

check_ubuntu() {
    if [ ! -f /etc/os-release ]; then
        log_error "Konnte /etc/os-release nicht finden. Nicht Ubuntu?"
        exit 1
    fi

    # shellcheck source=/dev/null
    . /etc/os-release

    if [ "$ID" != "ubuntu" ]; then
        log_error "Dieses Skript ist nur für Ubuntu gedacht!"
        exit 1
    fi

    UBUNTU_VERSION_ID="${VERSION_ID}"
    UBUNTU_CODENAME="${UBUNTU_CODENAME:-$VERSION_CODENAME}"

    # Unterstützte LTS-Batches: 24.04 (Noble) und 26.04 (Resolute)
    case "$VERSION_ID" in
        24.04|24.04.*|26.04|26.04.*)
            log_info "Ubuntu ${VERSION_ID} (${UBUNTU_CODENAME}) erkannt (unterstützt)"
            if [ "${VERSION_ID%%.*}" = "26" ]; then
                log_info "26.04: Python 3.14, MySQL 8.4 (caching_sha2_password), Docker-CE oder docker.io"
            fi
            ;;
        *)
            log_warning "Dieses Skript ist für Ubuntu 24.04 / 26.04 LTS freigegeben. Aktuelle Version: $VERSION_ID (${UBUNTU_CODENAME})"
            if is_yes "$NON_INTERACTIVE"; then
                log_warning "Non-interactive: fahre trotzdem fort"
            else
                read -r -p "Fortfahren? (j/n): " -n 1 REPLY
                echo
                if [[ ! $REPLY =~ ^[JjYy]$ ]]; then
                    exit 1
                fi
            fi
            ;;
    esac
}

validate_gunicorn_port() {
    if ! [[ "$GUNICORN_PORT" =~ ^[0-9]+$ ]]; then
        log_error "Ungültiger Port: $GUNICORN_PORT (nur Ziffern erlaubt)"
        return 1
    fi
    if [ "$GUNICORN_PORT" -lt 1024 ] || [ "$GUNICORN_PORT" -gt 65535 ]; then
        log_error "Port muss zwischen 1024 und 65535 liegen (angegeben: $GUNICORN_PORT)"
        return 1
    fi
    if command -v ss &>/dev/null; then
        if ss -tln | grep -q ":${GUNICORN_PORT} "; then
            log_warning "Port ${GUNICORN_PORT} ist bereits belegt. Gunicorn-Start könnte fehlschlagen."
        fi
    fi
    return 0
}

print_manual_webserver_hint() {
    echo
    log_manual "=== Webserver manuell einrichten (Standard-Konfiguration des Skripts) ==="
    log_manual "Gunicorn laeuft auf: http://127.0.0.1:${GUNICORN_PORT:-5000}"
    log_manual "Systemd-Service: /etc/systemd/system/teamportal.service"
    echo
    log_manual "Nginx (Standard):"
    log_manual "  1. apt install nginx"
    log_manual "  2. VHost: /etc/nginx/sites-available/teamportal"
    log_manual "  3. Upstream: server 127.0.0.1:${GUNICORN_PORT:-5000};"
    log_manual "  4. Proxy-Pfade: / -> Gunicorn, /eurooffice und /onlyoffice -> :8080, /cache -> :8080"
    log_manual "  5. ln -sf /etc/nginx/sites-available/teamportal /etc/nginx/sites-enabled/"
    log_manual "  6. nginx -t && systemctl enable nginx && systemctl restart nginx"
    log_manual "  7. Firewall: ufw allow 'Nginx Full'"
    log_manual "  8. SSL (optional): certbot --nginx -d IHRE-DOMAIN"
    echo
    log_manual "Details: docs/Installation/INSTALLATION.md (Schritt 11-13)"
    echo
}

print_manual_firewall_hint() {
    echo
    log_manual "=== Firewall (UFW) manuell einrichten ==="
    log_manual "  Grundprinzip: Alle eingehenden Verbindungen blockieren, nur Website (+ optional SSH) öffnen:"
    log_manual "    ufw default deny incoming"
    log_manual "    ufw default allow outgoing"
    log_manual "    ufw allow 80/tcp && ufw allow 443/tcp   # oder: ufw allow 'Nginx Full' / 'Apache Full'"
    log_manual "    ufw limit 22/tcp                        # optional: SSH mit Brute-Force-Schutz"
    log_manual "    ufw --force enable && ufw status verbose"
    echo
}

print_manual_onlyoffice_hint() {
    echo
    log_manual "=== Euro-Office Document Server manuell einrichten ==="
    log_manual "  Hinweis: Portal braucht Document Server (Euro-Office), nicht Community Server/Workspace."
    log_manual "  Offiziell: https://github.com/Euro-Office/DocumentServer"
    log_manual "  ENV-Keys heißen historisch ONLYOFFICE_* (API-kompatibel)."
    log_manual "  1. Docker installieren (docs/Installation/INSTALLATION.md Schritt 2)"
    log_manual "  2. Volumes: mkdir -p /var/lib/eurooffice/DocumentServer/{data,logs,config,fonts}"
    log_manual "     mkdir -p /var/lib/eurooffice/DocumentServer/logs/{adminpanel,converter,docservice,metrics}"
    log_manual "     mkdir -p /var/lib/eurooffice/DocumentServer/data/App_Data && chmod -R a+rwX /var/lib/eurooffice/DocumentServer/data /var/lib/eurooffice/DocumentServer/logs"
    log_manual "     Config MUSS aus dem Image kommen (leeres Mount → jq/local.json-Crash):"
    log_manual "       docker create --name eurooffice-seed ghcr.io/euro-office/documentserver:latest"
    log_manual "       docker cp eurooffice-seed:/etc/euro-office/documentserver/. /var/lib/eurooffice/DocumentServer/config/"
    log_manual "       docker rm eurooffice-seed"
    log_manual "  3. Schriftarten (PDF/Druck): nur ttf-mscorefonts-installer (Arial/Times/…)"
    log_manual "     TTFs nach /var/lib/eurooffice/DocumentServer/fonts kopieren."
    log_manual "     Carlito/Liberation NICHT kopieren (liegen im Image; Duplikate zerlegen Calibri)"
    log_manual "  4. Container:"
    log_manual "       docker pull ghcr.io/euro-office/documentserver:latest"
    log_manual "       docker run -d --name eurooffice-documentserver --restart=always \\"
    log_manual "         -p 127.0.0.1:8080:80 \\"
    log_manual "         -v /var/lib/eurooffice/DocumentServer/logs:/var/log/euro-office/documentserver \\"
    log_manual "         -v /var/lib/eurooffice/DocumentServer/data:/var/lib/euro-office/documentserver \\"
    log_manual "         -v /var/lib/eurooffice/DocumentServer/config:/etc/euro-office/documentserver \\"
    log_manual "         -v /var/lib/eurooffice/DocumentServer/fonts:/usr/share/fonts/truetype/custom \\"
    log_manual "         -e JWT_ENABLED=true -e JWT_SECRET=IHR-SECRET \\"
    log_manual "         -e ALLOW_PRIVATE_IP_ADDRESS=true \\"
    log_manual "         ghcr.io/euro-office/documentserver:latest"
    log_manual "  5. Font-Index: Container startet den Index selbst. Spaeter neue TTFs:"
    log_manual "     docker restart eurooffice-documentserver (kein Live-generate-allfonts)"
    log_manual "  6. In .env (neu): ONLYOFFICE_ENABLED=True, ONLYOFFICE_DOCUMENT_SERVER_URL=/eurooffice,"
    log_manual "     ONLYOFFICE_SECRET_KEY=<gleicher JWT_SECRET>"
    log_manual "     Legacy: bestehende Installationen können /onlyoffice behalten."
    log_manual "  7. Webserver-Proxy fuer /eurooffice, /onlyoffice und /cache auf 127.0.0.1:8080"
    echo
    log_manual "Details: docs/Installation/INSTALLATION.md (Schritt 5, Schriftarten); optionaler Wechsel: docs/Wartung/WARTUNG.md"
    echo
}

print_manual_media_downloader_hint() {
    echo
    log_manual "=== Media Downloader manuell einrichten ==="
    log_manual "  1. FFmpeg installieren: apt install -y ffmpeg"
    log_manual "  2. In .env: FFMPEG_PATH=$(command -v ffmpeg 2>/dev/null || echo /usr/bin/ffmpeg)"
    log_manual "  3. Modul aktivieren: Einstellungen -> Administration -> Module -> Media Downloader"
    log_manual "  4. Downloads laufen im Browser; Konvertierung serverseitig per FFmpeg"
    log_manual "  5. youtubei.js Bundle: python3 scripts/download_youtubei_vendor.py (CDN-Fallback wenn fehlend)"
    echo
}

print_manual_mysql_hint() {
    echo
    log_manual "=== MySQL manuell einrichten ==="
    log_manual "  1. apt install mysql-server"
    log_manual "  2. CREATE DATABASE ${DB_NAME:-teamportal} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
    log_manual "  3. CREATE USER '${DB_USER:-teamportal}'@'localhost' IDENTIFIED BY 'PASSWORT';"
    log_manual "  4. GRANT ALL PRIVILEGES ON ${DB_NAME:-teamportal}.* TO '${DB_USER:-teamportal}'@'localhost';"
    log_manual "  5. DATABASE_URI in .env setzen"
    echo
}

print_manual_redis_hint() {
    echo
    log_manual "=== Redis manuell einrichten ==="
    log_manual "  1. apt install redis-server && systemctl enable --now redis-server"
    log_manual "  2. In .env: REDIS_ENABLED=True, REDIS_URL=redis://localhost:6379/0"
    log_manual "  3. Produktion: Redis für Kanban-SSE, SocketIO und mehrere Worker"
    echo
}

print_manual_gunicorn_hint() {
    echo
    log_manual "=== Gunicorn manuell einrichten ==="
    log_manual "  1. cd $INSTALL_DIR && source venv/bin/activate && pip install gunicorn"
    log_manual "  2. FLASK_ENV=production python scripts/init_database.py"
    log_manual "  3. Systemd-Unit /etc/systemd/system/teamportal.service anlegen"
    log_manual "  4. gunicorn --worker-class gthread --workers ${GUNICORN_WORKERS:-2} --threads ${GUNICORN_THREADS:-8} --timeout 180 --max-requests 1000 --bind 127.0.0.1:${GUNICORN_PORT:-5000} wsgi:app"
    log_manual "  5. systemctl enable --now teamportal"
    echo
}

print_manual_custom_port_hint() {
    if [ -n "${GUNICORN_PORT:-}" ] && [ "$GUNICORN_PORT" != "5000" ]; then
        echo
        log_manual "=== Abweichender Gunicorn-Port: ${GUNICORN_PORT} ==="
        log_manual "Der Webserver muss auf http://127.0.0.1:${GUNICORN_PORT} weiterleiten."
        echo
    fi
}

print_manual_excalidraw_hint() {
    echo
    log_manual "=== Excalidraw Room (Kollaboration) manuell einrichten ==="
    log_manual "  1. Docker installieren (docs/Installation/INSTALLATION.md Schritt 2)"
    log_manual "  2. Container (nur Loopback):"
    log_manual "       docker pull excalidraw/excalidraw-room:latest"
    log_manual "       docker run -d --name excalidraw-room --restart=always \\"
    log_manual "         -p 127.0.0.1:8082:80 -e PORT=80 \\"
    log_manual "         excalidraw/excalidraw-room:latest"
    log_manual "  3. In .env: EXCALIDRAW_ENABLED=True, EXCALIDRAW_ROOM_URL=/excalidraw-room"
    log_manual "  4. Nginx: Location /excalidraw-room/ -> 127.0.0.1:8082/ mit WebSocket-Upgrade"
    echo
}

domain_is_hostname() {
    local d="${1:-}"
    [ -n "$d" ] || return 1
    if [[ "$d" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        return 1
    fi
    if [[ "$d" == *:* ]]; then
        return 1
    fi
    return 0
}

mirotalk_meet_hostname() {
    if domain_is_hostname "${DOMAIN:-}"; then
        echo "meet.${DOMAIN}"
    fi
}

mirotalk_public_scheme() {
    if is_yes "${SETUP_SSL:-n}"; then
        echo "https"
    else
        echo "http"
    fi
}

mirotalk_public_url() {
    # Hostname-Domain (Produktion): https?://meet.${DOMAIN} hinter Nginx/Apache
    # IP-Domain / kein DNS: http://${DOMAIN|LAN}:${PORT} direkt (kein meet.IP —
    # das wäre ohne Hosts-Datei im Browser nicht auflösbar).
    local host lan
    host=$(mirotalk_meet_hostname)
    if [ -n "$host" ]; then
        echo "$(mirotalk_public_scheme)://${host}"
        return 0
    fi
    if [ -n "${DOMAIN:-}" ]; then
        echo "http://${DOMAIN}:${MIROTALK_HOST_PORT:-3010}"
        return 0
    fi
    lan=$(hostname -I 2>/dev/null | awk '{print $1}')
    if [ -n "$lan" ]; then
        echo "http://${lan}:${MIROTALK_HOST_PORT:-3010}"
        return 0
    fi
    echo "http://127.0.0.1:${MIROTALK_HOST_PORT:-3010}"
}

mirotalk_portal_origin() {
    local scheme
    scheme=$(mirotalk_public_scheme)
    if [ -z "${DOMAIN:-}" ]; then
        return 0
    fi
    if domain_is_hostname "${DOMAIN}"; then
        echo "${scheme}://${DOMAIN}"
    else
        # Portal hinter Nginx :80, nicht :3010
        echo "http://${DOMAIN}"
    fi
}

print_manual_mirotalk_hint() {
    echo
    log_manual "=== MiroTalk SFU (Meetings) manuell einrichten ==="
    log_manual "  Produktion (Hostname + DNS + HTTPS):"
    log_manual "    - DNS A/AAAA: meet.\${DOMAIN} → Server"
    log_manual "    - Container host-network, HTTP nur 127.0.0.1:3010"
    log_manual "    - Nginx/Apache-vHost meet.\${DOMAIN} → 127.0.0.1:3010 (WebSocket, kein /mirotalk/-Prefix)"
    log_manual "    - Portal-.env: MIROTALK_URL=https://meet.\${DOMAIN}"
    log_manual "  LAN / nur IP (ohne DNS):"
    log_manual "    - MIROTALK_URL=http://SERVER-IP:3010 (nicht meet.IP — braucht Hosts-Datei)"
    log_manual "    - Container lauscht 0.0.0.0:3010, UFW 3010/tcp + 40000-40100 udp/tcp"
    log_manual "    - SFU_ANNOUNCED_IP=SERVER-IP (LAN), sonst WebRTC schwarz"
    log_manual "    - Ohne HTTPS blockieren Browser Kamera/Mikrofon (Secure Context) → Blackscreen"
    log_manual "  Portal-.env (Pflicht, identisch zu /var/lib/mirotalk-sfu/.env):"
    log_manual "    MIROTALK_ENABLED=True"
    log_manual "    MIROTALK_URL=… (öffentliche Meet-URL)"
    log_manual "    MIROTALK_API_URL=http://127.0.0.1:3010"
    log_manual "    MIROTALK_API_KEY=… (= API_KEY_SECRET)"
    log_manual "    MIROTALK_HOST_USER=portal"
    log_manual "    MIROTALK_HOST_PASSWORD=… (= HOST_USERS-Passwort)"
    log_manual "  Details: docs/Installation/INSTALLATION.md Schritt 6d"
    echo
}

is_profile_small() {
    case "${INSTALL_PROFILE:-}" in
        small|SMALL) return 0 ;;
        *) return 1 ;;
    esac
}

# QA G01: gthread + Redis bei mehreren Workern (SSE/SocketIO sonst inkonsistent)
enforce_gthread_redis_policy() {
    GUNICORN_WORKER_CLASS="${GUNICORN_WORKER_CLASS:-gthread}"
    if [ "${GUNICORN_WORKER_CLASS}" = "sync" ]; then
        log_warning "worker-class sync blockiert SSE — setze gthread (QA G01)"
        GUNICORN_WORKER_CLASS="gthread"
    fi

    local workers="${GUNICORN_WORKERS:-2}"
    if ! [[ "$workers" =~ ^[0-9]+$ ]]; then
        workers=2
        GUNICORN_WORKERS=2
    fi

    if [ "$workers" -le 1 ]; then
        return 0
    fi

    if is_yes "${SETUP_REDIS:-n}"; then
        return 0
    fi

    log_warning "Gunicorn workers=${workers} ohne Redis: SocketIO, Kanban-SSE und Rate-Limit sind multi-worker-unsicher."
    log_warning "Empfehlung (QA G01): Redis aktivieren oder --workers 1."

    if is_yes "${FORCE_MULTI_WORKER_NO_REDIS:-n}"; then
        log_warning "FORCE_MULTI_WORKER_NO_REDIS gesetzt — fortgesetzt auf eigenes Risiko."
        return 0
    fi

    if is_yes "${NON_INTERACTIVE:-n}"; then
        error_exit "workers>1 erfordert Redis (SETUP_REDIS / ohne --skip-redis), oder --workers 1, oder --force-multi-worker-no-redis."
    fi

    prompt_yes_no SETUP_REDIS "Redis jetzt einrichten (empfohlen bei ${workers} Workern)?" "j"
    if is_yes "${SETUP_REDIS:-n}"; then
        log_info "Redis wird eingerichtet — Multi-Worker OK."
        return 0
    fi

    prompt_yes_no _DROP_TO_ONE_WORKER "Stattdessen auf 1 Gunicorn-Worker wechseln?" "j"
    if is_yes "${_DROP_TO_ONE_WORKER:-n}"; then
        GUNICORN_WORKERS=1
        log_info "GUNICORN_WORKERS=1 (ohne Redis)."
        return 0
    fi

    error_exit "Abbruch: Multi-Worker ohne Redis nicht empfohlen. Redis aktivieren, --workers 1, oder --force-multi-worker-no-redis."
}

# Euro-Office / MiroTalk auf derselben Small-/2-GB-Box → OOM (QA F08)
wants_heavy_sidecars() {
    is_yes "${INSTALL_ONLYOFFICE:-n}" || is_yes "${INSTALL_MIROTALK:-n}"
}

enforce_small_vps_sidecar_policy() {
    if ! wants_heavy_sidecars; then
        return 0
    fi

    local mem_mib low_ram=0
    mem_mib=$(host_mem_mib)
    if [ "$mem_mib" -gt 0 ] && [ "$mem_mib" -lt 3072 ]; then
        low_ram=1
    fi

    if ! is_profile_small && [ "$low_ram" -ne 1 ]; then
        return 0
    fi

    log_warning "Schwerlast-Sidecars (Euro-Office / MiroTalk) auf derselben Maschine sprengen typisch 2-GB-Budgets (Idle-RAM + OOM)."
    log_warning "Empfehlung: Kern-Portal auf dieser VPS; Document Server / Meetings auf zweite Instanz oder managed Service."
    if [ "$mem_mib" -gt 0 ]; then
        log_warning "Erkanntes RAM: ~${mem_mib} MiB · Profil: ${INSTALL_PROFILE:-default}"
    fi

    if is_yes "${FORCE_HEAVY_SIDECARS:-n}"; then
        log_warning "FORCE_HEAVY_SIDECARS gesetzt — Installation fortgesetzt (auf eigenes Risiko)."
        return 0
    fi

    if is_yes "${NON_INTERACTIVE:-n}"; then
        error_exit "Small-/Low-RAM-Host: --onlyoffice/--mirotalk nur mit --force-heavy-sidecars (oder Sidecars weglassen / --profile small ohne diese Flags)."
    fi

    prompt_yes_no FORCE_HEAVY_SIDECARS \
        "Trotzdem Euro-Office/MiroTalk auf dieser Box installieren (nicht empfohlen)?" \
        "n"
    if is_yes "${FORCE_HEAVY_SIDECARS:-n}"; then
        log_warning "Fortgesetzt mit Schwerlast-Sidecars — Monitoring (free -h) empfohlen."
        return 0
    fi

    log_info "Schwerlast-Sidecars deaktiviert (Small-VPS-Policy)."
    INSTALL_ONLYOFFICE="n"
    INSTALL_MIROTALK="n"
}

# RAM in MiB (0 wenn unbekannt)
host_mem_mib() {
    local kb
    kb=$(awk '/MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null || echo 0)
    if [ -z "$kb" ] || [ "$kb" -le 0 ] 2>/dev/null; then
        echo 0
        return
    fi
    echo $((kb / 1024))
}

# Small-VPS-Defaults nur für noch leere Variablen (CLI behält Vorrang)
apply_install_profile() {
    case "${INSTALL_PROFILE:-}" in
        small|SMALL)
            INSTALL_PROFILE="small"
            log_info "Install-Profil: small (2 CPU / ~2 GB — schlanke Gunicorn-/DB-/Converter-Defaults)"
            GUNICORN_WORKERS="${GUNICORN_WORKERS:-2}"
            GUNICORN_THREADS="${GUNICORN_THREADS:-4}"
            INSTALL_DOCKER="${INSTALL_DOCKER:-n}"
            INSTALL_ONLYOFFICE="${INSTALL_ONLYOFFICE:-n}"
            INSTALL_EXCALIDRAW="${INSTALL_EXCALIDRAW:-n}"
            INSTALL_MIROTALK="${INSTALL_MIROTALK:-n}"
            DB_POOL_SIZE="${DB_POOL_SIZE:-5}"
            DB_MAX_OVERFLOW="${DB_MAX_OVERFLOW:-5}"
            FILE_CONVERTER_MAX_CONCURRENT="${FILE_CONVERTER_MAX_CONCURRENT:-1}"
            FILE_CONVERTER_MAX_GLOBAL="${FILE_CONVERTER_MAX_GLOBAL:-1}"
            MEDIA_DOWNLOADER_MAX_CONCURRENT="${MEDIA_DOWNLOADER_MAX_CONCURRENT:-1}"
            MEDIA_DOWNLOADER_MAX_GLOBAL="${MEDIA_DOWNLOADER_MAX_GLOBAL:-1}"
            ;;
        ""|default|standard)
            INSTALL_PROFILE="${INSTALL_PROFILE:-default}"
            GUNICORN_THREADS="${GUNICORN_THREADS:-8}"
            # QA G07: Pool pro Worker ≥ Threads (Default 8+4)
            DB_POOL_SIZE="${DB_POOL_SIZE:-8}"
            DB_MAX_OVERFLOW="${DB_MAX_OVERFLOW:-4}"
            ;;
        *)
            error_exit "Unbekanntes Install-Profil: ${INSTALL_PROFILE} (erlaubt: small, default)"
            ;;
    esac
}

# Bei wenig RAM interaktiv Small-Profil anbieten (nicht non-interactive erzwingen)
maybe_offer_small_profile() {
    if [ -n "${INSTALL_PROFILE:-}" ]; then
        return 0
    fi
    local mem_mib
    mem_mib=$(host_mem_mib)
    if [ "$mem_mib" -gt 0 ] && [ "$mem_mib" -lt 3072 ]; then
        log_warning "Wenig RAM erkannt (~${mem_mib} MiB). Für 2-GB-VPS ist das Profil „small“ empfohlen."
        if is_yes "$NON_INTERACTIVE"; then
            log_info "Non-Interactive: Profil bleibt default — mit --profile small explizit setzen."
            return 0
        fi
        prompt_yes_no INSTALL_PROFILE_SMALL "Small-VPS-Profil nutzen (2 Worker × 4 Threads, keine Docker-Schwerlast)?" "j"
        if is_yes "$INSTALL_PROFILE_SMALL"; then
            INSTALL_PROFILE="small"
        fi
    fi
}

init_defaults() {
    GUNICORN_PORT="${GUNICORN_PORT:-}"
    GUNICORN_WORKERS="${GUNICORN_WORKERS:-}"
    GUNICORN_THREADS="${GUNICORN_THREADS:-}"
    SETUP_GUNICORN="${SETUP_GUNICORN:-}"
    INSTALL_PROFILE="${INSTALL_PROFILE:-}"
    GIT_BRANCH="${GIT_BRANCH:-}"
    REPO_URL="${REPO_URL:-}"
    INSTALL_DIR="${INSTALL_DIR:-}"
    SETUP_WEBSERVER="${SETUP_WEBSERVER:-}"
    WEBSERVER_TYPE="${WEBSERVER_TYPE:-}"
    DOMAIN="${DOMAIN:-}"
    SETUP_SSL="${SETUP_SSL:-}"
    LETSENCRYPT_EMAIL="${LETSENCRYPT_EMAIL:-}"
    INSTALL_ONLYOFFICE="${INSTALL_ONLYOFFICE:-}"
    INSTALL_EXCALIDRAW="${INSTALL_EXCALIDRAW:-}"
    INSTALL_MIROTALK="${INSTALL_MIROTALK:-}"
    FORCE_HEAVY_SIDECARS="${FORCE_HEAVY_SIDECARS:-}"
    FORCE_MULTI_WORKER_NO_REDIS="${FORCE_MULTI_WORKER_NO_REDIS:-}"
    GUNICORN_WORKER_CLASS="${GUNICORN_WORKER_CLASS:-}"
    INSTALL_MEDIA_DOWNLOADER="${INSTALL_MEDIA_DOWNLOADER:-}"
    MEDIA_DOWNLOADER_COOKIES_FILE="${MEDIA_DOWNLOADER_COOKIES_FILE:-}"
    MEDIA_DOWNLOADER_PLAYER_CLIENT="${MEDIA_DOWNLOADER_PLAYER_CLIENT:-}"
    INSTALL_DOCKER="${INSTALL_DOCKER:-}"
    SETUP_MYSQL="${SETUP_MYSQL:-}"
    SETUP_REDIS="${SETUP_REDIS:-}"
    DB_NAME="${DB_NAME:-}"
    DB_USER="${DB_USER:-}"
    DB_PASS="${DB_PASS:-}"
    MYSQL_ROOT_PASS="${MYSQL_ROOT_PASS:-}"
    DB_POOL_SIZE="${DB_POOL_SIZE:-}"
    DB_MAX_OVERFLOW="${DB_MAX_OVERFLOW:-}"
    FILE_CONVERTER_MAX_CONCURRENT="${FILE_CONVERTER_MAX_CONCURRENT:-}"
    FILE_CONVERTER_MAX_GLOBAL="${FILE_CONVERTER_MAX_GLOBAL:-}"
    MEDIA_DOWNLOADER_MAX_CONCURRENT="${MEDIA_DOWNLOADER_MAX_CONCURRENT:-}"
    MEDIA_DOWNLOADER_MAX_GLOBAL="${MEDIA_DOWNLOADER_MAX_GLOBAL:-}"
    ENV_MODE="${ENV_MODE:-}"
    ENV_FILE="${ENV_FILE:-}"
    TIMEZONE="${TIMEZONE:-}"
    VAPID_CLAIM_EMAIL="${VAPID_CLAIM_EMAIL:-}"
    SETUP_FIREWALL="${SETUP_FIREWALL:-}"
    ALLOW_SSH="${ALLOW_SSH:-}"
    SSH_PORT="${SSH_PORT:-}"
    SSH_LIMIT="${SSH_LIMIT:-}"
    NON_INTERACTIVE="${NON_INTERACTIVE:-n}"
    CONTINUE_ON_ERROR="${CONTINUE_ON_ERROR:-n}"
    INSTALL_ABORTED="${INSTALL_ABORTED:-0}"
    MYSQL_ROOT_PASS_GENERATED="${MYSQL_ROOT_PASS_GENERATED:-0}"
    DB_PASS_GENERATED="${DB_PASS_GENERATED:-0}"
}
