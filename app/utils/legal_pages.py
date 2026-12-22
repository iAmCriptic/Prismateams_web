"""Rechtliche Texte (Datenschutz & Impressum) aus SystemSettings."""

from app import db
from app.models.settings import SystemSettings

SETTING_PRIVACY = 'legal_privacy'
SETTING_IMPRINT = 'legal_imprint'
SETTING_TERMS = 'legal_terms'

PAGE_KEYS = {
    'privacy': SETTING_PRIVACY,
    'imprint': SETTING_IMPRINT,
    'terms': SETTING_TERMS,
    'nutzungsbedingungen': SETTING_TERMS,
}

DEFAULT_PRIVACY = """Stand: [Datum einfügen]

## 1. Verantwortlicher und Datenschutzbeauftragter
Verantwortlich für die Datenverarbeitung auf diesem Portal im Sinne der DSGVO ist:

[Name der Organisation / Betreiber]
[Straße und Hausnummer]
[PLZ Ort]
[Land]
E-Mail: [E-Mail-Adresse]
Telefon: [Telefonnummer]

**Datenschutzbeauftragter (falls benannt – sonst diesen Absatz entfernen):**
[Name / Stelle des Datenschutzbeauftragten]
E-Mail: [E-Mail-Adresse des Datenschutzbeauftragten]
Anschrift: [falls abweichend]

## 2. Zweck der Verarbeitung und Pflicht zur Bereitstellung
Dieses Portal dient der internen Zusammenarbeit, Kommunikation und Organisation. Personenbezogene Daten werden verarbeitet, soweit dies für die Bereitstellung des Portals, die Nutzerverwaltung, die Authentifizierung sowie die von Ihnen genutzten Module erforderlich ist.

Die Bereitstellung Ihrer Registrierungs- und Zugangsdaten (insbesondere Name, E-Mail-Adresse, Passwort) ist für die Einrichtung und Nutzung des Benutzerkontos erforderlich. Ohne diese Angaben ist eine Registrierung und Nutzung des Portals nicht möglich.

## 3. Verarbeitete Daten
Je nach Nutzung können insbesondere folgende Daten verarbeitet werden:
- Stammdaten (z. B. Name, E-Mail-Adresse, Profilbild)
- Zugangs- und Authentifizierungsdaten (z. B. Passwort-Hash, 2FA-/Passkey-Daten, ggf. OAuth-Kennung)
- Nutzungs-, Sitzungs- und Zugriffsprotokolle (z. B. Login-Zeitpunkte, IP-Adresse, User-Agent)
- Zugriffsprotokolle bei öffentlichen Freigaben (IP-Adresse, User-Agent, ggf. Gastname)
- Inhalte, die Sie im Portal erstellen, speichern oder versenden (z. B. Dateien, Nachrichten, Termine, Aufgaben)

## 4. Rechtsgrundlagen der Verarbeitung
Die Verarbeitung erfolgt je nach Kontext auf Grundlage von:
- **Art. 6 Abs. 1 lit. b DSGVO** (Vertragserfüllung bzw. Durchführung vorvertraglicher Maßnahmen bei Registrierung und Portalnutzung)
- **Art. 6 Abs. 1 lit. f DSGVO** (berechtigtes Interesse an einem sicheren, stabilen Betrieb, Fehleranalyse, Missbrauchs- und Angriffserkennung sowie Durchsetzung von Rechtsansprüchen)
- **Art. 6 Abs. 1 lit. a DSGVO** (Einwilligung, sofern Sie diese ausdrücklich erteilt haben, z. B. bei optionalen Cookies oder bestimmten Integrationen)
- **Art. 6 Abs. 1 lit. c DSGVO** (Erfüllung rechtlicher Verpflichtungen, z. B. gesetzliche Aufbewahrungs- oder Auskunftspflichten)

## 5. Speicherdauer
Personenbezogene Daten werden nur so lange gespeichert, wie es für die genannten Zwecke erforderlich ist oder gesetzliche Aufbewahrungspflichten bestehen.

Soweit nicht abweichend konfiguriert bzw. in dieser Erklärung konkretisiert, gelten folgende produktseitige Standardfristen (vom Administrator anpassbar; 0 = keine automatische Löschung):
- **Sitzungsprotokolle (IP-Adresse, User-Agent):** [SESSION_RECORD_RETENTION_DAYS, Standard: 30 Tage] nach letzter Aktivität
- **Zugriffsprotokolle öffentlicher Freigaben (IP-Adresse, User-Agent, ggf. Gastname):** [SHARE_ACCESS_LOG_RETENTION_DAYS, Standard: 90 Tage]
- **Datei-Papierkorb:** Soft-gelöschte Dateien und Ordner werden nach [FILES_TRASH_DAYS, Standard: 30 Tage] endgültig gelöscht
- **Gastkonten:** nach Ablauf deaktiviert und nach weiteren 7 Tagen endgültig gelöscht
- **Media-Downloader / Dateikonverter:** kurzfristige Zwischenspeicher gemäß Systemkonfiguration

Kontobezogene Daten werden bei Kontolöschung entfernt bzw. anonymisiert, soweit keine gesetzlichen Aufbewahrungspflichten (z. B. steuer- oder handelsrechtliche Fristen) entgegenstehen. Bitte ersetzen Sie die Platzhalter in eckigen Klammern durch die bei Ihnen tatsächlich konfigurierten Fristen.

## 6. Empfänger, Auftragsverarbeitung und Drittlandtransfers
Eine Weitergabe personenbezogener Daten an Dritte erfolgt nur, soweit dies für den Betrieb technisch notwendig ist, eine gesetzliche Pflicht besteht oder Sie eingewilligt haben. Soweit externe Dienstleister weisungsgebunden tätig werden, erfolgt dies auf Grundlage eines Auftragsverarbeitungsvertrags (Art. 28 DSGVO).

Bitte streichen Sie nicht genutzte Dienste und ersetzen Sie die Platzhalter durch Ihre tatsächlichen Anbieter:
- **Hosting / Serverbetrieb:** [Name Hosting-Anbieter], [Land/Region]; Zweck: Betrieb und Speicherung des Portals; AVV: [ja/nein, Datum]
- **E-Mail-Versand / Postfach (SMTP/IMAP):** [Anbieter], [Land/Region]; Zweck: Transaktions- und Kommunikations-E-Mails; AVV: [ja/nein]
- **Google-Anmeldung / -Import (optional):** Google Ireland Ltd. / Google LLC; Zweck: Login/Registrierung bzw. Dateiimport; Daten: Name, E-Mail, Google-ID
- **Cloud-Import Nextcloud (optional):** [Anbieter / Server]; Zweck: einmaliger Dateiimport in das Dateimodul
- **Spotify (Musikmodul, optional):** Spotify AB; Zweck: Wiedergabe/Playlists laut Nutzereinstellung (eigene Spotify-Bedingungen)
- **Euro-Office Document Server (optional):** [Self-Host / Anbieter]; Zweck: Bearbeitung von Office-Dokumenten im Browser
- **MiroTalk / Meetings (optional):** [Self-Host / Anbieter]; Zweck: Audio-/Video-Meetings
- **Excalidraw (optional):** [Self-Host / Anbieter]; Zweck: gemeinsame Zeichnungen / Whiteboards
- **Spamschutz / Captcha (optional, falls aktiviert):** [z. B. Google reCAPTCHA / Cloudflare Turnstile – sonst streichen]

**Übermittlung in Drittländer:** Sofern bei optionalen Diensten (z. B. US-Anbietern) personenbezogene Daten in Staaten außerhalb des Europäischen Wirtschaftsraums (EWR) übermittelt werden, erfolgt dies nur bei Vorliegen eines Angemessenheitsbeschlusses der EU-Kommission (z. B. EU-US Data Privacy Framework) oder auf Grundlage geeigneter Garantien wie EU-Standardvertragsklauseln (Art. 46 Abs. 2 lit. c DSGVO).

## 7. Cookies und lokale Speicherung (§ 25 TDDDG)
Für Anmeldung, Sicherheit (z. B. Session, CSRF-Schutz) und den Nachweis Ihrer Cookie-Auswahl werden technisch notwendige Cookies bzw. vergleichbare lokale Speichermechanismen eingesetzt. Rechtsgrundlage ist **§ 25 Abs. 2 Nr. 2 TDDDG** in Verbindung mit **Art. 6 Abs. 1 lit. b bzw. lit. f DSGVO**.

Über das Cookie-Banner können optional die Kategorien „Funktional“ und „Analyse“ gewählt werden. Der Einsatz nicht technisch notwendiger Speichermechanismen erfolgt ausschließlich auf Grundlage Ihrer vorherigen Einwilligung (**§ 25 Abs. 1 TDDDG** i. V. m. **Art. 6 Abs. 1 lit. a DSGVO**). Derzeit lädt das Portal standardmäßig keine optionalen Drittanbieter-Tracking- oder Marketing-Skripte.

Ihre Auswahl wird lokal im Browser gespeichert und zusätzlich serverseitig als Einwilligungsnachweis (Zeitpunkt, gewählte Kategorien, Version, ggf. Benutzerkonto bzw. anonyme Consent-ID) protokolliert. Sie können Ihre Einwilligung jederzeit mit Wirkung für die Zukunft über die Cookie-Einstellungen widerrufen oder anpassen.

## 8. Besondere Kategorien personenbezogener Daten (Art. 9 DSGVO)
Das Portal ist nicht darauf ausgelegt, besondere Kategorien personenbezogener Daten (z. B. Gesundheitsdaten, religiöse oder weltanschauliche Überzeugungen, biometrische Daten) zu erheben. Freitextfelder in Modulen wie Umfragen, Buchungen, Kontakte, Assessment oder Chat können solche Angaben jedoch technisch speichern.

Bitte tragen Sie dort keine besonderen Kategorien ein, es sei denn, der Betreiber hat dies ausdrücklich freigegeben und eine geeignete Rechtsgrundlage sowie Schutzmaßnahmen eingerichtet. Das Portal prüft Freitextinhalte nicht automatisch und führt keine Altersverifikation durch.

## 9. Datensicherheit und automatisierte Entscheidungsfindung
Das Portal nutzt zur Absicherung der Datenübertragung eine Transportverschlüsselung (HTTPS/TLS) sowie geeignete technische und organisatorische Maßnahmen nach Art. 32 DSGVO. Eine automatisierte Entscheidungsfindung einschließlich Profiling gemäß Art. 22 DSGVO findet nicht statt.

## 10. Ihre Rechte als betroffene Person
Sie haben nach der DSGVO insbesondere folgende Rechte gegenüber dem Verantwortlichen:
- **Auskunft** über Ihre verarbeiteten personenbezogenen Daten (Art. 15 DSGVO)
- **Berichtigung** unrichtiger oder Vervollständigung unvollständiger Daten (Art. 16 DSGVO)
- **Löschung** Ihrer Daten (Art. 17 DSGVO), soweit keine gesetzlichen Aufbewahrungspflichten entgegenstehen
- **Einschränkung der Verarbeitung** (Art. 18 DSGVO)
- **Datenübertragbarkeit** in einem strukturierten, gängigen und maschinenlesbaren Format (Art. 20 DSGVO)
- **Widerruf erteilter Einwilligungen** jederzeit mit Wirkung für die Zukunft (Art. 7 Abs. 3 DSGVO)

Im Portal stehen Ihnen dafür insbesondere der Datenexport unter **Einstellungen → Datenschutz** sowie die Kontolöschung unter **Einstellungen → Profil** zur Verfügung.

**Gesonderter Hinweis zum Widerspruchsrecht (Art. 21 DSGVO):**
Soweit wir personenbezogene Daten auf Grundlage berechtigter Interessen (Art. 6 Abs. 1 lit. f DSGVO) verarbeiten, haben Sie das Recht, aus Gründen, die sich aus Ihrer besonderen Situation ergeben, jederzeit **Widerspruch** gegen diese Verarbeitung einzulegen. Wir verarbeiten die Daten dann nicht mehr, es sei denn, wir können zwingende schutzwürdige Gründe nachweisen, die Ihre Interessen überwiegen, oder die Verarbeitung dient der Geltendmachung, Ausübung oder Verteidigung von Rechtsansprüchen.

## 11. Beschwerderecht bei einer Aufsichtsbehörde
Sie haben gemäß Art. 77 DSGVO das Recht, sich bei einer Datenschutzaufsichtsbehörde zu beschweren – insbesondere in dem Mitgliedstaat Ihres gewöhnlichen Aufenthaltsorts, Ihres Arbeitsplatzes oder des Orts des mutmaßlichen Verstoßes.
Zuständige Aufsichtsbehörde für den Betreiber: [Name und Kontaktdaten der zuständigen Datenschutzaufsichtsbehörde]

## 12. Hinweis
Dieser Text ist eine generische Vorlage und ersetzt keine individuelle Rechtsberatung. Bitte passen Sie alle Platzhalter an Ihre Organisation und Ihren tatsächlichen Betrieb an."""

DEFAULT_IMPRINT = """## Angaben gemäß § 5 DDG

[Name der Organisation / des Unternehmens / Vor- und Nachname]
[Rechtsform, falls zutreffend, z. B. GmbH, UG (haftungsbeschränkt), e. V.]
[Straße und Hausnummer]
[PLZ Ort]
[Land]

**Vertreten durch (falls juristische Person / Verein):**
[Name(n) der vertretungsberechtigten Person(en), z. B. Geschäftsführung / Vorstand]

## Kontakt

Telefon: [Telefonnummer]
E-Mail: [E-Mail-Adresse]
Website: [Website, falls vorhanden]

## Registereintrag (falls zutreffend)

Registergericht: [Registergericht]
Registernummer: [Registernummer, z. B. HRB 12345 / VR 1234]

## Umsatzsteuer-ID & Wirtschafts-ID (falls vorhanden)

Umsatzsteuer-Identifikationsnummer gemäß § 27a UStG: [USt-IdNr.]
Wirtschafts-Identifikationsnummer gemäß § 139c AO: [W-IdNr., falls vergeben]

## Aufsichtsbehörde / Berufsrechtliche Angaben (falls zutreffend)

[Zuständige Aufsichtsbehörde bzw. Kammer, gesetzliche Berufsbezeichnung und berufsrechtliche Regelungen – Abschnitt entfernen, falls nicht zutreffend]

## Verantwortlich für den Inhalt nach § 18 Abs. 2 MStV

[Vor- und Nachname]
[Straße und Hausnummer, PLZ Ort]

## Verbraucherstreitbeilegung (§ 36 VSBG)

Wir sind weder bereit noch verpflichtet, an Streitbeilegungsverfahren vor einer Verbraucherschlichtungsstelle teilzunehmen.
[Falls Sie gesetzlich zur Teilnahme verpflichtet sind oder freiwillig teilnehmen, ersetzen Sie diesen Satz durch Name, Anschrift und Website der zuständigen Verbraucherschlichtungsstelle.]

## Urheberrecht

Die durch den Betreiber erstellten Inhalte und Werke auf diesem Portal unterliegen dem deutschen Urheberrecht. Vervielfältigung, Bearbeitung und Verbreitung außerhalb der gesetzlichen Schranken bedürfen der vorherigen Zustimmung des jeweiligen Rechteinhabers.

## Hinweis

Dieser Text ist eine generische Vorlage und ersetzt keine individuelle Rechtsberatung. Bitte ersetzen Sie alle Platzhalter in eckigen Klammern durch Ihre korrekten Angaben und entfernen Sie nicht zutreffende Abschnitte."""

DEFAULT_TERMS = """Stand: [Datum einfügen]

## 1. Geltungsbereich und Vertragsschluss

1.1 Diese Nutzungsbedingungen gelten für die Nutzung des Portals **[Name der Organisation / Betreiber]** (nachfolgend „Portal“) zwischen dem Betreiber (siehe Impressum) und den registrierten Nutzern.
1.2 Das Portal stellt Funktionen für Organisation, Kommunikation, Datenverwaltung und Zusammenarbeit zur Verfügung.
1.3 Die Geltung dieser Nutzungsbedingungen wird durch ausdrückliche Zustimmung im Rahmen der Registrierung vereinbart.
1.4 Sofern über das Portal kostenpflichtige Leistungen oder gesonderte Verträge abgeschlossen werden, gelten ergänzend die jeweiligen vertraglichen Bedingungen, Preisangaben und ggf. gesetzlichen Widerrufsbelehrungen.

## 2. Registrierung und Benutzerkonto

2.1 Für die Nutzung des Portals ist ein Benutzerkonto erforderlich.
2.2 Der Nutzer ist verpflichtet, bei der Registrierung wahrheitsgemäße und vollständige Angaben zu machen und diese aktuell zu halten.
2.3 Die Zugangsdaten (insbesondere das Passwort sowie 2FA-Codes) sind vertraulich zu behandeln und vor dem Zugriff Dritter zu schützen. Bei Verdacht auf Missbrauch oder unbefugten Zugriff ist der Betreiber unverzüglich zu informieren.
2.4 Ein Anspruch auf Registrierung oder Nutzung des Portals besteht nicht.

## 3. Nutzungsrechte und Pflichten der Nutzer

3.1 Dem Nutzer wird für die Dauer der Nutzungsberechtigung das einfache, nicht übertragbare und nicht unterlizenzierbare Recht eingeräumt, das Portal im Rahmen der vorgesehenen Zwecke zu nutzen.
3.2 Der Nutzer verpflichtet sich, keine Inhalte zu übermitteln, zu speichern oder zu teilen, die gegen geltendes Recht, behördliche Anordnungen oder Rechte Dritter (insbesondere Urheber-, Marken- oder Persönlichkeitsrechte) verstoßen.
3.3 Untersagt sind insbesondere:
- Die Verbreitung rechtswidriger, beleidigender, diskriminierender oder schädlicher Inhalte.
- Die Eingabe besonderer Kategorien personenbezogener Daten (Art. 9 DSGVO, z. B. Gesundheitsdaten) in Freitextfelder, sofern der Betreiber dies nicht ausdrücklich freigegeben hat.
- Versuche, die Sicherheit, Integrität oder Verfügbarkeit des Portals zu beeinträchtigen (z. B. durch automatisierte Angriffe, Umgehung von Zugriffskontrollen oder Schadcode).
- Die unbefugte Weitergabe von Zugangsdaten an Dritte.

## 4. Verfügbarkeit, Weiterentwicklung und Änderungen

4.1 Der Betreiber bemüht sich um eine möglichst unterbrechungsfreie Bereitstellung des Portals, schuldet jedoch – soweit nicht ausdrücklich anders vereinbart – keine bestimmte Verfügbarkeit.
4.2 Wartungsarbeiten, Sicherheitsupdates oder technische Störungen können zu vorübergehenden Einschränkungen führen.
4.3 Der Betreiber ist berechtigt, Funktionen des Portals weiterzuentwickeln oder anzupassen, soweit dies aus technischen, sicherheitsrelevanten oder rechtlichen Gründen erforderlich ist und die berechtigten Interessen der Nutzer angemessen berücksichtigt werden (Zumutbarkeit).
4.4 Über wesentliche Änderungen dieser Nutzungsbedingungen informiert der Betreiber die Nutzer rechtzeitig vorab in Textform (z. B. per E-Mail oder Hinweis im Portal). Widerspricht der Nutzer den geänderten Bedingungen nicht innerhalb einer angemessenen Frist von mindestens [z. B. 4 Wochen] nach Zugang der Mitteilung – worauf der Betreiber in der Mitteilung gesondert hinweist – oder nutzt er das Portal nach Ablauf der Frist weiter, gelten die Änderungen als angenommen; alternativ steht dem Nutzer ein jederzeitiges Kündigungsrecht zu.

## 5. Haftung

5.1 Der Betreiber haftet unbeschränkt für Vorsatz und grobe Fahrlässigkeit, für Schäden aus der Verletzung des Lebens, des Körpers oder der Gesundheit, bei arglistigem Verschweigen eines Mangels, bei Übernahme einer ausdrücklichen Garantie sowie nach dem Produkthaftungsgesetz.
5.2 Bei leicht fahrlässiger Verletzung einer wesentlichen Vertragspflicht (Kardinalpflicht, deren Erfüllung die ordnungsgemäße Durchführung des Nutzungsverhältnisses überhaupt erst ermöglicht und auf deren Einhaltung der Nutzer regelmäßig vertrauen darf) ist die Haftung des Betreibers der Höhe nach auf den bei Vertragsschluss typischerweise vorhersehbaren Schaden begrenzt.
5.3 Im Übrigen ist eine Haftung des Betreibers für leichte Fahrlässigkeit ausgeschlossen.
5.4 Für Inhalte, die Nutzer selbst einstellen oder teilen, ist ausschließlich der jeweilige Nutzer verantwortlich. Gesetzliche Pflichten des Betreibers zur Entfernung rechtswidriger Inhalte nach Kenntniserlangung bleiben unberührt.

## 6. Laufzeit, Beendigung und Sperrung

6.1 Das Nutzungsverhältnis läuft auf unbestimmte Zeit, sofern nichts anderes vereinbart ist. Der Nutzer kann die Nutzung jederzeit beenden und sein Konto löschen (Einstellungen → Profil).
6.2 Der Betreiber kann das Benutzerkonto bei erheblichen oder wiederholten Verstößen gegen diese Nutzungsbedingungen – nach vorheriger Abmahnung, bei schwerwiegenden Verstößen oder Gefahr im Verzug auch ohne vorherige Ankündigung – vorübergehend sperren oder das Nutzungsverhältnis außerordentlich kündigen.
6.3 Nutzer sind selbst dafür verantwortlich, eigene im Portal gespeicherte Daten vor einer Kontolöschung zu sichern (z. B. über den Datenexport).

## 7. Schlussbestimmungen

7.1 Es gilt das Recht der Bundesrepublik Deutschland unter Ausschluss des UN-Kaufrechts. Sofern der Nutzer Verbraucher mit gewöhnlichem Aufenthalt in einem anderen Staat der Europäischen Union ist, bleiben zwingende Verbraucherschutzvorschriften dieses Staates unberührt.
7.2 Ist der Nutzer Kaufmann, eine juristische Person des öffentlichen Rechts oder ein öffentlich-rechtliches Sondervermögen, ist ausschließlicher Gerichtsstand für alle Streitigkeiten aus diesem Nutzungsverhältnis [Ort / Sitz des Betreibers]. Für Verbraucher gelten die gesetzlichen Gerichtsstände.

## Hinweis

Dieser Text ist eine generische Vorlage für ein Organisations- und Kollaborationsportal und ersetzt keine individuelle Rechtsberatung. Bitte passen Sie die Angaben in eckigen Klammern an Ihren Betrieb an. Sofern über das Portal kostenpflichtige Leistungen oder Verträge mit Verbrauchern abgeschlossen werden, müssen zusätzlich Regelungen zu Preisen, Zahlung, Laufzeit/Kündigung (§ 312k BGB) und Widerrufsrecht (§§ 312g, 355 BGB) ergänzt werden."""


def _default_for_key(setting_key: str) -> str:
    if setting_key == SETTING_PRIVACY:
        return DEFAULT_PRIVACY
    if setting_key == SETTING_IMPRINT:
        return DEFAULT_IMPRINT
    if setting_key == SETTING_TERMS:
        return DEFAULT_TERMS
    return ''


def get_default_legal_content(page: str) -> str:
    """Gibt die mitgelieferte Standard-Vorlage für privacy/imprint/terms zurück."""
    setting_key = PAGE_KEYS.get(page)
    if not setting_key:
        return ''
    return _default_for_key(setting_key)


def get_legal_content(page: str) -> str:
    """Lädt den Text für privacy/imprint/terms; Fallback auf generische Vorlage."""
    setting_key = PAGE_KEYS.get(page)
    if not setting_key:
        return ''
    row = SystemSettings.query.filter_by(key=setting_key).first()
    if row and row.value and row.value.strip():
        return row.value
    return _default_for_key(setting_key)


def set_legal_content(page: str, value: str) -> None:
    """Speichert den Text für privacy/imprint/terms in SystemSettings."""
    setting_key = PAGE_KEYS.get(page)
    if not setting_key:
        raise ValueError(f'Unknown legal page: {page}')

    text = (value or '').strip() or _default_for_key(setting_key)
    if setting_key == SETTING_PRIVACY:
        description = 'Datenschutzerklärung (öffentliche Seite)'
    elif setting_key == SETTING_IMPRINT:
        description = 'Impressum (öffentliche Seite)'
    else:
        description = 'Nutzungsbedingungen (öffentliche Seite)'

    row = SystemSettings.query.filter_by(key=setting_key).first()
    if row:
        row.value = text
        if not row.description:
            row.description = description
    else:
        db.session.add(SystemSettings(key=setting_key, value=text, description=description))
