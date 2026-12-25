
## Pytest & GitHub Actions CI Directive

In der GitHub Actions CI (`.github/workflows/tests.yml`) läuft `python -m pytest -q` (`ubuntu-latest`, Python 3.12, `requirements-dev.txt`). Lokal führen AI-Agenten beim Entwickeln **nur die relevanten Tests für das jeweilige Modul** aus, damit Änderungen schnell verifiziert werden können.

### Verbindliche Regeln für Tests & Backend/Template-Änderungen:
1. **Nur relevante Modul-Tests lokal ausführen:** Vor Abschluss einer Änderung gezielt nur die zum geänderten Modul bzw. Bereich passenden Testdateien ausführen (z. B. `python -m pytest -q tests/test_<modul>*.py`). **Nicht** standardmäßig die gesamte Suite (`python -m pytest -q`) starten, außer der Nutzer fordert es ausdrücklich an.
2. **Keine Test-State-Leaks:** Tests müssen in beliebiger Reihenfolge isoliert funktionieren. In-Memory-Caches (z. B. `system_settings_cache`), globale Variablen, Environment-Variablen oder temporäre Dateien dürfen niemals in nachfolgende Tests leaken (`tests/conftest.py` invalidiert den Settings-Cache vor/nach jedem Test).
3. **Keine lokalen Abhängigkeiten:** Tests dürfen nicht von lokalen `.env`-Werten, lokalen Datenbanken, laufenden Redis/Docker-Diensten, Windows-spezifischen Pfaden oder nicht in `requirements-dev.txt` enthaltenen Paketen abhängen.
4. **Template-/Route-Änderungen mit Tests abgleichen:** Wenn UI-Texte, Statuscodes oder Weiterleitungen in Templates/Blueprints geändert werden, müssen betroffene Assertions in `tests/` sofort mitgeprüft und angepasst werden.
5. **Ausnahme für Kern-/Global-State:** Nur bei Änderungen an globalen Caches, App-Hooks (`app/factory/hooks.py`) oder `tests/conftest.py` zusätzlich relevante Querschnittstests (bzw. auf Wunsch die gesamte Suite) prüfen.
