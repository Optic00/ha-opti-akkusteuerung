# Release-Plan: von Beta zur stabilen Version

Stand: 31.12.2026, geprüft gegen `main` auf `0c0f4f8` (nach 2026.12-beta2).
Der Befund in den Tabellen stammt vom 14.11.2026 (`9bf0107`, 2026.11-beta8);
den aktuellen Stand fasst „Umsetzungsstand“ zusammen. Versionen zählen je
Veröffentlichungsmonat (`JJJJ.MM-betaN`), siehe `docs/development.md`.

Dieses Dokument ergänzt die [Qualitäts-Roadmap #85](https://github.com/Optic00/ha-opti-akkusteuerung/issues/85).
#85 verfolgt die fachlichen und Hardware-Abnahmen; hier stehen die formalen
Prüfpunkte aus den [HACS-Anforderungen](https://hacs.xyz/docs/publish/integration/)
und der [Integration Quality Scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/rules)
von Home Assistant sowie der Release-Prozess. Die Qualitätsskala dient wie in
#85 als Prüfliste, nicht als offizielle Einstufung.

## Kurzfazit

Die technische Basis ist für eine Custom-Integration ungewöhnlich weit. CI mit
Hassfest, HACS-Validierung, Ruff, Mypy, Pytest gegen zwei HA-Versionen,
Coverage-Gate und reproduzierbarem Paketbau läuft und ist als Pflicht-Check
für `main` geschützt. Diagnoseexport, Übersetzungen (de/en vollständig
synchron; das heißt nicht, dass alle Entitäten übersetzt sind, siehe 1.6), Options-Flow, Unique-ID-Prüfung und `runtime_data` sind vorhanden.

Das Kurzfazit beschreibt den Befund vom 14.11. vor der Umsetzung; was davon
inzwischen erledigt ist, steht unter „Umsetzungsstand“.

Was eine stabile Version noch aufhält, sind vor allem drei Dinge:

1. die offenen Abnahmen aus #85 (SMA-Hardware, Planer, Mehrtagesbetrieb),
2. ein fehlender Stabilisierungsschritt im Release-Prozess (Feature-Freeze und
   Release Candidate statt weiterer Feature-Betas),
3. einige Lücken in der Qualitätsskala, die Nutzer direkt sehen:
   unübersetzte Fehlermeldungen, wenige Feldbeschreibungen im Einrichtungsdialog
   und Hinweise über `persistent_notification` statt Reparaturen.

## Umsetzungsstand

Stand 31.12.2026 (Vorbereitung 2026.12-beta3):

- **Silber vollständig:** Mit #249 ist auch `log-when-unavailable` erfüllt.
- **P0 offen:** #151 (SMA-Hardware und Ausfallverhalten) ist der längste Pfad.
  #155 ist erledigt. Für #222 fehlt der Live-Nachweis einer Nacht mit Netzladen
  trotz Standby; der Wintermodus-Fix (#270) ist in 2026.12-beta1.
- **Feature-Freeze ab 2026.12-beta2** (entschieden 05.12.2026). beta2 enthält
  die Fehlerkorrektur #277 (#278) und die Ladedrossel nach höchster Zellspannung (Schutz vor BMS-Überspannung). Der Fehler #276
  (Ladefenster endet an einer Mini-Spitze) folgt als Fehlerkorrektur. Ab beta2
  nur noch Fehlerkorrekturen bis zur stabilen Version. Begleitende Ergänzungen,
  die eine Korrektur absichern oder beobachtbar machen, sind erlaubt (in beta3
  die optionale Abrufzeit-Quelle aus #288 und die Schattenwert-Attribute aus
  #285).
- **2026.12-beta3** bündelt die Fehlerkorrekturen nach dem Freeze: #276 (#285,
  geändertes Ladefenster, das auch die SMA-Standby-Reserve nutzt),
  Prognosealter #264 (#288), Winter-Tor #289 (#290), Huawei #283 (#286) und #292
  (#296), Max-SoC und EV-Sperre (#295) sowie SMA unter der Min. Ladeleistung
  (#294). Die Erhaltungsladung #291 (#293) folgt nach beta3. Die Huawei- und
  SMA-Korrekturen sind nicht an echter Hardware geprüft.
- **CI-Pin:** `habluetooth` ist in den Test-Requirements auf die Version aus HAs
  `package_constraints.txt` gepinnt, weil `habluetooth` 10.0 das Fixture-Setup
  von `pytest-homeassistant-custom-component` bricht (#286).
- **Preisquellen:** Tibber, Preisentitäten (seit 2026.12-beta1 auch das
  `data`-Attribut der HACS-Integration EPEX Spot, #279) und feste Zeitfenster.
- **CI:** Getestet wird gegen HA 2026.9.1 (Mindestversion) und 2026.10.4. Ein
  Testjob für 2026.11 wartet auf ein Release von
  `pytest-homeassistant-custom-component` für 2026.11. Dependabot hebt den
  HA-Test-Stack deshalb nicht mehr an; er wird von Hand nachgezogen, ohne die
  Mindestversion zu ändern.
- **Nach der stabilen Version geparkt:** #136, #137, #248 (#250), #260.

Stand 14.11.2026 nach den PRs #239 bis #244:

- **P1 vollständig erledigt:** 1.1 übersetzte Ausnahmen und 1.2 Feldbeschreibungen (#242),
  1.3 `PARALLEL_UPDATES` und 1.5 `quality_scale.yaml` (#240), 1.4 Reparaturen (#243),
  1.6 Entitätsnamen übersetzt (#244). Bestehende Installationen behalten ihre
  Entity-IDs; bei neuen bildet HA sie aus dem übersetzten Namen in der Sprache der
  Instanz (Deutsch bei deutscher Instanz, sonst Englisch).
- **P3 erledigt bis auf 3.4:** Wochenlauf, `concurrency`, `pytest-xdist` und
  `pre-commit` (#239). Offen bleibt 3.4 (`ruff format` und erweitertes Regelset).
- **Offen:** P0 (Abnahmen in #85, Feature-Freeze, Unterstützungsumfang) und P2.

Die Tabellen unten zeigen den Befund vom 14.11. vor der Umsetzung.

## Priorisierte Lückenliste

Legende: **P0** blockiert die stabile Version, **P1** vor der stabilen Version
erledigen, **P2** bald danach, **P3** Pflege und Komfort.

### P0: Blocker für die stabile Version

| # | Lücke | Nachweis | Vorschlag |
|---|---|---|---|
| 0.1 | Offene Abnahmen aus #85 | #85 ist die maßgebliche Checkliste. Stand 05.12.: #151 offen, #155 erledigt, #222 wartet auf den Live-Nachweis, #277 ist mit #278 in 2026.12-beta2, #276 folgt danach als Fehlerkorrektur. Stand 11.11.: #151 (SMA-Hardware und Ausfallverhalten), #155 (Schattenplaner gegen echten Verlauf), Mehrtagesbetrieb, getrennter Huawei-Nachweis, Restore. Dazu #222 (geplantes Netzladen darf nicht am Standby des STP SE bei 0 % scheitern), in #85 als Freigabeprüfung geführt | Bleiben in #85; stabile Version erst nach allen Haken dort, #222 eingeschlossen. Soll ein Punkt stattdessen als bekannte Grenze gelten, wird das zuerst in #85 mit geänderter Abnahme und eingeschränktem Unterstützungsumfang (0.3) festgehalten. Huawei ggf. ausdrücklich als „experimentell“ aus dem Stabilitätsversprechen ausnehmen (README nennt es schon so). |
| 0.2 | Kein Feature-Freeze vor Stabil | beta3 bis beta8 in vier Tagen, darin neue Funktionen (#219, #223, #225, #227) und ein Schreibstillstand-Fix (#229) | Release-Candidate-Phase einführen: ab einem festgelegten Beta-Tag nur noch Fehlerkorrekturen, Mindestlaufzeit z. B. 14 Tage auf mindestens einer echten Anlage ohne neuen Critical/Important-Befund. Regel in `docs/development.md` aufnehmen. Der Versionsvertrag in `tools/build_package.py` erlaubt nur `-betaN` und `.N`; entweder die RC-Phase im Beta-Schema führen oder `-rcN` dort, in `test_package.py` und im Release-Workflow (Prerelease-Kennzeichen) ergänzen. |
| 0.3 | Stabilitätsversprechen ungeklärt | README und CHANGELOG sagen „bleibt Beta“ | Vor `.0` festlegen, was „stabil“ heißt: welche Backends/Profile unterstützt sind (SMA STP SE) und welche Preisquellen (Tibber, Preisentitäten einschließlich EPEX Spot, feste Zeitfenster), was experimentell bleibt (Huawei, SBS, Sunny Island, Ehrgeiziges Vorladen, Peak-Rangfolge steuernd) und wie Breaking Changes angekündigt werden. In README als Abschnitt „Unterstützungsumfang“. |

### P1: Lücken der Qualitätsskala, die Nutzer sehen

| # | Regel (Stufe) | Befund | Vorschlag |
|---|---|---|---|
| 1.1 | `exception-translations` (Gold), `action-exceptions` (Silber) | Rund 30 `HomeAssistantError` mit fest eingebautem Text, gemischt Deutsch und Englisch (z. B. „Wechselrichter ist nicht erreichbar“ neben „Historical import failed …“) in `coordinator.py`; ebenso `ConfigEntryError` in `__init__.py` | Auf `translation_domain`/`translation_key` umstellen, Texte unter `exceptions` in `strings.json` und gleichzeitig in `translations/en.json` und `translations/de.json`; die drei Dateien sind heute vollständig synchron und sollen es bleiben (ggf. Test, der die Schlüsselmengen vergleicht). Beseitigt nebenbei das Sprachmischmasch. Ungültige Nutzereingaben (z. B. `validate_setting` in `coordinator.py`: Wahrheitswert, Einstellwert, Akkumodus) auf `ServiceValidationError` umstellen; `HomeAssistantError` bleibt für Fehler bei der Ausführung (Gerät nicht erreichbar). |
| 1.2 | `config-flow` (Bronze): `data_description` | 12 beschriebene Felder bei 151 verschiedenen Feldern (333 Vorkommen über alle Config- und Options-Schritte) | Die Regel verlangt eine Beschreibung für jedes Feld. Vorrang haben Preis-, Reserve- und Spread-Parameter; abgeschlossen ist der Punkt erst bei vollständiger Abdeckung (Test, der fehlende `data_description` meldet). |
| 1.3 | `parallel-updates` (Silber) | Keine Plattform setzt `PARALLEL_UPDATES` | Ausdrücklich setzen, damit die Regel erfüllt und das Verhalten dokumentiert ist: `0` für `sensor`/`binary_sensor` (Coordinator), `1` für schreibende Plattformen. Die eigentliche Serialisierung leisten schon die Gerätesperre in `sma.py`/`sbs.py`/`huawei_control.py` und die `is_current`-Prüfung in `async_apply`; `PARALLEL_UPDATES` gilt nur je Plattform und ersetzt sie nicht. |
| 1.4 | `repair-issues` (Gold) | Handlungsbedürftige Zustände laufen über `persistent_notification` (`alerts.py`) | Für Fälle mit klarer Nutzeraktion (z. B. Geräteidentität geändert, fehlende Huawei-Bindungen, ungültige Quelle) Repair-Issues über `issue_registry` anlegen. Einen Repair-Flow nur dort, wo die Integration das Problem nach Bestätigung selbst beheben kann. Laufende Betriebsmeldungen können Benachrichtigungen bleiben. |
| 1.5 | Statusdatei `quality_scale.yaml` | Fehlt | Datei in `custom_components/opti_akku/` anlegen, je Regel `done`/`todo`/`exempt` mit Begründung. So wird der Stand prüfbar statt nur in Issues beschrieben. Ausnahmen: `reauthentication-flow` (keine Anmeldung), `discovery` (Modbus TCP), `inject-websession` (kein HTTP). |
| 1.6 | `entity-translations` (Gold) | Diagnose-Sensoren und Binärsensoren übernehmen ihren Namen aus den Strategie-Metadaten (`sensor.py`, `binary_sensor.py`: `_attr_name = meta.get("name", …)`), teils deutsch, ohne `translation_key`. Nur Kernsensoren und Steuer-Entitäten sind übersetzt | Allen Entitäten einen `translation_key` geben und Namen in `strings.json`/`en.json`/`de.json` führen; die Metadaten-Namen nur noch als Quelle für die Übersetzungen nutzen. Entity-IDs dürfen sich dabei nicht ändern (bestehende `unique_id` beibehalten). |

### P2: Gold- und Platinum-Punkte nach der ersten stabilen Version

| # | Regel | Befund | Vorschlag |
|---|---|---|---|
| 2.1 | `reconfiguration-flow` (Gold) | Verbindungswechsel liegt im Options-Flow unter „Wartung → Verbindung“ und schreibt Entry-Daten | Auf `async_step_reconfigure` umziehen. Das ist der HA-Standardort für Entry-Daten, Optionen bleiben Optionen. |
| 2.2 | `icon-translations` (Gold) | Kein `icons.json` | Icons für Entitäten und Zustände (z. B. Betriebsmodus) über `icons.json` statt im Code. |
| 2.3 | `strict-typing` (Platinum) | Mypy strict nur für 12 Module; `coordinator.py`, `config_flow.py`, `engine.py`, Plattformen fehlen | Schrittweise erweitern, Plattformen zuerst (klein), Coordinator zuletzt. |
| 2.4 | Config-Entry-Migration | `VERSION = 1`, kein `async_migrate_entry` | Erst nötig, wenn sich Entry-Daten ändern. Dann `MINOR_VERSION` nutzen und Migration testen, nicht still umdeuten. |
| 2.5 | Wartbarkeit | `coordinator.py` 2.770 Zeilen, `config_flow.py` 1.600 Zeilen | Coordinator nach Zuständigkeiten teilen (Schreibpfad, Quellen, Reporting); Options-Flow-Schritte in ein eigenes Modul. Kein Release-Blocker, senkt aber das Risiko jeder Änderung. |

### P3: CI und Entwicklungsablauf

Diese Punkte gehören in einen eigenen CI-PR.

| # | Lücke | Vorschlag |
|---|---|---|
| 3.1 | Kein geplanter Lauf | `schedule` (wöchentlich) für Hassfest und HACS-Validierung, damit Änderungen in HA oder HACS auffallen, bevor ein PR kommt. |
| 3.2 | Keine `concurrency` in `tests.yml` | `concurrency: { group: ${{ github.workflow }}-${{ github.ref }}, cancel-in-progress: ${{ github.event_name == 'pull_request' }} }` spart Läufe bei schnellen Pushes. |
| 3.3 | Testjobs 25 bis 30 Minuten | `pytest-xdist` (`-n auto`) prüfen. Coverage mit xdist funktioniert über `pytest-cov`. Vorher messen, welche Tests dominieren (`--durations=25`). |
| 3.4 | `ruff format` wird nicht geprüft, Regelset schmal (E4/E7/E9/F/B) | Erst `ruff format` einmalig anwenden (eigener PR, reine Formatierung), dann `ruff format --check` in CI. Danach Regeln stufenweise ergänzen: `I` (Importe), `UP`, `SIM`, `RUF`, `ASYNC`. |
| 3.5 | Kein `pre-commit` | `.pre-commit-config.yaml` mit Ruff (lint und format) und `check-json`/`check-yaml`; optional [pre-commit.ci](https://pre-commit.ci). |

## Bereits erfüllt (nicht erneut umsetzen)

- **HACS:** `hacs.json` mit HA-Mindestversion, Repo-Beschreibung und Topics,
  Issues aktiv, Releases mit Prerelease-Kennzeichen, Brand-Icon im Komponentenordner,
  HACS-Validierung in CI grün.
- **Manifest:** `codeowners`, `documentation`, `issue_tracker`, `iot_class`,
  `version`, `config_flow`; Hassfest in CI grün.
- **Bronze:** Config-Flow mit Verbindungstest, `unique_id` gegen Doppelanlage,
  `runtime_data`, `has_entity_name`, Übersetzungen, Entity-Kategorien,
  `async_config_entry_first_refresh`, Tests für Config-Flow.
- **Silber:** Entladen der Entry, `available` an allen Plattformen, Codeowner,
  Coverage-Gate (Baseline in `.github/coverage-baseline.json`).
- **Gold:** Diagnoseexport mit Allowlist statt Redaction, Geräte, deaktivierte
  Standard-Entitäten, Geräteklassen, umfangreiche Doku (Betrieb, Migration,
  Fehlersuche, Lesetests).
- **Prozess:** Branch-Schutz mit Pflicht-Checks, Dependabot für Actions und
  Pip, gepinnte Action-SHAs, reproduzierbarer Release-Build, CHANGELOG,
  Issue- und PR-Vorlagen, Sicherheitsrichtlinie, Cross-Model-Review-Pflicht.

## Freigabeprüfung der ersten stabilen Version

Die Reihenfolge Beta < `.0` ist durch `test_release_version_order` (AwesomeVersion
und `packaging`) abgedeckt, das Update-Verhalten von HACS nicht. Nach dem
ersten `.0`-Release kontrolliert prüfen: In HACS ohne Beta-Schalter wird das
Update angeboten, auch auf einer Installation mit der letzten Beta. Falls nicht,
sofort mit `.1` korrigieren statt das Release zu ersetzen.

## Distribution

- **HACS-Standardliste:** Optional. Voraussetzungen erfüllt die Integration
  weitgehend. Eine Aufnahme bringt mehr Nutzer und damit mehr Support. Empfehlung:
  erst nach der ersten stabilen Version und mindestens einem Bugfix-Release
  einreichen.
- **Englische Kurzfassung:** README und Doku sind Deutsch, die UI ist
  zweisprachig. Für die HACS-Standardliste und internationale Nutzer einen
  kurzen englischen Abschnitt (Zweck, Unterstützungsumfang, Installation,
  Sicherheitshinweise) oben im README ergänzen.

## Vorgeschlagene Reihenfolge

Stand 31.12.2026; P1 und P3 (bis auf 3.4) sind erledigt.

1. Abnahmen aus #85 laufen parallel zu allem Folgenden, vor allem #151; sie sind der längste Pfad.
2. 2026.12-beta2 mit der Fehlerkorrektur #277 (#278) und der Zellspannungs-Drossel; ab dann Feature-Freeze. 2026.12-beta3 mit den Fehlerkorrekturen danach (#276, #264, #289, #283, #292, #294, #295), die Erhaltungsladung #291 folgt.
3. Unterstützungsumfang (0.3) im README festlegen, danach RC-Phase (0.2) mit Mindestlaufzeit auf einer echten Anlage.
4. Wenn #85 abgehakt und die RC-Phase ohne neuen Befund durchlaufen ist: `.0` mit Freigabeprüfung.
5. Danach die Restpunkte aus #264, geparkte Funktionen (#136, #137, #248/#250, #260), P2, 3.4 und Distribution.
