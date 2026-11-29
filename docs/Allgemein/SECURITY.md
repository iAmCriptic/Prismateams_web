<p align="center">
  <img src="../../app/static/img/logo.png" alt="Prismateams Logo" width="96">
</p>

<h1 align="center">Prismateams – Sicherheitsrichtlinie</h1>

<p align="center">
  <strong>Dokumentation · Version 3.5.4</strong><br>
  Sicherheitsmaßnahmen, unterstützte Stände und verantwortungsvolle Meldung von Schwachstellen
</p>

<p align="center">
  <a href="../README.md">Übersicht</a> ·
  <a href="DSGVO.md">DSGVO</a> ·
  <a href="../Installation/INSTALLATION.md">Installation</a> ·
  <a href="../Wartung/WARTUNG.md">Wartung</a>
</p>

---

## Unterstützte Versionen

Sicherheitsupdates und Fehlerbehebungen werden ausschließlich für den aktuellen Stand des `main`-Branches bereitgestellt.

> **Hinweis**  
> Ältere Commits, abgezweigte Branches oder frühere Stände erhalten keine rückportierten Sicherheitspatches. Produktive Instanzen sollten regelmäßig auf den aktuellen `main`-Stand aktualisiert werden.

| Stand | Unterstützt | Anmerkung |
|-------|-------------|-----------|
| `main` (aktueller Stand) | Ja | Aktiv gepflegt, erhält Sicherheitsupdates und Fixes |
| Ältere Commits / Branches | Nein | Aktualisierung auf `main` erforderlich |

---

## Meldung von Sicherheitslücken

Wenn Sie eine Sicherheitslücke in Prismateams entdecken, melden Sie diese bitte über die offiziellen Projektkanäle:

1. **GitHub Issues:** Neues Issue erstellen und mit dem Label `security` oder `vulnerability` versehen.
2. **GitHub Discussions:** Hinweise oder Bedenken in den Repository-Diskussionen teilen.

Bitte geben Sie bei einer Meldung nach Möglichkeit folgende Informationen an:

- **Beschreibung:** Klare Erläuterung der Schwachstelle
- **Schweregrad:** Eigene Einschätzung (`Niedrig`, `Mittel`, `Hoch`, `Kritisch`)
- **Reproduktion:** Schritte oder PoC zur Nachstellung
- **Betroffener Stand:** Commit-Hash oder betroffenes Skript bzw. Modul
- **Auswirkungen:** Mögliche Folgen (z. B. unbefugter Zugriff, Datenverlust)

---

## Implementierte Sicherheitsmaßnahmen

### Authentifizierung und Autorisierung
- **Passwort-Hashing:** Verwendung von **Argon2** für die Speicherung von Passwörtern
- **Rollenbasierte Zugriffskontrolle (RBAC):** Trennung zwischen Benutzer- und Admin-Rollen mit granularen Modulrechten
- **Session-Sicherheit:** Konfigurierbare sichere Cookie-Flags (`HttpOnly`, `SameSite`, `Secure` bei HTTPS)
- **Zwei-Faktor-Authentifizierung:** Optionale Absicherung per TOTP und Passkeys

### Datenverschlüsselung
- **Symmetrische Verschlüsselung:** Einsatz von **Fernet** zur Speicherung sensibler Zugangsdaten und Secrets
- **Transportverschlüsselung:** Betrieb über HTTPS/TLS wird für jede produktive Instanz vorausgesetzt

### Schutz vor Web-Angriffen
- **CSRF-Schutz:** Absicherung von Formularen und Aktionen über **Flask-WTF**
- **XSS-Schutz:** Kontextabhängiges Auto-Escaping über **Jinja2**
- **SQL-Injection-Schutz:** Parametrisierte Datenbankabfragen über **SQLAlchemy ORM**
- **Rate Limiting:** Begrenzung kritischer Endpunkte über **Flask-Limiter**

---

## Checkliste für den Produktivbetrieb

- [ ] Instanz regelmäßig mit dem `main`-Branch aktuell halten
- [ ] Starken `SECRET_KEY` setzen (z. B. über `openssl rand -hex 32`)
- [ ] HTTPS/TLS aktivieren (z. B. über Let's Encrypt) und `SESSION_COOKIE_SECURE=True` prüfen
- [ ] Eindeutige, starke Passwörter für Datenbank- und Mail-Zugänge verwenden
- [ ] Firewall auf notwendige Ports (z. B. `80`, `443`) beschränken
- [ ] Regelmäßige Backups von Datenbank und Upload-Verzeichnissen einrichten ([WARTUNG.md](../Wartung/WARTUNG.md))
- [ ] Betriebssystem und Python-Abhängigkeiten aktuell halten
- [ ] JWT-Authentifizierung für Euro-Office / Document Server aktivieren
- [ ] Dateiberechtigungen der Upload-Verzeichnisse und `.env` restriktiv setzen

---

## Weitere Dokumentation

- [README.md](../README.md) – Projektübersicht und Modulstruktur
- [INSTALLATION.md](../Installation/INSTALLATION.md) – Manuelle Installation und Sicherheits-Checkliste
- [DSGVO.md](DSGVO.md) – Datenschutz, Aufbewahrungsfristen und Betroffenenrechte

---

<p align="center">
  <img src="../../app/static/img/logo.png" alt="" width="40"><br>
  <sub>Prismateams 3.5.4</sub>
</p>
