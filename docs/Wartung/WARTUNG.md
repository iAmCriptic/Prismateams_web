<p align="center">
  <img src="../../app/static/img/logo.png" alt="Prismateams Logo" width="96">
</p>

<h1 align="center">Prismateams – Wartung</h1>

<p align="center">
  <strong>Dokumentation · Version 3.5.4</strong><br>
  <img src="https://img.shields.io/badge/Version-3.5.4-2563eb?style=flat-square" alt="Version 3.5.4">
</p>

<p align="center">
  <a href="../README.md">Übersicht</a> ·
  <a href="../Installation/INSTALLATION.md">Installation</a> ·
  <a href="../Installation/INSTALLATION_SCRIPT.md">Ubuntu-Skript</a> ·
  <a href="ERROR_HANDLING.md">Fehlerbehebung</a>
</p>

---

Laufender Betrieb von **Prismateams 3.5.4**: Logs, Neustart, Updates, Migrationen, Backups und Performance.

Bei Fehlern: [ERROR_HANDLING.md](ERROR_HANDLING.md)

> **Hinweis:** Standard nach Skript-Installation: Installationsverzeichnis oft `/var/www/teamportal`, systemd-Service `teamportal`. Abweichungen stehen in `$INSTALL_DIR/install-report.txt`.

## Logs überprüfen

```bash
# Team Portal Service Logs (Systemd)
sudo journalctl -u teamportal -f
sudo journalctl -u teamportal -n 100

# Nginx Logs
sudo tail -f /var/log/nginx/access.log
sudo tail -f /var/log/nginx/error.log

# Redis Logs
sudo journalctl -u redis-server -f

# Euro-Office / Document Server Logs (falls installiert)
sudo docker logs -f eurooffice-documentserver
# Legacy: sudo docker logs -f onlyoffice-documentserver

# Excalidraw-Room Logs (falls installiert)
sudo docker logs -f excalidraw-room

# MiroTalk SFU Logs (falls installiert)
sudo docker logs -f mirotalksfu
```

### Datenschutz in Logs

- App-Logs maskieren E-Mail-Adressen über `app.utils.log_privacy.mask_email` (z. B. `j***@e***.com`).
- Log-Level: `LOG_LEVEL=INFO` (Produktion) bzw. `WARNING` für weniger Detail; siehe `docs/Installation/env.example`.
- journald-Retention begrenzen, z. B. in `/etc/systemd/journald.conf`:
  - `SystemMaxUse=500M` und/oder `MaxRetentionSec=30day`
  - danach `sudo systemctl restart systemd-journald`
- Nginx-Access-Logs können weiterhin Query-Strings enthalten — Rotation/Retention über `logrotate` steuern; Zugriffe auf Log-Dateien beschränken.

## Anwendung neu starten

```bash
sudo systemctl restart teamportal
sudo systemctl status teamportal
```

## Docker-Container neu starten (falls installiert)

```bash
# Euro-Office neu starten (falls installiert)
sudo docker restart eurooffice-documentserver
# Legacy: sudo docker restart onlyoffice-documentserver

# Excalidraw-Room neu starten (falls installiert)
sudo docker restart excalidraw-room

# MiroTalk SFU neu starten (falls installiert)
sudo docker restart mirotalksfu
```

## Updates einspielen

**WICHTIG:** Erstellen Sie vor jedem Update ein Backup der Datenbank und des Upload-Verzeichnisses! (siehe [Backup erstellen](#backup-erstellen))

**Force Update (empfohlen, überschreibt lokale Änderungen)**

Diese Variante ist die empfohlene Update-Methode, sofern Sie keine eigenen Code-Änderungen im Repository haben. Bei lokalen Anpassungen besser mit `git stash` arbeiten.

```bash
cd /var/www/teamportal

# Aktuelle Änderungen vom Remote-Repository abrufen
sudo -u www-data git fetch origin

# Lokale Änderungen verwerfen und auf den neuesten Stand bringen
# Ersetzen Sie "main" durch "master", falls Sie den master-Branch verwenden
sudo -u www-data git reset --hard origin/main

# Dependencies aktualisieren
sudo ./venv/bin/pip install -r requirements.txt

# Anwendung neu starten
sudo systemctl restart teamportal
```

Optional:
```bash
# Integration Hycanvas Automatisch eirnichten
sudo bash migrations/migrate_hycanvas.sh
```

**Hinweis:** Wenn Sie den `master`-Branch statt `main` verwenden, ersetzen Sie `origin/main` durch `origin/master` im `git reset`-Befehl.

## Datenbank-Migrationen ausführen

**Wichtig:** Bei einer Neuinstallation werden die Datenbank und alle Tabellen automatisch beim ersten Start angelegt. Sie müssen keine Tabellen manuell erstellen!

**Migrationen sind nur erforderlich, wenn Sie von einer älteren Version aktualisieren** (z. B. von 2.5 auf 3.x).

```bash
cd /var/www/teamportal

# Empfohlen: alle ausstehenden Migrationen (inkl. Voll-Upgrade)
sudo -u www-data bash -c "source venv/bin/activate && python migrations/run_all.py"

# Gezielt: modellbasierter Voll-Upgrade/Repair von Legacy 2.5+ (ab 3.1.0)
# sudo -u www-data bash -c "source venv/bin/activate && python migrations/migrate_to_3_1_0.py"
# Erneut erzwingen:
# sudo -u www-data bash -c "source venv/bin/activate && python migrations/migrate_to_3_1_0.py --force"
```

**Hinweis:** `migrate_to_3_1_0.py` ist die konsolidierte Upgrade-Migration (ersetzt frühere Einzel-Skripte und 3.0.1). Sie zieht fehlende Tabellen und Spalten aus den Models nach und führt Daten-Backfills aus (Kalender, Shares, Quotas, Multi-Mailbox, Google Login, …). Das Skript ist idempotent und für Upgrades von 2.5+ gedacht. Timeout bei großen DBs ggf. über `PRISMATEAMS_MIGRATION_TIMEOUT` erhöhen (Standard 900s).

## Docker-Container aktualisieren (falls installiert)

```bash
# Euro-Office aktualisieren (falls installiert)
# Fonts-Volume beibehalten (nur mscorefonts, keine Carlito-/Liberation-Duplikate).
# Der neue Container indexiert das Volume beim Start selbst.
sudo docker stop eurooffice-documentserver
sudo docker rm eurooffice-documentserver
sudo docker pull ghcr.io/euro-office/documentserver:latest
sudo mkdir -p /var/lib/eurooffice/DocumentServer/logs/{adminpanel,converter,docservice,metrics}
sudo mkdir -p /var/lib/eurooffice/DocumentServer/data/App_Data
sudo chmod -R a+rwX /var/lib/eurooffice/DocumentServer/data /var/lib/eurooffice/DocumentServer/logs
# Config nur seeden, wenn default.json fehlt (sonst JWT/local.json behalten)
if [ ! -f /var/lib/eurooffice/DocumentServer/config/default.json ]; then
    sudo docker create --name eurooffice-seed ghcr.io/euro-office/documentserver:latest
    sudo docker cp eurooffice-seed:/etc/euro-office/documentserver/. /var/lib/eurooffice/DocumentServer/config/
    sudo docker rm eurooffice-seed
fi
sudo docker run -d --restart=always \
    --name eurooffice-documentserver \
    -p 127.0.0.1:8080:80 \
    -v /var/lib/eurooffice/DocumentServer/logs:/var/log/euro-office/documentserver \
    -v /var/lib/eurooffice/DocumentServer/data:/var/lib/euro-office/documentserver \
    -v /var/lib/eurooffice/DocumentServer/config:/etc/euro-office/documentserver \
    -v /var/lib/eurooffice/DocumentServer/fonts:/usr/share/fonts/truetype/custom \
    -e JWT_ENABLED=true \
    -e JWT_SECRET=dein-jwt-secret-key-hier \
    -e JWT_HEADER=Authorization \
    -e ALLOW_PRIVATE_IP_ADDRESS=true \
    ghcr.io/euro-office/documentserver:latest

# Font-Index: der neue Container indexiert das Fonts-Volume beim Start selbst.
# documentserver-generate-allfonts.sh nicht extra gegen den laufenden Editor ausführen
# (zerstört Calibri→Carlito). Nur mscorefonts im Volume, keine Carlito-/Liberation-Duplikate.

# Excalidraw aktualisieren (falls installiert)
sudo docker stop excalidraw-room
sudo docker rm excalidraw-room
sudo docker pull excalidraw/excalidraw-room:latest
sudo docker run -d -p 127.0.0.1:8082:80 --restart=always \
    --name excalidraw-room \
    -e PORT=80 \
    excalidraw/excalidraw-room:latest
```

### Optional: OnlyOffice → Euro-Office wechseln

Bestehende Installationen **müssen nicht** umstellen. `/onlyoffice` in der `.env` und der Legacy-Container bleiben gültig.

Freiwilliger Wechsel:

1. Nginx/Apache um `/eurooffice`-Location ergänzen (siehe Installer-Templates) und reload
2. Alten Container stoppen/entfernen: `docker stop onlyoffice-documentserver && docker rm onlyoffice-documentserver`
3. Euro-Office-Container wie oben starten (neues Volume-Layout; Fonts ggf. neu kopieren)
4. In `.env` entweder `ONLYOFFICE_DOCUMENT_SERVER_URL=/eurooffice` setzen **oder** `/onlyoffice` behalten (beide Prefixe zeigen auf denselben Port)
5. `ONLYOFFICE_SECRET_KEY` unverändert lassen (gleicher JWT_SECRET)
6. `systemctl restart teamportal`

## Backup erstellen

```bash
# Datenbank-Backup
sudo mysqldump -u teamportal -p teamportal > backup_$(date +%Y%m%d).sql

# Upload-Verzeichnis sichern
sudo tar -czf uploads_backup_$(date +%Y%m%d).tar.gz /var/www/teamportal/uploads/

# Euro-Office Daten sichern (falls installiert)
sudo tar -czf eurooffice_backup_$(date +%Y%m%d).tar.gz /var/lib/eurooffice/
# Legacy: sudo tar -czf onlyoffice_backup_$(date +%Y%m%d).tar.gz /var/lib/onlyoffice/
```

## Optionale Services deaktivieren

### Euro-Office / Document Server deaktivieren

```bash
# 1. Container stoppen
sudo docker stop eurooffice-documentserver
# Legacy: sudo docker stop onlyoffice-documentserver

# 2. .env-Datei bearbeiten
sudo nano /var/www/teamportal/.env
# Setzen Sie: ONLYOFFICE_ENABLED=False

# 3. Nginx-Konfiguration bearbeiten
sudo nano /etc/nginx/sites-available/teamportal
# Entfernen Sie die /eurooffice-, /onlyoffice- und /cache-Location-Blöcke

# 4. Nginx neu laden
sudo nginx -t
sudo systemctl reload nginx

# 5. Anwendung neu starten
sudo systemctl restart teamportal
```

### Excalidraw deaktivieren

```bash
# 1. Container stoppen
sudo docker stop excalidraw-room

# 2. .env-Datei bearbeiten
sudo nano /var/www/teamportal/.env
# Setzen Sie: EXCALIDRAW_ENABLED=False

# 3. Nginx-Konfiguration bearbeiten
sudo nano /etc/nginx/sites-available/teamportal
# Entfernen Sie den /excalidraw-room/ Location-Block

# 4. Nginx neu laden
sudo nginx -t
sudo systemctl reload nginx

# 5. Anwendung neu starten
sudo systemctl restart teamportal
```

## Performance-Optimierung

### Kleine VPS (2 CPU / ~2 GB RAM)

Ziel: 2–4 gleichzeitige Nutzer mit Kernmodulen und File-Converter — **ohne** Euro-Office/MiroTalk auf derselben Box.

**Neue Installation:**

```bash
sudo bash scripts/install_ubuntu.sh --profile small --webserver nginx --domain example.com
```

Das Profil setzt u. a. Gunicorn `2` Worker × `4` Threads, `DB_POOL_SIZE=5`, Converter-/Media-**Global**-Caps auf `1`, und Docker-Schwerlast-Defaults auf aus.

**Bestehende Installation anpassen:**

```bash
# 1) systemd: Threads von 8 auf 4
sudo nano /etc/systemd/system/teamportal.service
# --workers 2
# --threads 4
sudo systemctl daemon-reload
sudo systemctl restart teamportal

# 2) .env Caps (OOM-Schutz bei LibreOffice/FFmpeg)
sudo nano /var/www/teamportal/.env
```

```env
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=5
FILE_CONVERTER_MAX_CONCURRENT=1
FILE_CONVERTER_MAX_GLOBAL=1
MEDIA_DOWNLOADER_MAX_CONCURRENT=1
MEDIA_DOWNLOADER_MAX_GLOBAL=1
REDIS_ENABLED=True
```

```bash
sudo systemctl restart teamportal
```

**Checkliste:**

```bash
free -h
systemctl status teamportal redis-server nginx --no-pager
journalctl -u teamportal -n 40 --no-pager
```

- Redis muss an sein bei mehreren Workern (SocketIO / Kanban-SSE / Rate-Limit).
- Euro-Office und MiroTalk **nicht** auf derselben 2-GB-Maschine betreiben.
  Der Installer blockiert das bei `--profile small` bzw. RAM &lt; ~3 GB (Interaktiv: Abfrage;
  Non-Interactive: Abbruch). Nur mit `--force-heavy-sidecars` überschreibbar — Document
  Server / Meetings besser auf eine **zweite VPS** oder managed Service auslagern.
- `FILE_CONVERTER_MAX_GLOBAL=1` begrenzt LibreOffice systemweit (nicht nur pro User).

### Gunicorn-Worker anpassen

```bash
# In /etc/systemd/system/teamportal.service
# Produktion: worker-class gthread, 2–4 Worker × 8 Threads (mit Redis).
# Small-VPS: 2 Worker × 4 Threads.
# sync-Worker + SSE (/sse/events/dashboard u. a.) = Worker-Starvation (Seitenladen mehrere Sekunden).
# Timeout 180s: hängende Requests geben den Slot frei; Converter/Downloads laufen im Thread.
# DB-Pool ist pro Worker: DB_POOL_SIZE + DB_MAX_OVERFLOW ≥ --threads (Default 8+4).
sudo nano /etc/systemd/system/teamportal.service
# --worker-class gthread
# --workers 2  (oder 3–4 bei mehr CPU/RAM)
# --threads 8  (Small-VPS: 4)
# --timeout 180
# --max-requests 1000 --max-requests-jitter 100
sudo systemctl daemon-reload
sudo systemctl restart teamportal
```

Bei Threads erhöhen auch `.env` anpassen, z. B. `--threads 12` → `DB_POOL_SIZE=12` / `DB_MAX_OVERFLOW=4`.

Symptom bei falscher Klasse (`sync`): `journalctl -u teamportal` zeigt wiederholt `WORKER TIMEOUT` auf `/sse/events/dashboard`.
Der Installer erzwingt bei `sync` automatisch `gthread`. Bei **workers &gt; 1** ist Redis Pflicht
(Installer: Redis aktivieren, auf 1 Worker wechseln, oder bewusst `--force-multi-worker-no-redis`).

**SSE-Idle (Thread-Freigabe):** Streams schließen nach TTL und reconnecten (EventSource). Optional in `.env`:

```env
SSE_MAX_STREAM_SECONDS=45
SSE_HEARTBEAT_SECONDS=15
```

Werte werden auf 15–120 s (TTL) bzw. sinnvoll zum TTL geclampt. Kürzer = schneller freiwerdende Threads; länger = weniger Reconnects.

**Hinweis:** Für mehrere Worker und Kanban-SSE muss Redis installiert und in `.env` konfiguriert sein (`REDIS_ENABLED=True`). Ohne Redis pollt das Kanban-Board inkrementell (kein Full-Redraw).

### Nginx Caching (Static / Browser — kein HTML-proxy_cache)

Statische Assets werden von Flask mit `SEND_FILE_MAX_AGE_DEFAULT` (Default 1 Jahr)
ausgeliefert. Nginx liefert `/static` direkt und setzt `immutable` — **Pflicht** bei Produktion ohne
direkten Flask-Static-Serve.

**Wichtig:** Ein allgemeiner Nginx-`proxy_cache` für HTML-Seiten ist für diese App **nicht** sinnvoll
(Session-Cookies, CSRF, personalisierte Inhalte). Caching betrifft nur Static/Uploads und Browser-Expires.

Der Installer setzt bereits `/static` + Gzip + `open_file_cache`. Manuell nachziehen:

```bash
sudo nano /etc/nginx/sites-available/teamportal
```

Füge hinzu (falls noch nicht vorhanden):

```nginx
# Cache für statische Dateien
# Sicher nur mit Cache-Busting: App hängt ?v=<ABOUT_BUILD_NUMBER> an Static-URLs.
location /static {
    alias /var/www/teamportal/app/static;
    expires 30d;
    add_header Cache-Control "public, immutable";
    access_log off;
}

# Service Worker darf nicht long-gecacht werden
location = /sw.js {
    proxy_pass http://teamportal_backend;
    proxy_set_header Host $host;
    add_header Cache-Control "no-cache, no-store, must-revalidate";
    expires off;
}
```

Optional (http-Kontext, z. B. `/etc/nginx/conf.d/teamportal-open-file-cache.conf`):

```nginx
open_file_cache max=1000 inactive=60s;
open_file_cache_valid 30s;
open_file_cache_min_uses 2;
open_file_cache_errors on;
```

**Wichtig:** `/sw.js` nicht unter die allgemeine Static-/immutable-Regel legen. Die App setzt zusätzlich `Cache-Control: no-cache` beim Ausliefern von `/sw.js`.

### Document-Server Performance (falls installiert)

Euro-Office / Document Server kann viel Speicherplatz und RAM benötigen. Überwachen Sie regelmäßig:

```bash
# Speicherplatz prüfen
df -h
du -sh /var/lib/eurooffice/DocumentServer/data
# Legacy: du -sh /var/lib/onlyoffice/DocumentServer/data

# RAM-Verbrauch prüfen
sudo docker stats eurooffice-documentserver
```

**Empfohlene Systemanforderungen für den Document Server:**
- Mindestens 4 GB RAM (8 GB empfohlen)
- Mindestens 20 GB freier Speicherplatz
- Mehrere CPU-Kerne für bessere Performance

### Excalidraw Performance (falls installiert)

Excalidraw ist relativ leichtgewichtig, benötigt aber WebSocket-Support für Echtzeit-Kollaboration:

```bash
# Container-Status prüfen
sudo docker stats excalidraw-room
```

**Empfohlene Systemanforderungen für Excalidraw:**
- Mindestens 2 GB RAM
- WebSocket-Support in Nginx (siehe [INSTALLATION.md – Schritt 11](../Installation/INSTALLATION.md#schritt-11-nginx-konfigurieren))

## Session-Cookies (HTTP vs HTTPS)

In Production steuert `SESSION_COOKIE_SECURE` in `.env`, ob der Browser Session-Cookies nur über HTTPS annimmt.

| Zugriff | Empfohlener Wert |
|---------|------------------|
| `https://…` (Let's Encrypt / SSL) | `SESSION_COOKIE_SECURE=True` |
| `http://…` (IP, Domain ohne SSL) | `SESSION_COOKIE_SECURE=False` |

```bash
# Wert prüfen / setzen
grep SESSION_COOKIE_SECURE /var/www/teamportal/.env
sudo nano /var/www/teamportal/.env
sudo systemctl restart teamportal
```

Nach nachträglichem SSL (Certbot): Flag auf `True` setzen und Service neu starten. Sonst bleiben Cookies unsicher über HTTP nutzbar.

**Produkt-Checks:** In `production`/`staging` schreibt die App eine Startup-Warnung, wenn `SESSION_COOKIE_SECURE` oder `REMEMBER_COOKIE_SECURE` False ist bzw. `PUBLIC_BASE_URL` mit `https://` beginnt, das Secure-Flag aber aus ist. Admins sehen den Ist-Zustand unter Einstellungen → System → Session-Cookies.

**Stuck-Setup:** Wenn nach Admin-Anlage nur noch der Login erscheint — siehe [ERROR_HANDLING.md – Setup hängt](ERROR_HANDLING.md#setup-hängt-nach-account-erstellung-login-schleife).

## Bei Problemen

1. Logs prüfen (siehe oben)
2. [ERROR_HANDLING.md](ERROR_HANDLING.md) durchgehen
3. GitHub Issues durchsuchen oder neues Issue erstellen

---

<p align="center">
  <img src="../../app/static/img/logo.png" alt="" width="40"><br>
  <sub>Prismateams 3.5.4</sub>
</p>
