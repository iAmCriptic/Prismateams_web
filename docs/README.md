<p align="center">
  <img src="../app/static/img/logo.png" alt="Prismateams Logo" width="120">
</p>

<h1 align="center">Prismateams</h1>

<p align="center">
  <strong>Team-Portal · Version 3.5.4</strong><br>
  Webbasiertes Portal für interne Kommunikation, Dateien, Termine, Inventar und Team-Abläufe.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Version-3.5.4-2563eb?style=flat-square" alt="Version 3.5.4">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Flask-3.x-111827?style=flat-square&logo=flask&logoColor=white" alt="Flask 3">
  <img src="https://img.shields.io/badge/Bootstrap-5-7952B3?style=flat-square&logo=bootstrap&logoColor=white" alt="Bootstrap 5">
  <img src="https://img.shields.io/badge/Lizenz-Non--Commercial%20Share--Alike-4b5563?style=flat-square" alt="Lizenz">
</p>

<p align="center">
  <a href="#überblick">Überblick</a> ·
  <a href="#ansichten">Ansichten</a> ·
  <a href="#module">Module</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#dokumentation">Dokumentation</a>
</p>

---

## Überblick

Prismateams bündelt zentrale Werkzeuge für Teams, Vereine und Organisationen in einer einheitlichen Weboberfläche auf Basis von Flask und Bootstrap 5. Administratoren aktivieren nur die Module, die im Alltag benötigt werden, und steuern Zugriffsrechte rollenbasiert.

> **Hinweis zum Projekt**  
> Prismateams ist als Schul- und Praxisprojekt entstanden. Teile des Codes und der Dokumentation wurden mithilfe von KI-Werkzeugen erstellt. Nutzung, Betrieb und Absicherung erfolgen auf eigene Verantwortung.

---

## Ansichten

Das Portal unterstützt einen umschaltbaren **Light-**, **Dark-** und **OLED-Modus** sowie angepasste Layouts für Desktop und Mobilgeräte.

<p align="center">
  <img src="Pictures/Dashboard_Light.png" alt="Dashboard im Light-Modus" width="90%"><br>
  <em>Dashboard – Light-Modus</em>
</p>

<table>
  <tr>
    <td width="50%" align="center">
      <img src="Pictures/Dashboard_Dark.png" alt="Dashboard im Dark-Modus"><br>
      <em>Dashboard – Dark-Modus</em>
    </td>
    <td width="50%" align="center">
      <img src="Pictures/Dashboard_OLED.png" alt="Dashboard im OLED-Modus"><br>
      <em>Dashboard – OLED-Modus</em>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="Pictures/Kalender.png" alt="Kalender"><br>
      <em>Kalender</em>
    </td>
    <td width="50%" align="center">
      <img src="Pictures/Dateien.png" alt="Dateien"><br>
      <em>Dateien & Freigaben</em>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="Pictures/Inventar.png" alt="Inventar"><br>
      <em>Inventar & Ausleihe</em>
    </td>
    <td width="50%" align="center">
      <img src="Pictures/Kanban_Board_Ansicht.png" alt="Kanban-Board"><br>
      <em>Kanban-Boards</em>
    </td>
  </tr>
</table>

<details>
  <summary>Weitere Ansichten anzeigen (Board-Übersicht, Einstellungen, App-Launcher, Benachrichtigungen)</summary>
  <br>
  <table>
    <tr>
      <td width="50%" align="center">
        <img src="Pictures/Kanban_Boards.png" alt="Kanban-Boards Übersicht"><br>
        <em>Kanban-Boards – Übersicht</em>
      </td>
      <td width="50%" align="center">
        <img src="Pictures/Einstellungen.png" alt="Einstellungen"><br>
        <em>Einstellungen</em>
      </td>
    </tr>
    <tr>
      <td width="50%" align="center">
        <img src="Pictures/App_Launcher.png" alt="App-Launcher"><br>
        <em>Modul-Launcher</em>
      </td>
      <td width="50%" align="center">
        <img src="Pictures/Benachrichtigungen.png" alt="Benachrichtigungen"><br>
        <em>Benachrichtigungen</em>
      </td>
    </tr>
  </table>
</details>

---

## Module

| Bereich | Module |
|---------|--------|
| **Kommunikation & Planung** | Dashboard, Chats (Echtzeit & Gruppen), E-Mail (IMAP/SMTP), Kalender (iCal & Sync), Veranstaltungen, Dienstplan, Helferverwaltung |
| **Aufgaben & Wissen** | Kanban-Boards, ToDos, Wiki (Markdown), Handbücher (PDF), Protokolle, Umfragen, Bewertung |
| **Dateien & Werkzeuge** | Dateien (Ordner, Versionen, Freigaben, WebDAV), Dateikonverter, Excalidraw (Whiteboard), Kurzlinks, Musik, Media Downloader |
| **Ressourcen & Sicherheit** | Inventar (QR-Scan, Ausleihe, DGUV, Sets), Zugangsdaten (Fernet-verschlüsselt), Kontakte, Buchungen & Raumbuchung, Einstellungen |

---

## Tech Stack

| Schicht | Technologie |
|---------|-------------|
| Backend | Python 3.12+, Flask 3, SQLAlchemy |
| Frontend | Bootstrap 5, Vanilla JS, CSS-Design-Tokens |
| Datenbank | MariaDB / MySQL (Produktion) oder SQLite (Entwicklung) |
| Echtzeit & Push | Flask-SocketIO, optional Redis, Web Push (VAPID) |
| Sicherheit | Argon2, Fernet-Verschlüsselung, 2FA / Passkeys, Rate-Limiting |
| Betrieb | Gunicorn, Nginx/Apache, Ubuntu-Installer oder Docker Compose |

---

## Installation

### 1. Ubuntu-Server (empfohlen)

Der modulare Installer richtet Python-Umgebung, Datenbank, Gunicorn-Service und Webserver für den Produktivbetrieb ein:

```bash
sudo bash scripts/install_ubuntu.sh
```

Anleitung und Parameter: [Installation/INSTALLATION_SCRIPT.md](Installation/INSTALLATION_SCRIPT.md)

### 2. Docker Compose

Für den Container-Betrieb mit App, MariaDB, Redis und optionalen Diensten:

```bash
cp docs/Installation/env.docker.example .env
docker compose up -d --build
```

Anleitung: [Installation/INSTALLATION_DOCKER.md](Installation/INSTALLATION_DOCKER.md) · Ubuntu-Docker-Skript: `sudo bash scripts/install_ubuntu_docker.sh`

### 3. Lokale Entwicklung

```bash
python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp docs/Installation/env.example .env
python app.py
```

Alle Details zur manuellen Einrichtung: [Installation/INSTALLATION.md](Installation/INSTALLATION.md)

---

## Dokumentation

Die Dokumentation ist in vier Bereiche unterteilt:

| Bereich | Dokumente |
|---------|-----------|
| **Allgemein** | [DSGVO.md](Allgemein/DSGVO.md) (Datenschutz & Fristen) · [SECURITY.md](Allgemein/SECURITY.md) (Sicherheitsarchitektur) · [STYLEGUIDE.md](Allgemein/STYLEGUIDE.md) (UI-Vorgaben) · [LICENSE.md](Allgemein/LICENSE.md) |
| **Installation** | [INSTALLATION_SCRIPT.md](Installation/INSTALLATION_SCRIPT.md) · [INSTALLATION_DOCKER.md](Installation/INSTALLATION_DOCKER.md) · [INSTALLATION.md](Installation/INSTALLATION.md) · [env.example](Installation/env.example) · [env.docker.example](Installation/env.docker.example) |
| **Wartung** | [WARTUNG.md](Wartung/WARTUNG.md) (Updates, Migrationen, Backups) · [ERROR_HANDLING.md](Wartung/ERROR_HANDLING.md) (Fehlerbehebung) · [QA_MODULE_AUDIT.md](Wartung/QA_MODULE_AUDIT.md) |
| **Sonstiges** | [API_Übersicht.md](Sonstiges/API_%C3%9Cbersicht.md) · [API_AUTH.md](Sonstiges/API_AUTH.md) · [WEBDAV.md](Sonstiges/WEBDAV.md) |

Weitere Hinweise: [AGENTS.md](../AGENTS.md) (Entwicklungsrichtlinien) · [windows/README.md](../windows/README.md) (Windows-Client) · [GitHub Wiki](https://github.com/iAmCriptic/Prismateams_web/wiki)

---

## Projektstruktur

```text
Prismateams_web/
├── app/                 # Blueprints, Models, Services, Templates, Static Assets
├── docker/              # Container-Entrypoint und Nginx-Konfiguration
├── docs/                # Dokumentation & Screenshots
│   ├── Allgemein/       # DSGVO, Sicherheit, Styleguide, Lizenz
│   ├── Installation/    # Setup-Anleitungen und .env-Vorlagen
│   ├── Pictures/        # Screenshots für die Dokumentation
│   ├── Sonstiges/       # API-Dokumentation und WebDAV
│   └── Wartung/         # Wartung, Fehlerbehebung, QA-Audit
├── migrations/          # Datenbank-Migrationsskripte
├── scripts/             # Installer, Secret-Generatoren und QA-Skripte
├── tests/               # Pytest-Testsuite
├── windows/             # Optionaler Windows-Desktop-Client
├── app.py               # Einstiegspunkt (Entwicklung)
├── wsgi.py              # Einstiegspunkt (Produktion)
└── config.py            # Zentrale Konfiguration
```

---

## Lizenz & Beiträge

Veröffentlicht unter der **Non-Commercial Share-Alike License** ([LICENSE](../LICENSE)).  
Die interne Nutzung im eigenen Betrieb oder Verein ist erlaubt; ein kommerzieller Weiterverkauf als Produkt oder gehosteter Dienst ist ausgeschlossen. Anpassungen müssen unter derselben Lizenz veröffentlicht werden.

Beiträge sind über Pull Requests und Issues willkommen.
