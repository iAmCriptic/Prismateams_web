
## Pytest & GitHub Actions CI Directive

`python -m pytest -q` (wie in `.github/workflows/tests.yml` definiert) muss nach jeder Änderung sowohl lokal als auch auf GitHub Actions (`ubuntu-latest`, Python 3.12, frische Umgebung aus `requirements-dev.txt`) vollständig und ohne Fehler durchlaufen.

### Verbindliche Regeln für Tests & Backend/Template-Änderungen:
1. **Exakter CI-Befehl:** Vor Abschluss jeder relevanten Änderung `python -m pytest -q` (gesamte Suite, nicht nur einzelne Dateien) ausführen.
2. **Keine Test-State-Leaks:** Tests müssen in beliebiger Reihenfolge isoliert funktionieren. In-Memory-Caches (z. B. `system_settings_cache`), globale Variablen, Environment-Variablen oder temporäre Dateien dürfen niemals in nachfolgende Tests leaken (`tests/conftest.py` invalidiert den Settings-Cache vor/nach jedem Test).
3. **Keine lokalen Abhängigkeiten:** Tests dürfen nicht von lokalen `.env`-Werten, lokalen Datenbanken, laufenden Redis/Docker-Diensten, Windows-spezifischen Pfaden oder nicht in `requirements-dev.txt` enthaltenen Paketen abhängen.
4. **Template-/Route-Änderungen mit Tests abgleichen:** Wenn UI-Texte, Statuscodes oder Weiterleitungen in Templates/Blueprints geändert werden, müssen betroffene Assertions in `tests/` sofort mitgeprüft und angepasst werden.
5. **Reihenfolge-Test bei Cache-/Global-State:** Bei Änderungen an Caches, Hooks (`app/factory/hooks.py`) oder globalem App-State sicherstellen, dass die gesamte Suite (`python -m pytest -q`) am Stück grün bleibt.
