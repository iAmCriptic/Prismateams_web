#!/bin/bash
# Interaktive Abfragen – Docker-Installer

gather_information() {
    log_info "=== Konfigurationsabfrage (Docker) ==="

    prompt_or_default INSTALL_DIR "Installationspfad" "/var/www/teamportal"
    prompt_or_default REPO_URL "Git-Repository-URL" "$DEFAULT_REPO_URL"
    if [ -z "$GIT_BRANCH" ] && ! is_yes "$NON_INTERACTIVE"; then
        read -r -p "Git-Branch (leer = Default-Branch): " GIT_BRANCH
    elif [ -n "$GIT_BRANCH" ]; then
        log_info "Git-Branch (via Option): $GIT_BRANCH"
    fi

    prompt_or_default APP_HOST_PORT "App Host-Port (Loopback → Container)" "5000"
    prompt_or_default TIMEZONE "Zeitzone" "Europe/Berlin"
    prompt_or_default VAPID_CLAIM_EMAIL "VAPID Claim E-Mail" "admin@example.com"

    log_info ""
    log_info "=== Sidecars & Zusatzdienste (Standard: alle aktiv / Opt-Out) ==="
    local mem_kb mem_gb
    mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
    mem_gb=$((mem_kb / 1024 / 1024))
    if [ "$mem_gb" -gt 0 ] && [ "$mem_gb" -lt 4 ]; then
        log_warning "Erkannt: ca. ${mem_gb} GB RAM. Euro-Office empfiehlt mindestens 4 GB RAM."
    fi

    prompt_yes_no INSTALL_ONLYOFFICE "Euro-Office Document Server installieren? (≥4 GB RAM)" "j"
    prompt_yes_no INSTALL_EXCALIDRAW "Excalidraw-Room (Live-Kollaboration) installieren?" "j"
    prompt_yes_no INSTALL_MIROTALK "MiroTalk SFU (Video-Meetings) installieren?" "j"

    log_info ""
    log_info "=== Webserver (Host-Reverse-Proxy) ==="
    prompt_yes_no SETUP_WEBSERVER "Nginx/Apache als Proxy vor den Containern einrichten?" "j"
    if is_yes "$SETUP_WEBSERVER"; then
        prompt_or_default WEBSERVER_TYPE "Webserver (nginx/apache)" "nginx"
        if [[ "$WEBSERVER_TYPE" != "nginx" && "$WEBSERVER_TYPE" != "apache" ]]; then
            log_warning "Ungültig – verwende nginx"
            WEBSERVER_TYPE="nginx"
        fi
        prompt_or_default DOMAIN "Domain oder IP-Adresse" ""
        if [ -z "$DOMAIN" ]; then
            error_exit "Domain/IP ist für den Webserver erforderlich"
        fi
        prompt_yes_no SETUP_SSL "SSL mit Let's Encrypt einrichten?" "n"
        if is_yes "$SETUP_SSL"; then
            prompt_or_default LETSENCRYPT_EMAIL "E-Mail für Let's Encrypt" "webmaster@$DOMAIN"
        fi
    else
        WEBSERVER_TYPE=""
        SETUP_SSL="n"
        if [ -z "$DOMAIN" ] && ! is_yes "$NON_INTERACTIVE"; then
            read -r -p "Domain oder IP (optional, für URLs/Doku): " DOMAIN
        fi
    fi

    log_info ""
    log_info "=== Firewall einrichten (UFW) ==="
    log_info "Grundprinzip: Eingehend alles blockieren, nur Website (+ optional SSH) öffnen."
    prompt_yes_no SETUP_FIREWALL "Firewall (UFW) automatisch einrichten (empfohlen)?" "j"
    if is_yes "$SETUP_FIREWALL"; then
        prompt_yes_no ALLOW_SSH "SSH-Zugang in der Firewall öffnen? (Optional; bei 'n' nur Website-Ports)" "j"
        if is_yes "$ALLOW_SSH"; then
            prompt_or_default SSH_PORT "SSH-Port" "22"
            if ! [[ "$SSH_PORT" =~ ^[0-9]+$ ]] || [ "$SSH_PORT" -lt 1 ] || [ "$SSH_PORT" -gt 65535 ]; then
                error_exit "Ungültiger SSH-Port: $SSH_PORT"
            fi
            prompt_yes_no SSH_LIMIT "SSH-Brute-Force-Schutz (ufw limit statt allow) aktivieren?" "j"
        else
            SSH_PORT="${SSH_PORT:-22}"
            SSH_LIMIT="${SSH_LIMIT:-n}"
            log_warning "SSH wird NICHT in der Firewall geöffnet – stellen Sie sicher, dass Sie Console-/VPN-Zugriff haben!"
        fi
    else
        ALLOW_SSH="${ALLOW_SSH:-n}"
        SSH_PORT="${SSH_PORT:-22}"
        SSH_LIMIT="${SSH_LIMIT:-j}"
    fi

    log_info ""
    log_info "Zusammenfassung vor Start:"
    log_info "  Install-Dir: $INSTALL_DIR"
    log_info "  App-Port:    127.0.0.1:${APP_HOST_PORT}"
    log_info "  OnlyOffice:  $INSTALL_ONLYOFFICE | Excalidraw: $INSTALL_EXCALIDRAW | MiroTalk: $INSTALL_MIROTALK"
    log_info "  Webserver:   ${SETUP_WEBSERVER:-n} (${WEBSERVER_TYPE:-none}) Domain=${DOMAIN:-}"
    if is_yes "${SETUP_FIREWALL:-j}"; then
        if is_yes "${ALLOW_SSH:-j}"; then
            log_info "  Firewall:    ja (Website + SSH Port ${SSH_PORT:-22}$(is_yes "${SSH_LIMIT:-j}" && echo " [limit]" || echo ""))"
        else
            log_info "  Firewall:    ja (nur Website, SSH geschlossen)"
        fi
    else
        log_info "  Firewall:    übersprungen (manuell)"
    fi
    if ! is_yes "$NON_INTERACTIVE"; then
        read -r -p "Fortfahren? (j/n): " -n 1 REPLY
        echo
        if [[ ! $REPLY =~ ^[JjYy]$ ]]; then
            error_exit "Abgebrochen"
        fi
    fi
}
