#!/bin/bash
# Abschlussübersicht, Credentials, install-report.txt

print_step_table() {
    echo
    echo "Schritt-Übersicht"
    echo "=============="
    printf "%-18s %-14s %s\n" "SCHRITT" "STATUS" "NOTIZ"
    printf "%-18s %-14s %s\n" "------" "------" "-----"
    local i
    for i in "${!STEP_IDS[@]}"; do
        printf "%-18s %-14s %s\n" \
            "${STEP_TITLES[$i]}" \
            "$(status_label "${STEP_STATUSES[$i]}")" \
            "${STEP_NOTES[$i]}"
    done
    echo
}

write_install_report() {
    local report_file="${INSTALL_DIR}/install-report.txt"
    if [ -z "${INSTALL_DIR:-}" ] || [ ! -d "${INSTALL_DIR:-}" ]; then
        report_file="/tmp/teamportal-install-report.txt"
    fi

    {
        echo "Team Portal – Installationsbericht"
        echo "Erstellt: $(date -Iseconds 2>/dev/null || date)"
        echo "Ubuntu: ${UBUNTU_VERSION_ID:-?} (${UBUNTU_CODENAME:-?})"
        echo "Abbruch: ${INSTALL_ABORTED:-0}"
        echo
        echo "Konfiguration"
        echo "-------------"
        echo "Installationspfad: ${INSTALL_DIR:-}"
        echo "Repository: ${REPO_URL:-}"
        echo "Branch: ${GIT_BRANCH:-<default>}"
        echo "Install-Profil: ${INSTALL_PROFILE:-default}"
        echo "Gunicorn-Port: ${GUNICORN_PORT:-}"
        echo "Gunicorn-Worker: ${GUNICORN_WORKERS:-}"
        echo "Gunicorn-Threads: ${GUNICORN_THREADS:-}"
        echo "Gunicorn-Service: ${SETUP_GUNICORN:-}"
        echo "Webserver: ${WEBSERVER_TYPE:-manuell} (Setup=${SETUP_WEBSERVER:-})"
        echo "Domain: ${DOMAIN:-}"
        echo "SSL: ${SETUP_SSL:-}"
        if is_yes "${SETUP_SSL:-n}"; then
            echo "SESSION_COOKIE_SECURE: True"
        else
            echo "SESSION_COOKIE_SECURE: False (HTTP – bei späteren HTTPS auf True setzen)"
        fi
        echo "MySQL: ${SETUP_MYSQL:-}"
        echo "Redis: ${SETUP_REDIS:-}"
        echo "Euro-Office: ${INSTALL_ONLYOFFICE:-}"
        echo "Excalidraw: ${INSTALL_EXCALIDRAW:-}"
        echo "MiroTalk: ${INSTALL_MIROTALK:-}"
        echo "FFmpeg: ${INSTALL_MEDIA_DOWNLOADER:-}"
        echo ".env-Modus: ${ENV_MODE:-}"
        echo
        echo "Schritte"
        echo "--------"
        local i
        for i in "${!STEP_IDS[@]}"; do
            echo "${STEP_IDS[$i]} | ${STEP_STATUSES[$i]} | ${STEP_TITLES[$i]} | ${STEP_NOTES[$i]}"
        done
        echo
        echo "Zugangsdaten (sicher aufbewahren!)"
        echo "----------------------------------"
        if is_yes "${SETUP_MYSQL:-n}"; then
            echo "Datenbank: ${DB_NAME:-}"
            echo "DB-Benutzer: ${DB_USER:-}"
            echo "DB-Passwort: ${DB_PASS:-}"
            echo "MySQL Root-Passwort: ${MYSQL_ROOT_PASS:-}"
        fi
        if [ -n "${ONLYOFFICE_SECRET:-}" ]; then
            echo "Euro-Office JWT / ONLYOFFICE_SECRET_KEY: ${ONLYOFFICE_SECRET}"
        fi
        if is_yes "${INSTALL_MIROTALK:-n}"; then
            echo "MiroTalk URL: $(mirotalk_public_url)"
            echo "MiroTalk Host-User: ${MIROTALK_HOST_USER:-portal}"
            echo "MiroTalk Host-Passwort: ${MIROTALK_HOST_PASSWORD:-}"
            echo "MiroTalk API-Key: ${MIROTALK_API_KEY:-}"
            echo "MiroTalk Secrets: müssen mit /var/lib/mirotalk-sfu/.env übereinstimmen"
            if [ -z "$(mirotalk_meet_hostname)" ]; then
                echo "MiroTalk-Modus: IP/LAN (direkt Port ${MIROTALK_HOST_PORT:-3010})"
            else
                echo "MiroTalk-Modus: Hostname $(mirotalk_meet_hostname) hinter Webserver"
            fi
            if ! is_yes "${SETUP_SSL:-n}"; then
                echo "MiroTalk HTTPS: nein — WebRTC/Kamera unter http:// oft blockiert (Blackscreen)"
            fi
        fi
        echo
        echo "Weitere Keys liegen in: ${INSTALL_DIR}/.env"
        echo "  SECRET_KEY, VAPID_*, CREDENTIAL_ENCRYPTION_KEY, MUSIC_ENCRYPTION_KEY, TOTP_ENCRYPTION_KEY"
    } > "$report_file"

    chmod 600 "$report_file" 2>/dev/null || true
    chown www-data:www-data "$report_file" 2>/dev/null || true
    echo "$report_file"
}

print_summary() {
    if [ "${INSTALL_ABORTED:-0}" = "1" ]; then
        log_warning "=== Installation abgebrochen / unvollständig ==="
    else
        log_success "=== Installation abgeschlossen ==="
    fi

    print_step_table

    echo "Konfiguration"
    echo "============="
    echo "Ubuntu: ${UBUNTU_VERSION_ID:-?} (${UBUNTU_CODENAME:-?})"
    echo "Installationspfad: ${INSTALL_DIR:-}"
    echo "Repository: ${REPO_URL:-}"
    echo "Branch: ${GIT_BRANCH:-<default>}"
    echo "Install-Profil: ${INSTALL_PROFILE:-default}"
    echo "Gunicorn-Port: ${GUNICORN_PORT:-}"
    if is_yes "${SETUP_GUNICORN:-n}"; then
        echo "Gunicorn: eingerichtet (${GUNICORN_WORKERS:-2} Worker × ${GUNICORN_THREADS:-8} Threads)"
    else
        echo "Gunicorn: manuell"
    fi
    if is_yes "${SETUP_WEBSERVER:-n}"; then
        echo "Webserver: ${WEBSERVER_TYPE} (${DOMAIN})"
    else
        echo "Webserver: manuell"
    fi
    if is_yes "${SETUP_SSL:-n}"; then
        echo "SSL / Cookies: HTTPS aktiv, SESSION_COOKIE_SECURE=True"
    else
        echo "SSL / Cookies: kein SSL → SESSION_COOKIE_SECURE=False in .env"
        echo "  (Wichtig: bei HTTP muss das Flag False bleiben, sonst Login/Setup kaputt)"
        echo "  Nach Let's Encrypt: SESSION_COOKIE_SECURE=True setzen und Service neu starten"
    fi
    echo

    echo "Zugangsdaten"
    echo "============"
    if is_yes "${SETUP_MYSQL:-n}"; then
        echo "Datenbank: ${DB_NAME}"
        echo "Datenbank-Benutzer: ${DB_USER}"
        echo "Datenbank-Passwort: ${DB_PASS}"
        echo "MySQL Root-Passwort: ${MYSQL_ROOT_PASS}"
        if [ "${MYSQL_ROOT_PASS_GENERATED:-0}" = "1" ] || [ "${DB_PASS_GENERATED:-0}" = "1" ]; then
            echo "(Passwörter wurden vom Skript generiert – bitte sicher speichern!)"
        fi
    else
        echo "MySQL: nicht vom Skript eingerichtet"
    fi
    if [ -n "${ONLYOFFICE_SECRET:-}" ]; then
        echo "Euro-Office JWT / ONLYOFFICE_SECRET_KEY: ${ONLYOFFICE_SECRET}"
    fi
    if is_yes "${INSTALL_MIROTALK:-n}"; then
        echo "MiroTalk: $(mirotalk_public_url)"
        echo "MiroTalk Host-User: ${MIROTALK_HOST_USER:-portal}"
        echo "MiroTalk Host-Passwort: ${MIROTALK_HOST_PASSWORD:-}"
        echo "MiroTalk API-Key: ${MIROTALK_API_KEY:-}"
        echo "  (Portal-.env und /var/lib/mirotalk-sfu/.env müssen diese Werte teilen)"
        _meet_host=$(mirotalk_meet_hostname)
        if [ -n "$_meet_host" ]; then
            echo "DNS: A/AAAA-Record ${_meet_host} auf diesen Server zeigen lassen"
        else
            echo "Hinweis: IP-/LAN-Modus — Meetings über Port ${MIROTALK_HOST_PORT:-3010} (kein meet.-Hostname)"
            echo "Firewall: ${MIROTALK_HOST_PORT:-3010}/tcp sowie ${MIROTALK_UDP_MIN:-40000}-${MIROTALK_UDP_MAX:-40100} udp/tcp"
        fi
        if ! is_yes "${SETUP_SSL:-n}"; then
            echo "WARNUNG: Kein SSL — Browser blockieren Kamera/Mikrofon unter http://… (Meetings-Blackscreen)."
            echo "  Für produktive Calls: HTTPS für Portal und Meet einrichten."
        fi
    fi
    echo "Weitere Secrets: ${INSTALL_DIR}/.env"
    echo

    local report_path
    report_path=$(write_install_report)
    log_info "Bericht gespeichert: $report_path"
    echo

    echo "Nächste Schritte"
    echo "================"
    echo "1. Haupt-E-Mail direkt im Browser-Setup (oder später unter Einstellungen -> E-Mail-Modul) einrichten"
    if ! is_yes "${SETUP_WEBSERVER:-n}"; then
        echo "2. Webserver manuell einrichten (docs/Installation/INSTALLATION.md)"
    else
        echo "2. Domain erreichbar prüfen"
    fi
    if is_yes "${SETUP_GUNICORN:-n}"; then
        echo "3. Logs: journalctl -u teamportal -n 50"
        echo "4. Portal öffnen und Admin über Setup-Assistent anlegen"
    else
        echo "3. Gunicorn manuell starten, dann Setup-Assistent"
    fi
    echo

    if ! is_yes "${SETUP_WEBSERVER:-n}"; then print_manual_webserver_hint; fi
    if ! is_yes "${SETUP_FIREWALL:-j}"; then print_manual_firewall_hint; fi
    if ! is_yes "${INSTALL_ONLYOFFICE:-n}"; then print_manual_onlyoffice_hint; fi
    if ! is_yes "${INSTALL_EXCALIDRAW:-n}"; then print_manual_excalidraw_hint; fi
    if ! is_yes "${INSTALL_MIROTALK:-n}"; then print_manual_mirotalk_hint; fi
    if ! is_yes "${INSTALL_MEDIA_DOWNLOADER:-n}"; then print_manual_media_downloader_hint; fi
    if ! is_yes "${SETUP_GUNICORN:-n}"; then print_manual_gunicorn_hint; fi
    if ! is_yes "${SETUP_MYSQL:-n}"; then print_manual_mysql_hint; fi
    if ! is_yes "${SETUP_REDIS:-n}"; then print_manual_redis_hint; fi

    echo "Service-Status:"
    echo "  systemctl status teamportal"
    if is_yes "${SETUP_WEBSERVER:-n}"; then
        if [ "$WEBSERVER_TYPE" = "nginx" ]; then
            echo "  systemctl status nginx"
        elif [ "$WEBSERVER_TYPE" = "apache" ]; then
            echo "  systemctl status apache2"
        fi
    fi
    if is_yes "${INSTALL_ONLYOFFICE:-n}" || is_yes "${INSTALL_EXCALIDRAW:-n}" || is_yes "${INSTALL_MIROTALK:-n}"; then
        echo "  docker ps"
    fi
    echo
}
