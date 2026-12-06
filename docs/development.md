# Entwicklung und Prüfung

GitHub ist die öffentliche Entwicklungsquelle. Die YAML-Vorgänger bleiben ausschließlich im Legacy-Branch. Laufzeitcode und alle Ressourcen liegen unter `custom_components/opti_akku`; private Konfigurationen, Handoffs und Messungen gehören nicht ins Repository.

Mit Python 3.14.2 oder neuer:

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-test.txt
ruff check custom_components tests tools
mypy
python tools/build_strategy_resources.py --check
pytest --timeout=60 -n auto --cov=custom_components/opti_akku --cov-report=term-missing --cov-report=json:coverage.json
python tools/check_coverage.py coverage.json .github/coverage-baseline.json
python tools/build_package.py
```

`-n auto` verteilt die Tests mit `pytest-xdist` auf alle CPU-Kerne; für einen
einzelnen Test oder zum Debuggen `-n 0` angeben. Die Abdeckung wird dabei über
`pytest-cov` zusammengeführt.

Optional prüft [pre-commit](https://pre-commit.com) vor jedem Commit Ruff,
JSON/YAML/TOML-Syntax und ob das Strategie-JSON zu `strategy/*.yaml` passt:

```sh
pip install pre-commit
pre-commit install
```

Die Ruff-Version in `.pre-commit-config.yaml` mit `requirements-test*.txt`
synchron halten. Maßgeblich bleibt die CI.

`requirements-test.txt` prüft die unterstützte Mindestversion Home Assistant
2026.9.1. Die CI prüft zusätzlich Home Assistant 2026.10.4 mit
`requirements-test-ha-2026.10.txt` in einem eigenen Job. Für einen lokalen Lauf
mit dieser Version in einer separaten virtuellen Umgebung denselben Ablauf
verwenden und bei der Installation die zweite Anforderungsdatei angeben.

Die Suite prüft unter anderem HA-Lifecycle, Konfigurationsdialoge, Migration, native Modbus-Kommunikation gegen einen lokalen Simulator, Schreibsperren, Strategie, Quellen, Prognosen und den Import eines entpackten Pakets ohne Quellcheckout. Sie ersetzt keine Geräteabnahme.

Änderungen an `strategy/*.yaml` mit `python tools/build_strategy_resources.py` bauen und das JSON mit committen. Der historische Importer ist kein regulärer Buildschritt. HACS lädt das Repository-Verzeichnis; das manuelle ZIP enthält den Pfad `custom_components/opti_akku/` und ist kein aktiviertes `zip_release`-Asset.

Die CI verhindert zusätzlich Rückschritte bei der Abdeckung einzelner Module.
Neue Module müssen mindestens 95 Prozent erreichen. Die Typprüfung startet bewusst
mit Arbitrage, Gerätevertrag, Befehlsnachweis, Prognosegenauigkeit,
Wiederanlauf-Gate, Lastprofil, Anlagenbilanz, Quellenalter und nativen Tibber-Preisen. Die
strikten Regeln gelten nur für diese neun direkt genannten Module; deren
Importe werden dabei nicht transitiv typgeprüft. Weitere Module werden erst
nach ihrer Bereinigung in die verbindliche Liste aufgenommen. Ruff prüft neben Syntax und
undefinierten Namen auch häufige Python-Fehler über die Bugbear-Regeln.

Hassfest und die HACS-Anforderungen laufen ebenfalls in der CI, zusätzlich
jeden Montag früh als geplanter Lauf, damit neue Regeln in Home Assistant oder
HACS auffallen, bevor ein PR kommt. Ein neuer Push auf denselben PR oder
Arbeitsbranch bricht den noch laufenden älteren Lauf ab. Läufe auf `main`, der
Wochenlauf und manuell gestartete Läufe haben je eine eigene Gruppe und laufen
immer vollständig. Vor folgenreichen
Änderungen gilt die [Review-Regel](../REVIEW_POLICY.md). Version in Manifest,
Projektmetadaten und Release-Tag synchron halten. Vorabversionen bleiben ausdrücklich
Beta; ein grüner Testlauf ist kein Hardware- oder Langzeitnachweis. Der aktuelle
Stable-Fortschritt wird in [Roadmap #85](https://github.com/Optic00/ha-opti-akkusteuerung/issues/85)
geführt.

## Versionen und Releases

Das [Änderungsprotokoll](../CHANGELOG.md) wird pro Release gepflegt; der Release-Workflow erzeugt weiterhin Release-Notizen.

Versionen folgen dem Veröffentlichungsmonat. Auf `2026.9-beta11` folgt im
Oktober `2026.10-beta1`; eine stabile September-Version wurde nicht veröffentlicht.
Weitere Oktober-Betas hießen beispielsweise `2026.10-beta13`; im November
folgen `2026.11-beta1` bis `2026.11-beta11`, im Dezember
`2026.12-beta1` und `2026.12-beta2`. Eine spätere stabile
Version erhält den Veröffentlichungsmonat mit `.0`, danach `.1` für eine Fehlerkorrektur.
Die Jahres- und Monatsangabe bezeichnet Opti Akku, nicht die erforderliche
Home-Assistant-Version.
Manifest, `pyproject.toml` und Release-Tag müssen exakt übereinstimmen. Vorhandene
Releases werden nicht nachträglich ersetzt; Korrekturen erhalten eine neue Version.

Vor der Veröffentlichung müssen die PR-Checks und das unabhängige Review
abgeschlossen sein. `python tools/build_package.py --tag <Release-Tag>` prüft den
Versionsvertrag und baut ein reproduzierbares ZIP ausschließlich aus eingecheckten
Komponentendateien. Das ZIP wird für manuelle Installationen in das HA-Konfigurationsverzeichnis
entpackt; es enthält bereits `custom_components/opti_akku/`.

Nach dem Merge wird auf dem geprüften Commit ein annotierter Tag erstellt und gepusht,
zum Beispiel mit `git tag -a 2026.9-beta10 -m "Opti Akku 2026.9-beta10"`. Vor dem Push
prüft `python tools/build_package.py --tag 2026.9-beta10 --check-release-ref`, dass
Manifest und Projektversion übereinstimmen, der Tag annotiert ist und auf `HEAD` zeigt.
Der Release-Workflow führt diesen Preflight vor dem ersten Build aus, baut das ZIP
zweimal mit identischen Bytes und erzeugt einen **Release-Entwurf samt ZIP**. Betas
erhalten das Prerelease-Kennzeichen.
Erst nach erfolgreichem Workflow und Prüfung der Release-Notizen wird der Entwurf
veröffentlicht. Ein erneuter Lauf ersetzt kein bestehendes Release. Nach Prüfung eines gescheiterten
Laufs kann **Prepare release → Run workflow** auf `main` denselben bestehenden
annotierten Tag erneut vorbereiten; der Tag wird dabei nicht verändert.

HACS lädt weiterhin den Komponentenordner aus dem gewählten Tag. Das zusätzliche
ZIP ist für manuelle Installation; `zip_release` bleibt deshalb aus.
Anschließend Versionsauswahl und Download in HACS
prüfen. Release-Notizen nennen HA-Mindestversion, Änderungen, bekannte Grenzen
sowie Backup und ausgeschaltete Schreibfreigabe vor einem Update.
