## Geführte Einrichtung und Konfiguration

Der native HA-Assistent beginnt mit der Backendwahl
SMA Modbus oder Huawei Solar. Der SMA-Pfad führt durch Verbindung, Anlage, Batteriegrenzen,
Stromtarif (Preisentitäten, vorhandene Tibber-Anbindung oder feste Zeitfenster), PV-Prognose und Benachrichtigungen. Wallboxen und Balancing werden nur bei Bedarf
abgefragt. Die Zusammenfassung zeigt Quellen, SoC-Grenzen und Shadow-/Standardmodus.
Erst das abschließende Speichern übernimmt die Einstellungen. Es werden keine
externen Helfer oder Automationen angelegt.

Später öffnet **Konfigurieren** die Bereiche Anlage, Batterie, Stromtarif und
PV-Prognose. Unter **Optionale Funktionen** stehen Wallbox, PV-Vorbereitung fürs
Auto, Balancing, Bedarfsprofil, Wirtschaftlichkeitsvergleich, die experimentelle
Peak-Rangfolge, ehrgeiziges Vorladen und Benachrichtigungen.
**Erweitert und Diagnose** enthält Verbindung, Messquellenvergleich und Feinabstimmung.
Die eigenständige Vergleichskonfiguration bleibt erhalten, um andere Messquellen
vor einer aktiven Umstellung zu prüfen.
Alle Änderungen bleiben bis **Prüfen und speichern** ein Entwurf. Reine
Strategiewerte werden als ein validierter Satz ohne Neuladen übernommen;
Verbindungs- oder Quellenänderungen laden die Integration neu. Vorhandene
Entitäts-IDs bleiben erhalten, auch wenn die angezeigten Namen kürzer werden.
Bei neuen Installationen sind einzelne Zahlen- und technische Schalterentitäten
standardmäßig deaktiviert: Die Konfiguration erfolgt über das Menü. Wer diese
Entitäten für eigene Automationen benötigt, kann sie in der Entitätsverwaltung
aktivieren. Die Hauptfreigabe und Betriebsart bleiben direkt bedienbar, ebenso
„Minimaler Ladestand“ und „Maximaler Ladestand“, die bei neuen Installationen
aktiviert sind. In bestehenden Installationen lassen sich diese beiden
Entitäten in der Entitätsverwaltung aktivieren; Home Assistant lädt die
Integration danach neu. Bestehende
Entitäten und deren Aktivierungszustand werden beim Upgrade nicht verändert. Interne Rechensensoren sind Diagnose und bei neuen
Einträgen standardmäßig deaktiviert. Bereits aktivierte Diagnosen werden beim
Upgrade nicht gegen die Auswahl des Benutzers deaktiviert.

Der Assistent prüft ausgewählte Quellen auf Verfügbarkeit, Alter, Zahlenwerte,
Einheit und zusammengehörige Quellen. Widersprüchliche Euro-/Cent-Angaben werden
abgelehnt. Preisoptimierung kann durch leere Preisfelder ausgelassen werden,
Prognoseplanung durch drei leere Prognosefelder; die Zusammenfassung weist auf
fehlende Quellen hin. Cloud-Anbieter müssen weiterhin vorher in HA eingerichtet
sein. Vorschläge bereits vorhandener kanonischer Quellen sind bearbeitbar.
Bei Modus, Ladestatus und Smart Cost von evcc wird nur geprüft, ob der Zustand
gültig ist. Das Alter des Werts spielt keine Rolle, weil evcc unveränderte Werte
nicht regelmäßig neu senden muss.

Nach der Einrichtung unter **Akku und Leistungsgrenzen** kann die **Prognoseunabhängige Ladegrenze**
vorübergehend aktiviert werden. Dann verwendet die berechnete Ladeleistung die
eingestellte maximale Ladestärke statt der prognoseabhängigen Staffelung.
Temperaturdrosselung und -abschaltung, der obere SoC-Taper ab 97 Prozent sowie
der Balancing-Taper bleiben wirksam. Das gilt sowohl für manuell gewählte als
auch für automatisch gewählte Modi, die die berechnete Ladeleistung verwenden
(**Akku nur Laden**, **Akku Dynamisch**, **Akku Netzladen**).
Nach HA-Neustart oder Neuladen der Integration ist die Option wieder aus; eine
YAML-Migration aktiviert sie nicht automatisch. Ausnahme ist das Neuladen nach dem
Aktivieren einer Opti-Entität, siehe [Betrieb](operation.md). Nicht zusammen mit Verbindungs-
oder Quellenänderungen einschalten, da diese ein Neuladen auslösen. Die Wattgrenze wird übernommen.
Eine Ladeobergrenze erzwingt kein reines PV-Laden; dafür müssen auch Betriebsart,
Mindestladeleistung und Netzladefreigaben passen. **Strategie berechnen** aus
bleibt eine Pause, auch bei manueller Moduswahl. Die Option ist kein Ersatz für
Schreibfreigabe oder Hauptschalter.

### Standby-Reserve vor Netzladen (nur SMA)

Ein Sunny Tripower Smart Energy geht nachts mit leerem Akku in Standby und nimmt
bis zum Morgen keinen Befehl an (#103). Unter **Akku und Leistungsgrenzen** legt
„Standby-Reserve vor Netzladen“ (Standard 3 %, 0 = aus) fest, bei welchem
Ladestand Opti Akku das Entladen beendet, wenn vor Sonnenaufgang ein
Netzladefenster möglich ist. Geprüft werden dieselben Bedingungen wie beim
Peak-Vorladen und beim Laden unter der Einspeisevergütung; künftiger Ladestand
und Prognosewert gelten dabei als erfüllt. In Nächten ohne mögliches Netzladen
entlädt der Akku weiter bis zum minimalen Ladestand. An der Reserve wird der
Modus „Akku nur Laden“ ohne Mindestladen.

Eine Entladesperre hält den Ladestand über mehrere dunkle Tage nicht: Durch den
Eigenverbrauch sank er bei einem Melder trotz MinSOC 10 % in gut drei Tagen von
9 auf 0 % ([#291](https://github.com/Optic00/ha-opti-akkusteuerung/issues/291)).
Liegt er unter der Reserve und sind die übrigen Bedingungen erfüllt, lädt Opti
Akku kurz aus dem Netz bis 2 % über die Reserve, höchstens bis maxsoc („Erhaltungsladung“,
Entscheidung `standby_charge`), auch wenn MinSOC höher ist. In teuren Slots
(EXPENSIVE, VERY_EXPENSIVE), bei unbekanntem Preisniveau und während einer E-Auto-Schnellladung wartet ihr
Start, außer der Ladestand liegt bei höchstens 1 %; eine laufende Ladung geht weiter. Mit der Standardreserve sind es bei
10 kWh Kapazität höchstens rund 0,6 kWh, mit höherer Reserve entsprechend mehr.
Balancing, die E-Auto-Vorbereitung und manuelle Modi haben Vorrang. Ist der Akku schon
vor Sonnenuntergang leer oder kein Netzladen geplant, hilft sie nicht. Mit 0
ist auch sie aus. Die
Mindestgrenze, ab der ein Gerät wach bleibt, ist nicht für jede Anlage belegt:
Ein Melder kam mit 2 % aus. Bleibt angefordertes Netzladen trotzdem am Standby
hängen, meldet *Einstellungen → Reparaturen* „Netzladen blockiert:
Wechselrichter im Standby“ (#222).

### Ladekurve am Ladeende

Unter **Akku und Leistungsgrenzen** lässt sich optional eine **Ladekurve** mit
bis zu fünf Punkten eintragen, jeweils Ladestand in Prozent und maximale
Ladeleistung in Watt ([#205](https://github.com/Optic00/ha-opti-akkusteuerung/issues/205)).
Ab dem Ladestand eines Punkts gilt seine Leistung als Obergrenze, bis der
nächste Punkt erreicht ist. Unterhalb des ersten Punkts begrenzt die Kurve
nicht, abgesehen vom Hystereseband (siehe unten). Ein Beispiel für einen Akku, dessen BMS am Ladeende abschaltet:

| Ab Ladestand | Maximale Ladeleistung |
|---:|---:|
| 85 % | 4000 W |
| 93 % | 3000 W |
| 99 % | 250 W |
| 100 % | 70 W |

Die Kurve senkt nur ab. Opti Akku nimmt immer das Minimum aus Kurve und allen
übrigen Grenzen: Temperaturdrosselung und -abschaltung, SoC-Stufen,
Balancing-Taper, **Max. Ladeleistung**, die prognoseunabhängige Ladegrenze und
die Freigabe bei PV-Spitzen. Eine PV-Spitze hebt die Kurve nicht auf. Die Kurve
gilt in jedem Modus, auch in den manuellen Modi, bei **Akku schnell Laden**,
**Akku 0.2C Laden** und beim Netzladen. Sie begrenzt die Ladeleistung der
Steuerung und das Ladefenster des Wechselrichters; die Entladeseite bleibt
unverändert. Ohne Eintrag ändert sich nichts.

Die Einrichtung prüft die Punkte: ganze Ladestände von 0 bis 100 %, jeder
Ladestand nur einmal, ganze Leistungen von 0 bis 10000 W, höchstens fünf Punkte.
Die Reihenfolge der Eingabe ist egal, gespeichert wird aufsteigend. Die Leistung
darf mit steigendem Ladestand nicht steigen, gleiche Werte sind erlaubt. Eine
zum Ladeende steigende Obergrenze widerspricht dem Zweck und ist fast immer ein
Tippfehler, etwa 2500 statt 250 W. Eine Änderung der Kurve lädt die Integration
neu.

Kleine Leistungen und Sonderfälle:

- Es gibt keine Mindestleistung. 0 W sperrt das Laden ab diesem Ladestand, auch
  beim Netzladen.
- Liegt die **Min. Ladeleistung** über der Kurvenleistung, senkt Opti Akku sie
  auf die Kurvenleistung. Der SMA-Adapter macht das bei jeder kleineren
  Ladeleistung so, etwa beim Balancing, bei Kälte oder während der
  Einschwingbegrenzung: Er lädt dann ohne Mindestleistung bis zu dieser Leistung,
  statt das Ladefenster zu schließen. Nur 0 W sperrt das Laden.
- Werte gehen in ganzen Watt an den Wechselrichter. Der SMA-Adapter schneidet
  Nachkommastellen ab, der Huawei-Pfad rundet auf die Schrittweite der Entität
  ab. Beides kann die Grenze nur unterschreiten.
- Die Einschwingbegrenzung des SMA-Adapters in **Akku Dynamisch** (500 W in
  den ersten 330 Sekunden) senkt nur weiter ab.
- Die Kurve wirkt mit dem nächsten Steuerzyklus (alle 15 Sekunden).
  Vorgezogene Schreibvorgänge vergleicht der SMA-Adapter in 50-W-Schritten:
  Ein Wechsel von 250 auf 70 W löst sofort einen Schreibvorgang aus, kleinere
  Änderungen folgen spätestens mit der regelmäßigen Erneuerung nach
  120 Sekunden. In den Modi mit festem Sollwert (**Akku Netzladen**,
  **Akku schnell Laden**, **Akku 0.2C Laden**) gilt der bisherige Sollwert
  während der Umschaltsequenz noch etwa zwei Sekunden, bevor der neue greift.
- Ob Wechselrichter und BMS sehr kleine Leistungen wie 70 W genau halten, hängt
  vom Gerät ab und ist nicht geprüft. Liegt die Kurvenleistung unter dem, was
  das Gerät regeln kann, lädt der Akku je nach Gerät etwas mehr, gar nicht oder
  schwankend; das zeigt nur die gemessene Akkuleistung.
- Jeder Punkt hat eine Hysterese von 2 Prozentpunkten. Beim Steigen greift
  ein Punkt sofort, sobald der Ladestand ihn erreicht. Beim Fallen bleibt
  seine Leistung wirksam, bis der Ladestand 2 Prozentpunkte unter dem Punkt
  liegt: Nach 99 % mit 250 W gilt die höhere Leistung erst ab 97 %. Ein
  Schwanken um eine Prozentstufe wechselt die Obergrenze so nicht. Die
  Hysterese hält eine Grenze nur länger niedrig und hebt nie eine an. Der
  Zustand liegt nur im Speicher. Nach einem Neustart, einem Neuladen oder
  einem unbekannten Ladestand gilt jeder Punkt innerhalb seines Bands als
  erreicht, also die niedrigere der beiden infrage kommenden Leistungen.
  `charge_power_limits` nennt die wirksame Stufe mit ihrem Freigabepunkt,
  etwa `Ladekurve ab 99 % SoC: Obergrenze aktiv (frei ab 97 %)`. Der Text
  bleibt gleich, solange dieselbe Stufe wirkt. Auch ein fehlgeschlagener
  Steuerzyklus verwirft den gemerkten Zustand.
- Ist der Ladestand unbekannt, gilt die kleinste Leistung der Kurve. Eine
  gespeicherte, ungültige Kurve sperrt das Laden.

Ob die Kurve gerade greift, zeigt der **Entscheidungsgrund** im Attribut
`charge_power_limits`, etwa `Ladekurve ab 93 % SoC: Obergrenze aktiv (frei ab 91 %)`, siehe
[Entscheidungen nachvollziehen](operation.md#entscheidungen-nachvollziehen).
Die **Geplante Ladeleistung** der Strategie enthält die Kurve nicht.

### Drossel nach höchster Zellspannung

Kurz vor dem oberen Knie ist der Ladestand von LFP-Akkus wenig verlässlich: Das
BMS kann noch rund 80 % melden, während die höchste Zelle schon nahe an ihrer
Überspannungsgrenze (bei BYD 3,65 V) liegt. Erst wenn sie diese erreicht, setzt
das BMS den Ladestand auf 100 %. SoC-Stufen und Ladekurve greifen dann zu spät,
und das BMS klemmt den Ladestrom mit „Cells overvoltage“.

Unter **Akku und Leistungsgrenzen** lässt sich deshalb die Quelle **Höchste
Zellspannung** eintragen (Volt oder Millivolt, z. B. ein BMU-Wert der BYD).
Wie bei der niedrigsten Zellspannung eignet sich nur ein schnell
aktualisierter Sensor; Werte älter als 180 s gelten als veraltet. Ab der
Einstellung **Zellspannungs-Drossel ab** (`input_number.opti_zellspannung_drossel_v`,
Standard 3,45 V, 0 = aus, sonst 3,35 bis 3,50 V) gelten drei Stufen:

| Höchste Zelle | Obergrenze | Bei 12,8 kWh |
|---|---:|---:|
| ab Schwelle | 10 % der Kapazität pro Stunde | 1280 W |
| ab Schwelle + 50 mV | 5 % | 640 W |
| ab Schwelle + 100 mV | 2 % | 256 W |

- Eine Stufe greift sofort, wenn ein einzelner Messwert sie erreicht. Weniger
  Ladestrom senkt auch die Zellspannung; ein Lösen nach Spannung würde deshalb
  pendeln. Eine erreichte Stufe bleibt, bis der Ladestand 2 Prozentpunkte unter
  dem höchsten Ladestand seit dem Auslösen liegt, also nach echtem Entladen.
  Springt das BMS zwischendurch auf 100 %, zählt der Abstand ab dort.
- Wie die Ladekurve senkt die Drossel nur ab und gilt in jedem Modus, auch bei
  manuellen Modi, beim Netzladen und bei einer PV-Spitze.
- Ist die Quelle eingetragen, aber veraltet, ungültig oder unplausibel (außerhalb
  2 bis 4 V), gilt ab 60 % Ladestand die strengste Stufe; darunter bleibt eine
  schon erreichte Stufe bestehen. Die Quelle erscheint zusätzlich als
  Quellenfehler.
- Ohne Quelle oder mit 0 ändert sich nichts. Eine erreichte Stufe wird
  gespeichert und gilt nach einem Neustart weiter, auch wenn die gedrosselte
  Zelle dann schon unter der Schwelle liegt. Steigt die Zellspannung während
  eines laufenden Schreibvorgangs in eine höhere Stufe und liegt die Ladeleistung
  des Befehls darüber, wird er verworfen; die höhere Stufe gilt dann als erreicht,
  und der nächste Befehl nutzt die strengere Grenze.
- Balancing erreicht weiter 100 %, nur langsamer. `charge_power_limits` nennt die
  wirksame Stufe, etwa `Zellspannungs-Drossel Stufe 1 (ab 3,45 V): 10 % der
  Kapazität bis zum Entladen`. Die **Geplante Ladeleistung** und die Planung des
  ehrgeizigen Vorladens enthalten die Drossel nicht.

Für ausgeschlossene Verbraucher wie Wallboxen gibt es unter **Anlage und
Messwerte** die Auswahl **Ausschlusslasten mit unverändert gültigen 0 W**.
Hier dürfen nur bereits ausgeschlossene Sensoren gewählt werden, deren
Integration unveränderte Nullwerte nicht regelmäßig meldet und einen
Verbindungsausfall zuverlässig als `unavailable` kennzeichnet. Für diese Quellen
bleiben exakt 0 W oder 0 kW ohne Altersgrenze gültig. Positive Leistungen,
ungültige Einheiten, fehlende oder nicht verfügbare Quellen werden weiterhin
abgewiesen. Hauszähler und zusätzliche Wechselrichter erhalten diese Ausnahme
nicht. Standardmäßig ist die Auswahl leer; ein hängender letzter Nullwert ohne
verlässliche Verfügbarkeitsmeldung ist kein Nachweis für einen ausgeschalteten
Verbraucher. Der Sensor für den rohen Hausverbrauch zeigt die dabei verwendeten
alten Nullwerte im Attribut `stale_zero_sources`. Eine Änderung der Auswahl
beginnt ein neues Verbrauchsprofil, damit unterschiedliche Gültigkeitsregeln
nicht vermischt werden.

### Prognosewerte im Dashboard und bisherige Mapping-Sensoren

Unter **Konfigurieren → PV-Prognose** können die ursprünglichen HA-Sensoren für
heute, morgen und den Rest von heute direkt ausgewählt werden. Die Helfer aus
`opti_mapping.yaml` sind für HACS keine Voraussetzung. Bei direkter Zuordnung
müssen Einheit und benötigte Attribute erhalten sein, insbesondere `estimate10`
für die P10-Mischung. Die Bedarfsprognose verwendet separat ausgewählte
Solcast-Quellen für heute und morgen mit datierten `detailedForecast`-Intervallen
und `pv_estimate10` in kW; diese Quellen werden im Bedarfsprofil konfiguriert.
Eine bestehende Umrechnung oder Zusammenfassung mehrerer Quellen
im Mapping darf nicht ersatzlos entfallen.

Für Dashboards sind diese Werte zu unterscheiden:

| Interner Wert | Anzeige in der Entitätsverwaltung | Bedeutung |
| --- | --- | --- |
| `sensor.opti_forecast_today_kwh` | PV-Prognose heute | Zugeordnete Tagesprognose, auf kWh normalisiert |
| `sensor.opti_forecast_tomorrow_kwh` | PV-Prognose morgen | Zugeordnete Tagesprognose für morgen, auf kWh normalisiert |
| `sensor.opti_forecast_effective_remaining_kwh` | Opti Forecast Effective Remaining kWh | Restprognose nach P10-/Median-Mischung und eingestelltem Optimismus |

Bei neuen Installationen ist die Morgenprognose als normaler Sensor aktiviert.
Beim Update bleibt eine bestehende Deaktivierung erhalten, auch wenn sie von
der Integration stammt. Den Sensor bei Bedarf einmal selbst aktivieren. Ohne
zugeordnete Quelle ist er nicht verfügbar. Die übrigen Prognoseanzeigen in der
Tabelle sind Diagnoseentitäten und standardmäßig deaktiviert. Unter **Einstellungen → Geräte & Dienste → Entitäten** nach Integration
**Opti Akku** filtern, deaktivierte Entitäten einblenden und den gewünschten Sensor
aktivieren. Die internen Namen
in der Tabelle sind keine garantierten HA-Entitäts-IDs. HA bildet diese aus
Geräte- und Entitätsnamen; eine ID kann deshalb zweimal `opti` enthalten.
Die tatsächliche ID steht in den Entitätseinstellungen. Bestehende IDs werden
beim Upgrade nicht umbenannt. Der voreingestellte Anzeigename der Morgenprognose
lautet nun **PV-Prognose morgen**; selbst vergebene Namen bleiben erhalten.

Die Morgenprognose ist keine zusätzliche, bereits gemischte Restprognose. Die
Strategie berücksichtigt ihr P10-Attribut und den Optimismus an den jeweiligen
Berechnungsstellen. Deaktivierte Anzeigeentitäten verhindern diese interne
Berechnung nicht.

Vor dem Entfernen alter Mapping-Sensoren erst die Quellen in HACS umstellen
und gültige Werte prüfen. Anschließend auch Dashboards, andere Automationen und
die noch verwendete Legacy-Steuerung auf Verweise prüfen. Erst nicht mehr
benötigte Mapping-Sensoren entfernen.

### Unveränderte externe Messwerte und Ausfälle

Unter **Anlage und Messwerte** legt **Altersgrenze für externe Messwerte** fest,
wie lange gemappte Leistungen, die separate Wärmepumpen-Leistung im Bedarfsprofil
und die Ruhe-Zellspreizung ohne neue Meldung verwendet werden. Standard
bleibt 900 Sekunden. Maßgeblich ist `last_reported`, nicht die letzte Wertänderung.
[HA aktualisiert diesen Zeitstempel bei jeder Meldung](https://developers.home-assistant.io/blog/2024/03/20/state_reported_timestamp/),
auch wenn der Zahlenwert gleich bleibt. Eine ereignisbasierte Integration muss
aber nicht regelmäßig melden. Eine alte Meldung beweist daher keinen Geräteausfall.

**0** wählt ausdrücklich die Verfügbarkeit der HA-Quelle statt einer zusätzlichen
Altersgrenze. Das gilt für gemappten Hausverbrauch, PV-/AC-Leistung, weitere
Wechselrichter, Ausschlusslasten, die Wärmepumpen-Leistung im Bedarfsprofil und
die Ruhe-Zellspreizung, auch bei positiven Werten. Fehlende,
`unknown`/`unavailable`, unplausible Zeitstempel, ungültige Einheiten und Werte
bleiben Fehler. Native Geräteabfragen, Huawei-Batterieeingänge, Preise, PV-Prognosen und
Temperaturquellen der Bedarfsprognose behalten ihre eigenen Prüfungen.
Huawei-Batterieeingänge behalten bei 0 die bisherige 900-Sekunden-Grenze.

Ein verfügbarer Ruhe-Zellspreizungswert wird mit 0 als zuletzt gültige
Ruhemessung verwendet. Auch ein alter hoher Wert kann dadurch Balancing
vorziehen. Intervall, Spreizungsschwelle, Mindestabstand zum letzten Vollzyklus
und die separate Netzladefreigabe bleiben wirksam. Das ist keine
Live-Zellmessung und kein Ersatz für native Batterieschutzfunktionen.

**Änderung gegenüber Beta 7:** Eine bereits auf 0 gesetzte Altersgrenze gilt
nun auch für Ruhe-Zellspreizung und Wärmepumpen-Leistung im Bedarfsprofil.
Wer diese Quellen weiterhin nach Alter verwerfen möchte, muss eine positive
Altersgrenze wählen. Es werden keine Sensor-Zeitstempel künstlich erneuert.

Nur 0 wählen, wenn die Quellintegration Ausfälle zuverlässig als `unavailable`
meldet. Bei selbst gebauten [Template-Sensoren](https://www.home-assistant.io/integrations/template/#availability)
muss deren `availability` die tatsächliche Quelle berücksichtigen. Ein Template,
das bei fehlenden Daten per `float(0)` weiter Null liefert oder immer verfügbar
bleibt, ist dafür ungeeignet. Ein Zeittrigger, der lediglich denselben alten Wert
neu veröffentlicht, ist ebenfalls kein Nachweis aktueller Gerätedaten.

### Altersgrenze für Prognosen

Unter **Erweitert** legt **Maximales Alter von Prognosen (Sekunden)** fest,
wie alt eine zugeordnete PV-Prognose sein darf. Diese eine Grenze gilt für
die Tagesprognosen heute/morgen, die Solcast-Intervalle des Bedarfsprofils,
den Negativpreis-Schattenvergleich, die Clipping-Abschätzung und den
Horizont-Planer; feste 6- oder 12-Stunden-Prüfungen gibt es nicht mehr.
Gemessen wird überall ab der letzten Meldung der Entität (`last_reported`,
ersatzweise `last_updated`): Eine unverändert neu abgerufene Prognose gilt
damit als frisch, auch wenn HA `last_updated` nicht weiterschiebt.
Standard für neue Einträge ist 43200 Sekunden (12 Stunden), weil der
kostenlose Solcast-Tarif nur vier Abrufe pro Tag erlaubt und eine Prognose
daher bis zum nächsten Abruf fast zwölf Stunden alt sein kann (#103).

**Letzter Prognoseabruf (optional, #264):** Manche Integrationen schreiben ihre
Prognosesensoren auch ohne neuen Abruf neu, etwa Solcast beim Datumswechsel aus
dem zwischengespeicherten Abruf. Dann wirkt eine Prognose frisch, obwohl der
letzte Abruf fehlgeschlagen ist. Unter **PV-Prognose** lässt sich deshalb ein
Zeitstempel des letzten erfolgreichen Abrufs zuordnen, bei Solcast der Sensor
„Zeitpunkt letzter API-Abruf“ (englisch „API Last Polled“, z. B.
`sensor.solcast_pv_forecast_api_last_polled`), alternativ ein `input_datetime`
mit Datum und Uhrzeit. Ist er gesetzt, gelten alle zugeordneten Prognosen
(heute, morgen, verbleibend sowie die Solcast-Quellen des Bedarfsprofils)
höchstens so frisch wie dieser Abruf. Fehlt der Zeitstempel oder ist er
ungültig, gelten sie als veraltet (fail closed), ebenso bei einem Zeitstempel
mehr als 60 Sekunden in der Zukunft. Wird der Zeitstempel während eines
Schreibbefehls ungültig oder zu alt, verwirft Opti einen ladenden Befehl (Pause
und „nur Entladen“ bleiben). Ohne Zuordnung bleibt alles wie bisher.

**Upgrade:** Ein bestehender Eintrag behält seinen gespeicherten Wert, in der
Regel die bisherigen 21600 Sekunden. Wer die neue Vorgabe möchte, setzt den
Wert unter **Erweitert** selbst auf 43200. Nur Einträge ohne gespeicherten
Wert nutzen automatisch den neuen Standard.

Bestehende Einstellungen ändern sich beim Update nicht. Eine Änderung dieser
Gültigkeitsregel beginnt ein neues Verbrauchsprofil. Die gezielte Beta-6-Ausnahme
für alte Nullwerte von Ausschlusslasten bleibt verfügbar; bei 0 ist sie nicht
zusätzlich nötig. Vor einem Downgrade auf Beta 6 wieder eine positive Altersgrenze
setzen: Dort bedeutet 0 noch nicht „HA-Verfügbarkeit“ und führt zur Ablehnung
älterer Messwerte.

**Upgrade:** Einstellungen werden erhalten. Ein einzelner ungültiger gespeicherter
Wert setzt nur diesen Wert bzw. ein widersprüchliches Grenzpaar zurück und sperrt
Schreibzugriffe mit einer Diagnose. Schreibfreigaben sind nun an Verbindung und
Seriennummer gebunden. Eine alte gespeicherte Freigabe ohne Gerätebindung muss
nach dem Upgrade einmal bewusst neu aktiviert werden; Shadow bleibt immer lesend.
Bei Gerätewechsel wird die Bestätigung für die alleinige Steuerung zurückgesetzt.
Der Referenz-Ladepreis neuer Einträge startet wie die ursprüngliche Strategie mit
`-1 EUR/kWh` (noch keine Referenz), statt wie bisher mit `0`; gespeicherte Werte
werden nicht geändert.

### Wirtschaftlichkeitsvergleich (Arbitrage-Annahmen)

Unter **Optionale Funktionen → Wirtschaftlichkeitsvergleich** eingetragene
Wirkungsgrade, Akkukosten, Zyklen und Marge betreffen nicht mehr nur die Anzeige: Sie
bilden das gemeinsame Akkumodell (`sensor.opti_battery_model`), mit dem auch
Bedarfsprognose, Schattenvergleiche, Horizont-Planer und die Peak-Reserve rechnen.
Ohne diese Angaben gelten 90 % je Richtung und 3 ct/kWh Zykluskosten. Einzelheiten
stehen unter „Akkumodell“ in [Prognose und Auto](forecast-and-ev.md#akkumodell).
Wirkungsgrade, Zykluskosten und Marge steuern außerdem das Peak-Vorladen aus dem
Netz, auch wenn „Restwert als automatischen Entladeschutz verwenden“ aus ist.
Ungültige Angaben sperren das Peak-Vorladen, bis sie korrigiert sind.

### Peak-Rangfolge steuernd (experimentell)

Unter **Optionale Funktionen → Peak-Rangfolge (experimentell)** steht ein Schalter
„Entladen in teuren Stunden für noch teurere zurückhalten“, Standard aus. Ist er
an, hält die Peak-Leiter L1/L2 den Akku in einer teuren Stunde zurück, wenn der
nutzbare Inhalt nach dem Schattenvergleich Peak-Rangfolge nur für noch teurere
Stunden bis zum nächsten Nachladen aus PV reicht: `Akku nur Laden` statt
`Akku Dynamisch`, `Akku Pause` statt `Akku nur Entladen`. Nur ein eindeutiges
Ergebnis „Halten“ wirkt; manuelle Modi und Schutzfunktionen haben Vorrang. Eine
Änderung lädt die Integration nicht neu. Einzelheiten stehen unter „Optional
steuernd: Peak-Rangfolge hält die Entladung“ in
[Prognose und Auto](forecast-and-ev.md#optional-steuernd-peak-rangfolge-hält-die-entladung).

### Ehrgeiziges Vorladen (experimentell, eigenes Risiko)

Unter **Optionale Funktionen → Ehrgeiziges Vorladen (experimentell)** steht ein
Schalter „Nachts für den ganzen kommenden Tag laden“, Standard aus. Er lässt sich
nur zusammen mit dem Haken „Ich nutze diese experimentelle Funktion auf eigenes
Risiko“ speichern (#222). Ohne die Option lädt das Peak-Vorladen nachts nur für
die Preisspitzen bis wenige Stunden nach Sonnenaufgang und nur so weit, wie die
PV vor der Spitze nicht reicht.

Mit der Option rechnet Opti zwischen Sonnenuntergang und Sonnenaufgang in jedem
Zyklus den kommenden Tag durch, bis zum nächsten Sonnenaufgang oder zum Ende der
bekannten Preise:

- stündliche PV-Prognose (P10, wahlweise Median) minus erwartete Hauslast aus dem
  Lastprofil (sonst „Opti Peak-Verbrauch“),
- die Ladeleistung, die die Strategie je Ladestand vorgibt (Prognose-Stufen,
  Temperatur, Ladekurve, maximale Ladestärke), die maximale Entladestärke,
  MinSOC und maxSoC, Wirkungsgrade, Verschleiß und Marge aus dem Akkumodell,
  Einspeisevergütung,
- ein **Mindestgewinn** je kWh aus dem Netz (Standard 2 ct).

Verglichen werden alle Ladeziele in 1-%-Schritten mit allen Fenstern aus den
günstigsten Nachtslots, die vor Sonnenaufgang enden. Im gewählten Fenster lädt der Akku bis zum Ziel
(`Akku Netzladen`) und hält die Ladung danach (`Akku nur Laden` ohne
Mindestladeleistung, also ohne Netzbezug), statt die
günstige Nachtlast zu decken. Geladen wird also nur, was sich nach Verlusten,
Verschleiß und Mindestgewinn gegen die Tagespreise lohnt; was der Akku am Tag
ohnehin aus PV nachladen würde, wird nicht aus dem Netz geholt. Ein Start erst
3 % unter dem Ziel und ein kleiner Preisabstand für ein laufendes Fenster
verhindern Flattern.

**Voraussetzung PV-Zeitverlauf:** Die Option braucht die PV-Prognose als
Zeitverlauf, nicht nur als Tages-kWh. Gelesen werden die unter Quellen
eingetragenen Prognosesensoren für heute und morgen, ersatzweise die
PV-Quellen der Bedarfsprognose, jeweils mit dem Attribut `detailedForecast`
(halbstündlich) oder `detailedHourly` und den Werten `pv_estimate10`
beziehungsweise `pv_estimate`, wie sie die Solcast-Integration liefert. Die
Prognose darf nicht älter sein als „Maximales Prognosealter“, muss die
aktuelle Stunde abdecken und mit dem gewählten Quantil alle Stunden vom nächsten
Sonnenaufgang bis Sonnenuntergang enthalten. Fehlt der Zeitverlauf beim Einschalten, warnt der
Dialog einmal; erneutes Absenden speichert trotzdem. Ohne Zeitverlauf zeigt die
Diagnose `pv_forecast_missing` mit dem Grund in `detail`:

| `detail` | Bedeutung |
| --- | --- |
| `not_configured` | Keine Prognosesensoren für heute/morgen eingetragen |
| `source_unavailable` | Sensoren fehlen oder sind `unknown`/`unavailable` |
| `no_detailed_forecast` | Sensoren liefern nur Tageswerte, kein `detailedForecast`/`detailedHourly` |
| `stale` | Prognose zu alt (`forecast_max_age`) oder ohne die aktuelle Stunde |
| `invalid` | Zeitverlauf unlesbar, widersprüchlich oder kein Zeilen-Array |
| `quantile_missing` | Zeitverlauf ohne das gewählte Quantil (`pv_estimate10` für P10, `pv_estimate` für Median) |
| `daylight_gap` | Das gewählte Quantil deckt den nächsten Tag nicht lückenlos ab; die erste Lücke steht in `at`, falls der Plan sie gefunden hat |

Deckt die erste Quelle den nächsten Tag nicht ab, etwa weil nur der Sensor für
heute eingetragen ist, nutzt Opti die PV-Quellen der Bedarfsprognose, sofern
diese den Tag abdecken.

Voraussetzungen und Vorrang: „Reserveplanung mit Netzladen erlauben“ muss an sein. Die Option
ersetzt nur haltende oder entladende Entscheidungen ohne Schutzgrund
(Standard, über/unter Ziel, Peak L3/L4, Reserven, MinSOC). Manuelle Modi,
Schutzfunktionen, Balancing, E-Auto-Sperren und alle Ladeentscheidungen haben
Vorrang. Fehlen Preise lückenlos bis Sonnenuntergang, die PV-Prognose bis Sonnenuntergang
oder Akkudaten, plant sie nichts und die Strategie entscheidet wie ohne Option.
Ein geplantes Fenster hält über die Standby-Reserve auch einen STP SE wach.

Risiko: Prognosen können danebenliegen. Dann wird nachts aus dem Netz geladen
und der PV-Überschuss am Tag trotzdem eingespeist, oder der Netzstrom kostet
mehr, als er spart. Den Plan zeigt die Diagnose unter `ambitious_precharge`
(Status, Aktion, Ziel-SoC, Ladepreis, erwartete Netz- und Einspeisemenge,
erwartete Ersparnis). Eine Änderung lädt die Integration nicht neu.

### Preisabstand für Netzladen

**Preisabstand für Netzladen** (`opti_netzlade_spread_ct`, Standard 10 ct/kWh) ist
die Mindestdifferenz zwischen Ladepreis und Peak-Durchschnitt fürs Peak-Vorladen.
Er gilt zusätzlich zur wirtschaftlichen Schwelle aus dem Akkumodell; vorgeladen wird
nur, wenn beide erfüllt sind. Die Bedingung steht unter „Schreibender Betrieb“ in
[Betrieb](operation.md).

### Referenz-Ladepreis und Mindestgewinn beim Entladen

**Referenz-Ladepreis** und **Mindestgewinn beim Entladen** (Tarif) sind reine
Anzeigewerte ohne Steuerwirkung. Die Strategie schreibt den Referenz-Ladepreis
nach einem Netzladen auf den aktuellen Strompreis; beide Werte speisen nur den
Sensor `sensor.opti_mindestentladepreis_ct_kwh` (Referenz plus Aufschlag in
ct/kWh). Kein Zweig der Strategieleiter liest diesen Sensor; die Entladung
entscheiden Preisniveau, Peak-Leiter und Reserven. Die Option bleibt für
Dashboards und eigene Automationen erhalten.
