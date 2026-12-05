<img src="https://raw.githubusercontent.com/Optic00/ha-opti-akkusteuerung/main/custom_components/opti_akku/brand/icon.png" alt="Opti Akku" width="128">

# Opti Akku für Home Assistant

Opti Akku verbindet lokale Akkusteuerung mit einer optionalen Strategie für PV-Überschuss, Strompreise und Verbrauchsreserve. Die Einrichtung erfolgt über einen geführten Assistenten. Zusätzliche YAML-Automationen oder manuell angelegte Helfer sind für die Integration nicht erforderlich.

**Beta-Reihe 2026.11, aktueller Stand `2026.11-beta11`.** Die bisherige YAML-Automation bleibt im [Legacy-Branch](https://github.com/Optic00/ha-opti-akkusteuerung/tree/legacy-yaml) und im [Archivtag](https://github.com/Optic00/ha-opti-akkusteuerung/tree/legacy-yaml-2026-09-15) erhalten. Bestehende Anlagen bitte nach der [Migrationsanleitung](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/migration.md) umstellen.

> **Aktive Akkusteuerung:** Freigegebene Schreibzugriffe verändern das Lade- und Entladeverhalten. Falsche Einstellungen oder Fehler können zusätzliche Kosten und unerwünschten Betrieb verursachen. Herstellervorgaben beachten und andere schreibende Steuerungen vor der Freigabe deaktivieren. Neue Einträge starten ohne Schreibfreigabe; Shadow-Einträge bleiben dauerhaft lesend.

## Unabhängiges Projekt und Nutzungshinweise

Opti Akku ist ein unabhängiges Community-Projekt, keine offizielle Integration von SMA, Huawei, BYD oder Tibber. Aus der genannten Kompatibilität folgt keine Freigabe, Zertifizierung oder Supportzusage dieser Unternehmen. Hersteller- und Produktnamen dienen zur Beschreibung der unterstützten Geräte und Schnittstellen; die Rechte daran verbleiben bei den jeweiligen Rechteinhabern.

Die Software wird unter der [MIT-Lizenz](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/LICENSE) ohne zugesicherte Fehlerfreiheit, Verfügbarkeit oder Eignung für eine bestimmte Anlage bereitgestellt. Es gibt keine Zusage bestimmter Einsparungen oder einer bestimmten Batterielebensdauer. Aktive Steuerung kann Kosten, Batterieverschleiß oder Schäden verursachen. Der Lizenztext enthält Gewährleistungs- und Haftungsausschlüsse; zwingende gesetzliche Rechte bleiben unberührt. Warnhinweise und eine Schreibfreigabe sind kein pauschaler Haftungsverzicht. Herstellerbedingungen, Anlagenparameter und einen geeigneten Rückweg vor dem Schreibbetrieb prüfen.

## Voraussetzungen und Geräte

- Home Assistant ab **2026.9.1**, HACS für die komfortable Installation.
- **SMA Sunny Tripower Smart Energy** STP5.0/6.0/8.0/10.0-3SE-40 mit aktiviertem Modbus TCP. Die Einrichtung prüft Geräteprofil und Identität lesend. Der bisherige praktische Pilotumfang ersetzt keine Abnahme jeder Modell-/Firmwarekombination.
- **SMA Sunny Boy Storage nur als lesender Test:** Das Profil läuft immer im Shadow-Modus und steuert den Akku nicht. Es dient dazu, die Register am Gerät zu prüfen: [SBS-Lesetest](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/sbs-lesetest.md).
- **SMA Sunny Island nur als lesender Test:** Wie beim Sunny Boy Storage läuft das Profil immer im Shadow-Modus und steuert den Akku nicht: [Sunny-Island-Lesetest](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/sunny-island-lesetest.md).
- **Huawei Solar ist experimentell:** nutzt eine bereits eingerichtete Huawei-Solar-Integration und deren Entitäten/Dienste. Sie wird nicht ersetzt. Voraussetzungen und Grenzen: [Huawei](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/HUAWEI_CONTROL.md).
- Stromtarif, PV-Prognose, Wärmepumpe und Fahrzeug sind optionale externe Quellen. Anbieter müssen bereits in HA eingerichtet sein.

## Installation mit HACS

1. In HACS unter **Benutzerdefinierte Repositories** `https://github.com/Optic00/ha-opti-akkusteuerung` als Typ **Integration** hinzufügen.
2. **Opti Akku → Herunterladen → Benötigst du eine andere Version?** öffnen und unter **Release** die gewünschte veröffentlichte Beta wählen. HACS 2.0.5 bietet ohne diese Auswahl zunächst den Hauptzweig an. Dieser bleibt Entwicklungsstand und ist keine stabile Freigabe.
3. Home Assistant neu starten.
4. Unter **Einstellungen → Geräte & Dienste → Integration hinzufügen → Opti Akku** den Assistenten starten. Für den ersten Vergleich Shadow eingeschaltet lassen.

Dies ist ein benutzerdefiniertes HACS-Repository, keine behauptete Aufnahme in die HACS-Standardliste. Wurde das Repository unter einer anderen Kategorie hinzugefügt, in HACS entfernen und als Integration neu hinzufügen. Eine bereits manuell installierte Opti-Akku-Integration nicht löschen oder neu anlegen: [Übernahme durch HACS](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/migration.md#manuell-installierte-integration).

## Entfernen

1. **Schreibzugriffe freigeben** ausschalten. Opti sendet dabei einen
   Pausenbefehl. Danach den tatsächlichen Gerätezustand prüfen; eine bestätigte
   Pause ist keine dauerhafte Hardware-Einstellung. Wie bei jedem Wechsel gilt
   der vorbereitete [Rückweg](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/migration.md#rückweg).
2. Unter **Einstellungen → Geräte & Dienste → Opti Akku** den Eintrag über
   **⋮ → Löschen** entfernen. Die gespeicherten Einstellungen und die
   Lernhistorie dieses Eintrags werden dabei mit gelöscht.
3. In HACS **Opti Akku → Entfernen** wählen und Home Assistant neu starten.

Shadow- und Vergleichsaufzeichnungen im Ordner `opti_akku_shadow/` des
HA-Konfigurationsverzeichnisses bleiben erhalten und können bei Bedarf von Hand
gelöscht werden.

## Funktionen

- SMA-Telemetrie und Steuerung über die Modbus-Schnittstelle von HA; wahlweise Beobachtung, Strategie oder manuelle Betriebsarten.
- Lade-/Entladegrenzen, optionale Ladekurve am Ladeende, Hysterese, Preisfenster, Reserveplanung und optionale Balancing-Planung.
- Native Tibber-Preise über die vorhandene HA-Integration, Börsenpreise aus der HACS-Integration EPEX Spot, zugeordnete Preisentitäten oder feste Zeitfenster (etwa ein Nachttarif).
- Optionaler Wirtschaftlichkeitsvergleich und Energierestwert mit ausdrücklich eingetragenen Kosten- und Effizienzannahmen; ein darauf beruhender automatischer Entladeschutz für SMA ist separat zuschaltbar und standardmäßig aus.
- Optionales Stundenverbrauchsprofil mit Recorder-Import und gesonderter Aktivierung für die Peak-Reserve.
- „Hausverbrauch enthält Wallbox-Ladung“ bereinigt auch die Forecast-Scores. Bei ungültigen EV-Daten dient die gültige unbereinigte Hauslast als Ersatz. `reserve_plan` zeigt Sonnentag-Score, Horizontgrund und Fehler der EV-Bereinigung.
- Optionale EV-Entladesperre und frühere PV-Ladung des Hausakkus bei Fahrzeug-Ladebedarf.
- Geführtes Einstellungsmenü, Diagnoseentitäten und passive 24-Stunden-Aufzeichnung für Shadow und laufende Steuerung.

BYD-Zellüberwachung, KI-Tagesreport und eine eigene Wallbox-/Wärmepumpensteuerung gehören nicht dazu. Eine vollständige zukünftige Heizlast- oder Fahrzeug-Rückkehrprognose wird nicht versprochen. Huawei-Hardwarepilot und vollständige EV-/Nacht-/Preispeak-Abnahme des öffentlichen Kandidaten stehen vor einer stabilen Freigabe noch aus.

## Dokumentation

- [Änderungsprotokoll](CHANGELOG.md)
- [Einrichtung und Einstellungen](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/configuration.md)
- [Betrieb, Shadow und Schreibschutz](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/operation.md)
- [Migration und Rückweg](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/migration.md)
- [Strompreise](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/PRICE_SOURCES.md), [Anlagenbilanz](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/PLANT_MODEL.md), [Huawei](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/HUAWEI_CONTROL.md)
- [Bedarfsprofil, Peak-Reserve und EV-Vorbereitung](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/forecast-and-ev.md)
- [Entwicklung und Prüfung](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/development.md)

Die Strategiequellen liegen unter `strategy/`; das daraus erzeugte JSON wird mit der Integration ausgeliefert. Herkunft und Anpassungen sind dort dokumentiert. Gerätetreiber und Strategie bleiben intern getrennt, damit später andere Adapter oder eine eigenständige Strategie angebunden werden können.

Fehler bitte über die [Issue-Vorlage](https://github.com/Optic00/ha-opti-akkusteuerung/issues/new/choose) mit Version, Gerät/Firmware und erwartetem Verhalten melden. Bei einer eingerichteten HACS-Integration hilft der in Home Assistant angebotene, selbst geprüfte [Diagnoseexport](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/docs/operation.md#diagnose-herunterladen). Issues und Anhänge sind öffentlich. Keine Zugangsdaten, Seriennummern, Adressen, Standort-/Fahrzeugdaten, vollständigen HA-Konfigurationen oder privaten Messhistorien anhängen. Logs, Screenshots und Shadow-Dateien nicht als automatisch anonymisiert ansehen; nur den nötigen Ausschnitt nach eigener Prüfung teilen. Sicherheitslücken bitte nach [SECURITY.md](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/SECURITY.md) privat melden. Hinweise zum Mitwirken stehen in [CONTRIBUTING.md](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/CONTRIBUTING.md). Lizenz: [MIT](https://github.com/Optic00/ha-opti-akkusteuerung/blob/main/LICENSE).
