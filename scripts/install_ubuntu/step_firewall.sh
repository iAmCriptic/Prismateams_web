#!/bin/bash
# Firewall einrichten (UFW – minimierte Angriffsfläche: nur Website + optional SSH)

step_firewall() {
    if ! is_yes "${SETUP_FIREWALL:-j}"; then
        log_info "Firewall-Einrichtung übersprungen (SETUP_FIREWALL=n)"
        return 2
    fi

    if ! command -v ufw >/dev/null 2>&1; then
        log_error "ufw ist nicht installiert"
        return 1
    fi

    # Grundprinzip: Eingehend alles blockieren, ausgehend erlauben
    ufw default deny incoming
    ufw default allow outgoing

    # Website-Ports freigeben (80/443 über Webserver-Profil oder direkt)
    if is_yes "${SETUP_WEBSERVER:-n}"; then
        if [ "${WEBSERVER_TYPE:-}" = "nginx" ]; then
            ufw allow 'Nginx Full' || { ufw allow 80/tcp; ufw allow 443/tcp; }
            log_info "Firewall: Website-Ports (NGINX 80/443) freigegeben"
        elif [ "${WEBSERVER_TYPE:-}" = "apache" ]; then
            ufw allow 'Apache Full' || { ufw allow 80/tcp; ufw allow 443/tcp; }
            log_info "Firewall: Website-Ports (Apache 80/443) freigegeben"
        else
            ufw allow 80/tcp
            ufw allow 443/tcp
            log_info "Firewall: Website-Ports (80/tcp, 443/tcp) freigegeben"
        fi
    else
        log_info "Webserver manuell – HTTP/HTTPS-Regeln (80/443) bei Bedarf manuell setzen"
    fi

    # MiroTalk-Medienports nur wenn Meetings aktiviert sind
    if is_yes "${INSTALL_MIROTALK:-n}"; then
        ufw allow "${MIROTALK_UDP_MIN:-40000}:${MIROTALK_UDP_MAX:-40100}/udp"
        ufw allow "${MIROTALK_UDP_MIN:-40000}:${MIROTALK_UDP_MAX:-40100}/tcp"
        log_info "Firewall: MiroTalk-Medienports ${MIROTALK_UDP_MIN:-40000}-${MIROTALK_UDP_MAX:-40100} (UDP/TCP) freigegeben"
        if ! domain_is_hostname "${DOMAIN:-}"; then
            ufw allow "${MIROTALK_HOST_PORT:-3010}/tcp"
            log_info "Firewall: MiroTalk-HTTP ${MIROTALK_HOST_PORT:-3010}/tcp freigegeben (kein meet.-Hostname)"
        fi
    fi

    # Optional: SSH freigeben (Standard: mit Rate-Limiting zum Brute-Force-Schutz)
    if is_yes "${ALLOW_SSH:-j}"; then
        local _ssh_port="${SSH_PORT:-22}"
        if is_yes "${SSH_LIMIT:-j}"; then
            ufw limit "${_ssh_port}/tcp"
            log_info "Firewall: SSH-Port ${_ssh_port}/tcp mit Rate-Limit (Brute-Force-Schutz) freigegeben"
        else
            ufw allow "${_ssh_port}/tcp"
            log_info "Firewall: SSH-Port ${_ssh_port}/tcp freigegeben"
        fi
    else
        log_info "Firewall: SSH nicht freigegeben (nur Website-Ports offen)"
    fi

    ufw --force enable
    log_success "Firewall (UFW) konfiguriert und aktiviert (eingehend: deny, nur benötigte Ports offen)"
    return 0
}
