# Änderungsprotokoll

Änderungen an Opti Akku, angelehnt an Keep a Changelog, mit den neuesten Versionen zuerst.
Die veröffentlichten Versionen bleiben Beta; automatisierte Tests ersetzen keine
Geräte-, Ausfall- oder Langzeitabnahme. Voraussetzung ist Home Assistant ab 2026.9.1.
Vor Updates ein HA-Backup erstellen und Opti-Schreibzugriffe ausschalten; nach dem
Neustart Quellen und Gerätestatus prüfen, bevor Schreibzugriffe wieder freigegeben werden.

## [Unreleased]

### Behoben

- **SMA: Pause wird nach einem Verbindungsausfall nachgeholt.** War der
  Wechselrichter beim Ausschalten der Schreibfreigabe oder beim Entladen der
  Integration nicht erreichbar, oder schlug die Pause fehl, konnte der letzte
  Lade- oder Entladebefehl unbemerkt weiterwirken. Opti Akku merkt sich die
  offene Pause jetzt auch über einen Neustart, meldet sie nach dem Ausschalten
  sofort und holt sie nach, sobald der Wechselrichter wieder schreibbereit ist.
  Bei Fehlern folgt der nächste Versuch frühestens nach zwei Minuten oder nach
  einem Neuladen. Vor dem Schreiben prüft Opti Akku die Seriennummer erneut,
  damit die Pause kein anderes Gerät trifft. Der
  Diagnosesensor heißt jetzt „Ausstehende Pause“ statt „Ausstehende
  Huawei-Pause“; bestehende Entitäts-IDs bleiben gleich.
- **Gelerntes Verbrauchsprofil bleibt nach einem Neustart erhalten.** Eine
  Rundungsabweichung in der doppelten Stunde der Zeitumstellung konnte dazu
  führen, dass Opti Akku das gesamte gelernte Profil verwarf. Dasselbe betraf
  die Quellenbeobachtung bei jedem vollständig gefüllten 5-Minuten-Abschnitt.
- **Schreibfreigabe wirkt erst nach dem Speichern.** Beim Einschalten speichert
  Opti Akku zuerst die später fällige Pause, dann darf der erste Befehl
  gesendet werden. Schlägt das Speichern fehl, etwa bei vollem Datenträger,
  bleibt die Freigabe aus und Opti Akku nennt den Grund. Auch das Ausschalten
  wird nachgewiesen gespeichert, sonst wäre die Freigabe nach einem Neustart
  wieder an; bis dahin erscheint eine Meldung. Beim Entladen
  wartet die Integration außerdem eine noch laufende Abschaltpause ab, bevor sie
  das Gerät freigibt.
- **SMA ohne gespeicherte Seriennummer: keine Steuerung eines Ersatzgeräts.**
  Antwortet bei aktiver Freigabe ein anderer Wechselrichter, stoppt Opti Akku
  und meldet die geänderte Geräteidentität. Erst nach Aus- und erneutem
  Einschalten der Schreibfreigabe wird das neue Gerät gesteuert.
- **Erhaltungsladung vor geplantem Netzladen, wenn der Akku unter die Standby-Reserve sinkt (#291).**
  Die Standby-Reserve galt bei MinSOC ab Höhe der Reserve als erfüllt und sperrte sonst
  nur das Entladen. Durch den Eigenverbrauch sank ein Akku trotz MinSOC 10 % von
  9 auf 0 %, und das Netzladen begann 31 Minuten zu spät. Liegt der Ladestand
  nachts vor geplantem Netzladen unter der Reserve, lädt Opti jetzt kurz aus dem
  Netz bis 2 % darüber, höchstens bis maxsoc (Entscheidung `standby_charge`, nur SMA). In teuren Slots und
  während einer E-Auto-Schnellladung wartet ihr Start, außer bei höchstens 1 %. Das soll
  den Standby vermeiden, ist aber noch nicht an einer Anlage nachgewiesen. In Nächten ohne
  geplantes Netzladen ändert sich nichts, Reserve 0 schaltet auch das aus. Die
  Diagnose meldet `below_reserve` statt `minsoc_covers`, wenn der Ladestand
  darunter liegt und nicht geladen wird, `charge_waiting`, solange sie wartet.
- **Standby-Reserve kennt das Ladefenster unter der Einspeisevergütung (#287, Punkt 2).**
  Sie meldete den ersten Slot vor Sonnenaufgang unter der Vergütung als geplant,
  auch wenn die Strategie auf einen günstigeren Slot nach Sonnenaufgang wartet.
  Jetzt gilt dieselbe Fensterregel wie in der Strategie. Slots, in denen die
  Strategie wegen des Preisniveaus nicht vorlädt, zählen für die Standby-Reserve
  ebenfalls nicht mehr als geplant. Der Rangschutz ist noch nicht umgestellt.

## [2026.12-beta3] - 2026-12-31

Fehlerkorrekturen nach dem Feature-Freeze. Die Korrekturen für SMA (#294) und
Huawei (#283, #292) sind nur automatisiert getestet, nicht an echter Hardware.

### Geändert

- **SMA: Verhalten unterhalb der Min. Ladeleistung (#294).** Liegt die
  berechnete Ladeleistung unter der eingestellten Min. Ladeleistung, erlaubt SMA
  in „Akku Dynamisch“ und „Akku nur Laden“ jetzt auch diese kleinere positive
  Ladeleistung, statt das Ladefenster zu schließen. 0 W bleibt eine Ladesperre,
  ebenso „Akku Pause“ und „Akku nur Entladen“. Der Hilfetext beschrieb bisher das
  alte Verhalten. Details unter „Behoben“.

### Bekannte Einschränkungen

- **Huawei:** Wird eine Transaktion abgebrochen oder ersetzt, kann ein bereits
  gesendeter, noch unbestätigter Wechsel in den Modus Time-of-Use unbemerkt
  nachwirken. Während der laufenden Transaktion wird er nachverfolgt und bei
  Bedarf wiederholt. Ein manueller Moduswechsel am Wechselrichter kann mit einer
  gerade laufenden Anpassung der Leistungsgrenze kollidieren.

### Behoben

- **SMA lädt auch, wenn die berechnete Ladeleistung unter der Min. Ladeleistung
  liegt.** Bisher schloss der SMA-Adapter dann das Ladefenster ganz. Mit einer
  Min. Ladeleistung über 0 W konnte das Balancing bei hohem Ladestand stehen
  bleiben, und in „Akku Dynamisch“ war das Laden bei einem Wert über 500 W in
  den ersten 330 Sekunden gesperrt. Jetzt entfällt in diesem Fall nur die
  Mindestleistung, die berechnete Leistung bleibt die Obergrenze. Der Standard
  0 W war nicht betroffen. **Geändertes Verhalten:** Der Hilfetext beschrieb die
  Sperre bisher ausdrücklich. Wer kleine Ladeleistungen damit unterbunden hat,
  kann das mit dieser Einstellung nicht mehr.
- **SMA übernimmt eine neue Ladegrenze auch direkt nach der Einschwingzeit
  rechtzeitig.** Endete die 330-Sekunden-Begrenzung zwischen Entscheidung und
  Schreiben, merkte sich Opti Akku den falschen Stand und konnte eine kurz danach
  gesenkte Grenze bis zu 120 Sekunden verspätet schreiben. Jetzt schreibt der
  nächste Zyklus in diesem Fall neu.
- **Huawei schaltet in „nur PV“-Entscheidungen das Netzladen nicht mehr frei (#283).**
  Mit der Option „Netzladen im Eigenverbrauch für zusätzliche AC-Erzeuger
  zulassen“ schaltete die Huawei-Steuerung den Netzladen-Schalter auch dann ein,
  wenn die Strategie nur aus PV-Überschuss laden wollte: Peak-Leiter L1/L2/L3,
  Extrempreis-Halten, Balancing auf PV (Dynamisch und „nur Laden“),
  Balancing-Haltefenster, Rang-Halten, ehrgeiziges Vorladen im Halten, EV-Sperre
  der automatischen Strategie, EV-Vorrang und EV-Vorbereitung. Dasselbe gilt,
  wenn die EV-Sperre die manuellen Modi „nur Entladen“ oder „schnell Entladen“
  in „nur Laden“ umwandelt. Dort bleibt der Schalter jetzt aus. Bei manuell
  gewähltem „Dynamisch“ oder „Automatisch“ setzt die EV-Sperre das Signal nicht. Ob der Wechselrichter mit
  eingeschaltetem Schalter tatsächlich Netzstrom zieht, ist noch nicht an einer
  Anlage geprüft. Ohne die Option (Standard) ändert sich an dieser Auswahl
  nichts, und das Signal selbst ändert bei SMA nichts.
- **Huawei bestätigt das Ausschalten des Netzladens frisch.** Ist ein gesendetes
  Einschalten (auch aus „Netzladen“ oder „schnell Laden“) noch nicht bestätigt,
  sendet Opti beim nächsten Ausschalten den Befehl trotzdem und gibt Ladegrenzen
  erst nach einer danach gemeldeten Rückmeldung frei, auch nach einer
  fehlgeschlagenen Bereinigung. Nach einem Neustart von Opti gilt ein früheres
  Einschalten vorsorglich als ungeklärt. Wird Netzladen im selben Modus gesperrt,
  gehen die Ladegrenzen zuerst auf 0 W. Nur eine Rückmeldung, die nach dem
  abgeschlossenen Ausschaltbefehl kommt, zählt. Wechselt eine Pause den Modus,
  schaltet Opti den Schalter danach frisch aus und meldet nur Erfolg, wenn alle sechs Pausenziele zugleich
  stimmen. Weicht eine bestätigte Grenze während eines Wechsels fremd ab, bricht
  Opti in die Pause ab, statt sie neu zu setzen. Das gilt für alle Huawei-Anlagen.
- **Huawei: Sicherheitspause bleibt nicht mehr aus.** Fehlte ein einzelner
  Pflichtmesswert, zeigte Opti „Akku Pause“ an, schrieb sie aber nicht, auch nicht
  beim Ausschalten der Schreibfreigabe oder beim Entladen der Integration. Die
  Pause geht jetzt raus, solange Gerätebindung und Stellgrößen gültig sind.
  Außerdem konnte eine gesendete, noch unbestätigte Leistungsgrenze eine als
  bestätigt gemeldete Pause überleben, weil HA noch 0 W anzeigte (#292). 0 W wird
  dann erneut gesendet und muss danach neu gemeldet werden. Nicht an einer
  Huawei-Anlage geprüft.
- **Unbekannte Entscheidung in „nur Laden“ lädt nur aus PV.** Verdeckt ein
  Template-Fehler die Entscheidung, gilt in „nur Laden“ wie schon in „Dynamisch“
  keine Mindestladeleistung mehr, damit ein verdecktes Balancing-Haltefenster
  nicht aus dem Netz lädt. Das betrifft auch SMA.
- **Huawei: „Akku schnell Entladen“ wird bei höherer Zellspannungsstufe nicht
  mehr verworfen.** Huawei setzt die Ladegrenze in diesem Modus auf 0 W, eine
  strengere Drosselstufe während des Schreibens bricht ihn deshalb nicht mehr ab
  (Rest aus #282). Bei SMA bleibt es beim Abbruch, weil der Einstieg ein
  Ladefenster schreibt.
- **Kein Laden über Max-SoC durch Halten oder Entladeschutz.** Der optionale
  Entladeschutz nach Restwert, das Halten des ehrgeizigen Vorladens und der
  MinSOC-/Zellspannungs-Schutz setzten „Akku nur Laden“ auch ab `maxsoc`. Der
  Akku konnte so bei PV-Überschuss über `maxsoc` laden. Jetzt folgt dort eine
  Pause. Fälliges PV-Balancing und das Balancing-Haltefenster dürfen weiterhin
  über `maxsoc` laden.
- **Manuelles Entladen bleibt bei fehlenden EV-Daten gesperrt.** War die
  Strategie eingeschaltet und ein manueller Entlademodus gewählt, griff die
  vorsorgliche EV-Entladesperre nicht, wenn Modus, Ladestatus oder Smart Cost
  eines Ladepunkts ausfielen. Sie gilt jetzt wie dokumentiert und löst sich nach
  fünf Minuten mit gültigen Daten ohne Schnellladung. Die Automatik ist unverändert.
- **Winter-Tor lädt an sonnigen Wintertagen nicht mehr bis maxsoc vor (#289).**
  Der lange Nachthorizont im Winter (#257) gilt nur noch bis Sonnentag-Score 2.
  Ab Score 3 gelten auch im Winter die normalen Score-Regeln, dieselbe Grenze
  wie im Tageszweig. Fällt der Tagesscore nach Sonnenaufgang unter 3, berücksichtigt
  die Peak-Reserve wieder die Abendspitze desselben Tages (bewusster
  Zielkonflikt mit #257). Am 08.12. lud Opti
  nachts bis 95 % aus dem Netz, tagsüber gingen 3,6 kWh PV ins Netz.
  `binary_sensor.opti_peak_horizont_lang` nennt im Grund die Grenze.

- **Mini-Spitze beendet das Peak-Ladefenster nicht mehr (#276).** Eine Spitze
  schließt das Vorladefenster nur noch, wenn sich Vorladen für sie gegen das bis
  dahin erreichbare Tief lohnt. Am 02.12. lud Opti um 20:45 zu 52,2 ct, weil eine
  knappe 21-Uhr-Spitze (54,6 ct) das Fenster beendete; das Nachttief um 03:00
  (44,2 ct) blieb unsichtbar. Gilt auch für Laden bei negativen Preisen. Der
  Rangschutz rechnet sein mögliches Nachladen nach derselben Regel, ebenso die
  SMA-Standby-Reserve beim Prüfen, ob vor Sonnenaufgang nachgeladen werden kann.

### Hinzugefügt

- **Letzter Prognoseabruf als optionale Quelle (#264).** Unter **PV-Prognose**
  lässt sich ein Zeitstempel des letzten erfolgreichen Abrufs zuordnen (etwa
  Solcast „Zeitpunkt letzter API-Abruf“). Dann gelten Prognosen höchstens so frisch
  wie dieser Abruf, auch wenn die Integration ihre Sensoren aus einem älteren Abruf
  neu schreibt. Fehlt der Zeitstempel, ist er ungültig oder liegt er mehr als 60 s in der Zukunft,
  gelten sie als veraltet, und ein laufender Ladebefehl wird verworfen. Ohne
  Zuordnung bleibt die Altersberechnung unverändert. Wechselt während des
  Schreibens die verwendete Prognosequelle, wird der Ladebefehl auch dann
  verworfen.
- **Schattenwert Nachladetal (#276).** Neue Attribute an der Peak-Reserve
  (`nachlade_tal_*`, `tal_entladen_schatten`) zeigen, ob vor der nächsten
  teureren Spitze ein Nachladetal kommt, das zum Wiederauffüllen der
  Peak-Reserve reicht, und ob sich Entladen statt Halten voraussichtlich lohnt
  (Modellabschätzung). Sie steuern nichts.

## [2026.12-beta2] - 2026-12-06

### Hinzugefügt

- **Ladeleistung nach höchster Zellspannung drosseln.** Neue optionale Quelle
  „Höchste Zellspannung“ und Einstellung `input_number.opti_zellspannung_drossel_v`
  (Standard 3,45 V). Ab der Schwelle begrenzt Opti Akku die Ladeleistung in jedem
  Modus auf 10 %, ab +50 mV auf 5 % und ab +100 mV auf 2 % der Kapazität pro
  Stunde, bis der Akku wieder 2 Prozentpunkte entladen hat. Anlass: Beim
  Peak-Vorladen mit 2,6 kW erreichte die höchste Zelle schon bei 79 % SoC
  3,645 V und das BMS meldete Überspannung. Ist die Quelle eingetragen, aber
  ausgefallen, gilt ab 60 % SoC die strengste Stufe. Ohne Quelle ändert sich nichts.
  Eine erreichte Stufe übersteht einen Neustart, und ein unplausibler Wert
  (etwa eine Packspannung) erscheint als Quellenfehler.

### Behoben

- **Fälliges Balancing hält nicht mehr gegen die Preisspitze (#277).** Ist der
  Balancing-Watchdog auf PV-Vollladung, gibt die Peak-Leiter (L1/L2) PV-Laden
  jetzt bis zum Abschluss-SoC frei statt nur bis `maxsoc`. Bisher deckelte sie den
  Akku darunter, speiste den Überschuss ein, und der Zyklus blieb Tag für Tag
  überfällig. In EXPENSIVE- und VERY_EXPENSIVE-Slots hält der Watchdog den Akku
  außerdem nicht mehr in „nur Laden“: Er schaltet auf „Akku Dynamisch“, lädt PV
  weiter bis zum Abschluss und entlädt bei Defizit, ohne Mindestladen aus dem
  Netz. Läuft schon die Done-SoC-Bestätigung, greift eine EV-Sperre, die
  Extrempreis-Reserve oder liegt der SoC in der Peak-Reserve, bleibt es bei
  „nur Laden“. Während der Bestätigung überlässt die Peak-Leiter den Akku dem
  Watchdog, damit Entladen den Abschluss nicht abbricht.

## [2026.12-beta1] - 2026-12-05

### Hinzugefügt

- **Preise aus der EPEX-Spot-Integration.** Die Preisquelle „Entitäten“ liest jetzt
  auch das `data`-Attribut der HACS-Integration EPEX Spot (Einträge mit
  `start_time`, `end_time`, `price_per_kwh`). Damit lassen sich Börsenpreise
  etwa aus Energy-Charts, SMARD oder aWATTar ohne Template-Helfer nutzen.
  Aufschlag und MwSt werden in EPEX Spot eingestellt. Heute und morgen werden
  wie bisher streng auf lückenlose Tage geprüft; ältere und spätere Tage im
  Attribut werden ignoriert.

### Behoben

- **Ehrgeiziges Vorladen: Plan und Aktion stimmen überein (#264).** Die Planung
  rechnet jetzt mit demselben Startband wie die Aktion: Ein Ziel knapp über dem
  aktuellen SoC plant sie nicht mehr ein, wenn die Aktion dort ohnehin hält.
  Ein laufendes Laden, das ein Preisband-Slot fortsetzt, geht mit Energie und
  Preis in die Rechnung ein. Energie unter MinSOC wird mitgezählt, und die
  Ladekennlinie gilt auch innerhalb eines Preisslots.
- **Huawei: „Akku nur Laden“ folgt der berechneten Ladeleistung.** Wie bei SMA
  begrenzt jetzt auch bei Huawei die Ladeleistung der Strategie das Laden in
  „Akku nur Laden“, etwa die Temperaturdrossel oder die 200 W im
  Balancing-Haltefenster. Bisher lud Huawei dort mit der Maximalleistung.
- **Ehrgeiziges Vorladen: zwei Steuerfehler aus #264.** Hält der Plan einen Akku,
  der schon auf „Akku nur Laden“ steht, übernimmt er jetzt die Entscheidung, damit
  eine konfigurierte Mindestladeleistung keinen Netzstrom zieht (außer bei
  aktivem MinSOC-Schutz). Ein reiner Halteplan ohne Netzenergie hält den SMA-Wechselrichter
  nicht mehr über die Standby-Reserve wach.
- **Balancing-Watchdog hält an dunklen Tagen nicht mehr den ganzen Tag „nur Laden“.**
  Die PV-Vollladung fürs Balancing sperrte bisher an jedem fälligen Tag von
  Sonnenaufgang bis Sonnenuntergang das Entladen, auch wenn die Prognose den
  Vollstand nie erreichbar machte. Der Akku stand still, das Haus bezog Netzstrom. Jetzt
  gilt ein Forecast-Gate: „pv“ nur, wenn der prognostizierte PV-Überschuss bis
  Sonnenuntergang die Energie bis 100 % deckt (ein heute per Prognose
  geöffnetes Tor hält bis 80 %, gegen Flattern). Läuft die Done-SoC-Bestätigung
  schon, hält der Watchdog bis zum Abschluss; danach bleibt er bis zum Ende des
  Haltetags aus, auch für Netzladen.
  Sonst wartet der Watchdog auf einen PV-Tag oder nutzt mit
  `opti_balancing_netzladen` auch tagsüber ein Netzfenster. Ohne konfigurierte
  Tagesprognose bleibt das bisherige Verhalten. Fällt eine konfigurierte Prognose
  aus oder fehlt der Sonnenuntergang, bleibt das Tor zu; ein heute schon
  geöffnetes Tor hält weiter. Ab Intervall plus Karenz Tagen gilt der Zyklus als
  überfällig und hält wieder ohne Tor, damit dunkle Wochen das Balancing nicht
  unbegrenzt aufschieben. Neues Attribut `pv_gate`.
- **Wintermodus hält teure Stunden nicht mehr an der Peak-Leiter vorbei (#222).**
  Bei schwacher PV-Prognose für heute und morgen sperrte „SOC<80 Wintermodus“
  das Entladen auch in teuren Stunden, sobald der SoC unter der Reserve für die
  sehr teuren Stunden lag. Die Prüfung der Peak-Leiter, ob diese späteren
  Stunden um mindestens den Halte-Abstand teurer sind, entfiel dabei. Bei aktiver
  Peak-Reserve hält der Wintermodus teure Stunden jetzt nur noch, wenn der
  Halte-Abstand erreicht ist, die Extrempreis-Reserve hält oder der aktuelle
  Preis fehlt. Sonst entscheiden die folgenden Zweige wie ohne Wintermodus.
  Ohne aktive Peak-Reserve und in normalen und günstigeren Stunden ändert sich
  nichts.

## [2026.11-beta11] - 2026-11-28

### Behoben

- **PV-Vorbereitung fürs Auto lässt den Hausakku weiter aus PV-Überschuss laden.**
  Lädt das Auto oder ist sein Ladesignal unbekannt, wechselt „Akku Dynamisch“
  auf „Akku nur Laden“ mit 0 W Mindestladeleistung. So kann der Hausakku
  weiter Solarstrom aufnehmen, ohne ins Auto zu entladen. Entlademodi,
  „Akku Automatisch“ und die Extrempreisreserve führen weiterhin zur Pause.
- **Peak-Horizont im Winter (#257).** Fällt der nächste Sonnenaufgang in die
  Monate November bis Februar, plant die Peak-Reserve nachts immer über 36
  Stunden. Bisher endete der Horizont bei gutem Sonnentag-Score schon 3 Stunden
  nach Sonnenaufgang, obwohl die PV im Winter den Akku bis zur Abendspitze
  nicht verlässlich nachlädt. Wirtschaftlichkeitsprüfung und PV-Abzug vor der
  Spitze (#155) gelten unverändert. `binary_sensor.opti_peak_horizont_lang`
  zeigt den Grund „Winter-Tor“.
- **Ehrgeiziges Vorladen nennt den fehlenden PV-Zeitverlauf (#262).** Ohne
  Solcast-`detailedForecast` plante die Option nie, die Diagnose zeigte nur
  `pv_forecast_missing`. Jetzt steht der Grund in `detail` (nicht eingetragen,
  nicht verfügbar, nur Tageswerte, zu alt, unlesbar, Lücke am Tag). Beim
  Einschalten ohne Zeitverlauf warnt der Dialog einmal. Die Doku nennt die
  Voraussetzung ausdrücklich. Eine Quelle gilt nur, wenn das gewählte Quantil
  den nächsten Tag lückenlos abdeckt; sonst greifen die PV-Quellen der
  Bedarfsprognose.
- **Ehrgeiziges Vorladen: Sicherheitskorrekturen aus dem Codex-Review (#263).**
  Netzladen wird nur angefordert, wenn der aktuelle Strompreis zum Slot der
  Preisreihe passt (Abstand höchstens 0,5 ct), und der Schreibschutz verwirft
  den Befehl, wenn sich der aktuelle Preis vor dem Schreiben ändert. Eine
  Entlade- oder Ladegrenze von 0 W heißt jetzt „keine Leistung“ statt
  „unbekannt, halbe Kapazität“. Ein Preisslot, der vor Sonnenaufgang beginnt
  und in den Tag reicht, braucht ebenfalls einen PV-Wert. Weitere Befunde
  stehen in #264.

### Tests

- **SOC<15 Notfall bei sehr teurem Preis (#256).** Ein Regressionstest hält
  fest, dass die Halte-Regel in der Preisstufe VERY_EXPENSIVE den Rest bewusst
  freigibt. Die harte Untergrenze bleibt der minimale Ladestand.

## [2026.11-beta10] - 2026-11-26

### Neu

- **Entscheidungsverlauf in der Diagnose (#222).** Die Diagnosedatei enthält
  jetzt die Entscheidungen der letzten 24 Stunden als Abschnitte (Modus,
  angeforderter Modus, Regel, Grund, Ladestand und Preis am Anfang und Ende,
  manueller Modus, Verbindungs- und Quellenstatus, fehlgeschlagene
  Schreibvorgänge) sowie Zähler, Vorfälle und Peak-Zeiträume aus dem
  Betriebsbericht. Ein Bericht über eine Nacht
  lässt sich damit aus einer einzigen Datei nachvollziehen. Der Verlauf
  übersteht Neustarts, ist auf 200 Abschnitte von höchstens einer Stunde
  begrenzt und maskiert Entitäts-IDs und IP-Adressen. Der Entscheidungsgrund
  kann die Zahlen der Regel enthalten (z. B. Exportleistung, Zellspannung).
- **Ehrgeiziges Vorladen (experimentell, auf eigenes Risiko, #222).** Neue
  Option unter *Optionale Funktionen*: Nachts plant Opti den ganzen kommenden
  Tag aus PV-Prognose (P10 oder Median), Lastprofil, Preisen und Akkumodell und
  lädt in den günstigsten Nachtslots so weit, wie es sich nach Verlusten,
  Verschleiß und einem Mindestgewinn lohnt. Danach hält es die Ladung bis zum
  Tag. Nur mit Pflicht-Haken „auf eigenes Risiko“ und freigegebenem
  Netzladen; Schutzfunktionen, Balancing, E-Auto-Sperren und manuelle Modi
  haben Vorrang, bei fehlenden Daten plant es nichts. Plan und Ersparnis stehen
  in der Diagnose. Details unter
  [Konfiguration](docs/configuration.md#ehrgeiziges-vorladen-experimentell-eigenes-risiko).

### Geändert

- **Verlust und Rückkehr des Wechselrichters stehen im Log.** Ist der
  Wechselrichter nicht mehr erreichbar oder liefert keinen gültigen Status,
  schreibt Opti Akku einmal eine Info-Meldung mit dem Grund ins
  Home-Assistant-Log, und eine weitere, sobald er wieder antwortet. Bisher
  standen solche Lesefehler nur im Debug-Log. Der nächtliche Standby des
  STP SE zählt nicht als Verlust, solange der Status lesbar bleibt.
- **Sunny Boy Storage: Schreibtest-Plan nach Stufe A angepasst (#170).** Am
  SBS 5.0 brachte 41259=1438 den Akku nach einer Pause nicht in den
  Normalbetrieb zurück. Die vollständige V2a-Folge mit 40236=2424 (Fenster
  wiederhergestellt, dann 802, 40149=0, 803) dagegen sofort. Der
  [Schreibtest-Plan](docs/sbs-schreibtest.md) nutzt am SBS deshalb für jede
  BMS-Betriebsart 40236 und V2a als Rückweg; 803 allein beendet eine
  BMS-Sperre nicht. V3b/V4b schalten aus dem Normalbetrieb nur die Betriebsart um, ohne die Leistungsfenster zu ändern. Nur Dokumentation; das SBS-Profil
  liest weiterhin nur.

### Behoben

- **Huawei-Verbindung im Optionsmenü zeigt verständliche Fehler (#232).**
  Unter *Konfigurieren → Erweitert und Diagnose → Verbindung* erschien bei
  einem Huawei-Eintrag der rohe Fehlerschlüssel, wenn das Gerät nicht
  verfügbar war oder die Messwerte nicht passten. Das Huawei-Formular hat
  jetzt einen eigenen Schritt mit eigenen Texten und beiden Fehlermeldungen.
  SMA-Einträge sind nicht betroffen.

## [2026.11-beta9] - 2026-11-14

### Geändert

- **Alle Diagnose-Entitäten haben übersetzte Namen.** Rund 60 Diagnose-Sensoren
  und Binärsensoren der Strategie hießen bisher nach internen Schlüsseln wie
  „Opti Ueberschuss Veto Aktiv“. Sie haben jetzt deutsche und englische Namen
  in der Sprache von Home Assistant. Bestehende Entity-IDs bleiben erhalten;
  bei einer neuen Einrichtung bildet HA die IDs wie üblich aus dem übersetzten
  Namen (bei deutscher HA-Sprache aus dem deutschen).
- **Entfernen räumt die privaten Speicher des Eintrags auf.** Einstellungen und
  Prognoseverlauf eines gelöschten Eintrags bleiben nicht mehr unter `.storage`
  liegen. Ein noch ausstehendes Speichern des Verlaufs wird beim Entladen
  vorgezogen, damit die Datei danach nicht neu entsteht. Shadow- und
  Vergleichsaufzeichnungen bleiben erhalten; das README beschreibt unter
  „Entfernen“, wie man sie löscht.
- **Parallele Entitätsaktionen begrenzt.** Schreibende Plattformen (Number,
  Select, Switch) führen Aktionen nacheinander aus (`PARALLEL_UPDATES = 1`).
- **`quality_scale.yaml`** dokumentiert den Stand der Home-Assistant-Qualitätsregeln.
- **Fehlermeldungen sind übersetzt.** Rund 45 Fehlermeldungen aus Aktionen,
  Einstellungen und der Einrichtung standen fest im Code, teils Deutsch, teils
  Englisch. Sie kommen jetzt aus den Übersetzungen und erscheinen in der
  Oberfläche in der Sprache von Home Assistant. Im Log stehen sie wie bei
  Home Assistant üblich auf Englisch. Falsche Eingaben (etwa ein Wert außerhalb
  des Bereichs oder eine fehlende Bestätigung) melden sich als
  Eingabefehler ohne Stacktrace im Log.
- **Jedes Feld im Einrichtungsdialog hat eine Beschreibung.** Alle Felder der
  Einrichtung und der Optionen erklären sich jetzt direkt unter dem
  Eingabefeld, auf Deutsch und Englisch. Ein Test meldet künftig neue Felder
  ohne Beschreibung.
- **Laufzeitfehler und Eingabefehler getrennt.** „Import läuft bereits“ und
  „Integration wird beendet“ melden sich als eigene Laufzeitfehler. Ein als
  Benachrichtigungsdienst gewählter Nicht-notify-Dienst gilt als Eingabefehler
  mit passendem Hinweis.
- **Reparaturen statt Benachrichtigungen für Fälle mit klarer Nutzeraktion.**
  Eine geänderte Geräteidentität, eine unpassende Tibber-Auswahl und
  abgelehnte Einstellungen erscheinen jetzt unter *Einstellungen → System →
  Reparaturen*, mit Link zur passenden Doku. Die Meldung verschwindet von
  selbst, sobald der Zustand behoben ist, und beim Entfernen des Eintrags.
  Betriebsmeldungen bleiben Benachrichtigungen.

### Behoben

- **Peak-Vorladen rechnet mit der PV bis zur Spitze (#155).** Bisher lud der
  Zweig aus dem Netz bis zur vollen Peak-Reserve, auch wenn die PV den Akku bis
  zum Peak-Beginn ohnehin gefüllt hätte; der Netzstrom verdrängte dann PV, die
  zur Einspeisevergütung ins Netz ging. Jetzt zieht die Peak-Reserve den
  erwarteten PV-Überschuss bis zum Beginn der ersten Spitze ab (Solcast-P10 je
  Halbstunde minus Stundenlast, begrenzt auf die maximale Ladeleistung, mit dem
  Ladewirkungsgrad des Akkumodells). Vorgeladen wird nur bis zu diesem
  Vorladeziel; die Leiter hält weiter die volle Reserve. Solange tagsüber die PV
  gerade mehr als 50 W über dem Hausverbrauch liefert oder eingespeist wird, lädt
  Peak-Vorladen nicht aus dem Netz; fehlen dafür Messwerte, gilt das
  vorsichtshalber ebenso. Nachts sperrt nur Einspeisung über 100 W; beim
  Übergang zur Nacht hält die Ausverzögerung von 5 Minuten die Sperre noch.
  Ohne Solcast-Intervalle bleibt das Verhalten wie bisher. Neue
  Attribute an `sensor.opti_peak_reserve_soc`: `vorlade_ziel_soc`,
  `pv_vor_peak_kwh`, `pv_vor_peak_soc`, `pv_prognose`; im Reserveplan
  `precharge_target_soc`, `pv_before_peak_kwh`, `pv_before_peak_forecast`.
- **STP SE schläft vor geplantem Netzladen nicht mehr ein (#222).** Ein SMA
  Sunny Tripower Smart Energy geht nachts mit leerem Akku in Standby und nimmt
  bis zum Morgen keinen Befehl an. Plante die Strategie für später in der Nacht
  Netzladen, fiel es aus. Neue Einstellung *Standby-Reserve vor Netzladen*
  (Standard 3 %, nur SMA): Ist vor Sonnenaufgang ein Netzladefenster möglich
  (gleiche Bedingungen wie Peak-Vorladen und Negativpreis-Laden), wird ein
  entladender Modus an dieser Grenze zu „Akku nur Laden“ (Entscheidung
  `standby_reserve`, kein Mindestladen aus dem Netz). In Nächten ohne geplantes
  Netzladen entlädt der Akku weiter bis zum minimalen Ladestand. Ist der
  minimale Ladestand gleich hoch oder höher, wirkt die Reserve nicht; 0
  schaltet sie aus. Trifft angefordertes Netzladen trotzdem auf den
  Nacht-Standby, erscheint unter *Einstellungen → System → Reparaturen* die Meldung
  „Netzladen blockiert: Wechselrichter im Standby“, bis Netzladen wieder
  bestätigt ist oder sie verworfen wird. `connection_status.standby` meldet
  dann `grid_charge_blocked`, die Diagnose den Status `standby_reserve`.

## [2026.11-beta8] - 2026-11-14

### Geändert

- **Peak-Reserve erkennt wirtschaftliche Peaks (#231).** Bisher zählte ein Slot
  nur als Peak, wenn sein Preis-Perzentil über heute und morgen mindestens 0,6
  erreichte. War der Folgetag teurer, fielen klar teure Abend-, Nacht- oder
  Morgenstunden heraus. Die Reserve blieb dann zu klein, und Peak-Vorladen griff
  im günstigsten Fenster des Tages nicht. Jetzt zählt ein Slot zusätzlich, wenn
  er das günstigste noch erreichbare Tief vor ihm samt Lade- und
  Entladeverlusten und Zykluskosten (Akkumodell) übersteigt, mindestens um den
  Netzlade-Spread. Die Spread-Prüfung des Peak-Vorladens rechnet weiter mit dem
  Mittel der Perzentil-Peaks. Energie, die schon günstig geladen ist, hält die
  Leiter höchstens bis zum aktuellen Ladestand für Slots, die das Tagestief vor
  ihnen schlagen und mindestens den Halte-Spread über dem jetzigen Preis
  liegen. Ein so erkannter laufender Slot gilt als „teuer“
  (`sensor.opti_price_level` EXPENSIVE, Attribut `wirtschaftlich_angehoben`),
  aber nur, wenn der aktuelle Preis zum Slot der Preisreihe passt und der Akku
  mehr enthält, als teurere spätere Slots brauchen. Sonst hält L4 die Energie
  für die teureren Slots. Ohne gültiges Akkumodell bleibt es beim reinen
  Perzentil. Neue Attribute an `sensor.opti_peak_reserve_soc`:
  `aktueller_slot_wirtschaftlich`, `aktueller_slot_preis_ct`,
  `reserve_kern_soc`, `reserve_schutz_soc`, `peak_preis_schutz_avg_ct`. Die
  Peak-Rangfolge stuft Slots gleich ein. Replay über 14 Monate gegen `main`:
  −0,5 € bei gleicher Netzladung und Einspeisung.

## [2026.11-beta7] - 2026-11-11

### Behoben

- Mit eingeschalteter Peak-Rangfolge (experimentell) oder eingeschaltetem
  Entladeschutz verwarf Opti Akku jeden Schreibbefehl als überholt. Die Prüfung
  vor dem Schreiben verglich den Preis als Text mit dem Preis als Zahl und hielt
  ihn immer für geändert. Die Folge war ein Schreibstillstand: Der Wechselrichter
  bekam keine Sollwerte mehr und regelte selbst, auch unter dem minimalen
  Ladestand. Wer eine der beiden Optionen eingeschaltet hat, sollte bis zum
  Update beide ausschalten.

## [2026.11-beta6] - 2026-11-11

### Hinzugefügt

- **Peak-Rangfolge steuernd (experimentell, Standard aus).** Unter
  **Optionale Funktionen → Peak-Rangfolge (experimentell)** lässt sich das Urteil
  „Halten“ des Schattenvergleichs `sensor.opti_peak_rank` steuernd schalten. Hat
  die Peak-Leiter L1 oder L2 entschieden und reicht der nutzbare Inhalt nur für
  noch teurere Slots bis zum nächsten Nachladen aus PV, gilt `Akku nur Laden`
  statt `Akku Dynamisch` (PV-Laden bleibt frei) und `Akku Pause` statt
  `Akku nur Entladen`. Entscheidung `peak_rank_hold`, Grund etwa
  „Peak-Rangfolge (halten für Slots ab 72.0 ct, jetzt 63.8 ct)“. Jedes andere
  Ergebnis, auch Fehler im Vergleich, lässt die Strategie unverändert; manuelle
  Modi und Schutzfunktionen haben Vorrang. Eine gesetzte Sperre hält bis zum
  Slotwechsel oder bis sich die Entscheidung ändert. Die Entität zeigt
  `control_status`, `controls_battery` und die neue Summe `blocked_seconds`.
  Ohne die Option ändert sich nichts.

## [2026.11-beta5] - 2026-11-11

### Hinzugefügt

- **Einstellbare Ladekurve am Ladeende**
  ([#205](https://github.com/Optic00/ha-opti-akkusteuerung/issues/205)). Unter
  **Akku und Leistungsgrenzen** lassen sich bis zu fünf Punkte aus Ladestand und
  maximaler Ladeleistung eintragen, etwa ab 85 % 4000 W und bei 100 % 70 W. Ab
  dem Ladestand eines Punkts gilt seine Leistung als zusätzliche Obergrenze, in
  jedem Modus. Temperatur, Balancing, **Max. Ladeleistung** und die Freigabe bei
  PV-Spitzen bleiben wirksam; es gilt immer das Minimum. Die Leistung darf mit
  steigendem Ladestand nicht steigen. Beim Fallen hält jeder Punkt seine
  Leistung, bis der Ladestand 2 Prozentpunkte darunter liegt; nach einem
  Neustart gilt innerhalb dieses Bands die niedrigere Leistung. Ob die Kurve
  greift, zeigt `charge_power_limits` am Entscheidungsgrund. Ohne Eintrag
  ändert sich nichts.

### Behoben

- Stufentarife (etwa feste Zeitfenster mit einem günstigen Nachtfenster): Die
  höchste Preisstufe gilt jetzt immer mindestens als teuer. Bisher hing das am
  Anteil der günstigen Stunden. Mit weniger als 20 % günstigen Stunden, also
  etwa bei vier günstigen Stunden pro Tag oder am Tag der Frühjahrs-Zeitumstellung
  und am Tag davor, erkannte Opti Akku keine Preisspitze und plante weder
  Reserve noch Vorladen. Tarife mit stündlich wechselnden Preisen sind nicht
  betroffen.

## [2026.11-beta4] - 2026-11-11

### Hinzugefügt

- **Feste Zeitfenster als Preisquelle** (#204), etwa für Tarife mit günstigem
  Nachtfenster. Im Stromtarif-Schritt „Feste Zeitfenster“ wählen und die Fenster
  mit Beginn, Ende und Preis in ct/kWh eintragen. Opti Akku erzeugt daraus die
  Preise für heute und morgen, auch an Tagen mit Zeitumstellung. Die Fenster
  müssen den Tag lückenlos und ohne Überschneidung abdecken; ein Fenster über
  Mitternacht ist möglich. Eine Altersprüfung entfällt, Anbieter-Sensoren werden
  nicht gelesen. Bestehende Preisquellen ändern sich nicht.
- SMA Sunny Island als ausschließlich lesendes Testprofil über Modbus TCP
  ([#194](https://github.com/Optic00/ha-opti-akkusteuerung/issues/194)). Es läuft
  wie das SBS-Profil immer im Shadow-Modus und weist jeden Schreibversuch ab.
  Fehlen die Register für Lade- und Entladeleistung, zeigt die Akkuleistung die
  AC-Leistung des Sunny Island mit umgekehrtem Vorzeichen. Diagnose und
  Registerabzug dienen dem [Sunny-Island-Lesetest](docs/sunny-island-lesetest.md);
  Werte, Vorzeichen und Skalierung am Gerät sind noch nicht bestätigt.
- Schattenvergleich mit dem evcc-Optimizer (`sensor.opti_evcc_comparison`,
  [#172](https://github.com/Optic00/ha-opti-akkusteuerung/pull/172)). Er steuert
  nichts, ist von Anfang an aktiv und fragt erst ab, wenn unter
  **Erweitert und Diagnose** eine evcc-Quelle eingetragen ist. Die Einrichtung
  lädt die Integration nicht neu, anders als das Aktivieren deaktivierter
  Sensoren ([#183](https://github.com/Optic00/ha-opti-akkusteuerung/issues/183)).

### Behoben

- Das Aktivieren einer standardmäßig deaktivierten Entität beendet keinen manuellen
  Modus mehr ([#183](https://github.com/Optic00/ha-opti-akkusteuerung/issues/183)).
  Home Assistant lädt den Eintrag danach neu; manueller Modus samt seiner
  SoC-Sperren, Schreibfreigabe (auch ohne Strategie) und die prognoseunabhängige
  Ladegrenze bleiben dabei erhalten. Die kurze Pause beim Entladen bleibt als Absicherung. Ohne bestätigte
  Pause, bei geänderter Verbindung oder Quellen und bei einem gewöhnlichen
  Neustart gilt weiter der bisherige Ablauf. Siehe [Betrieb](docs/operation.md).
- Sunny Boy Storage (lesender Test, #170): Der Betriebsstatus kommt immer zuerst
  aus Register 33003. Register 33001 ist laut SMA nur der Standby-Status
  (2531 = Energiesparmodus) und zählt nur noch, solange 33003 keinen Wert
  liefert. Bisher blieb das Profil nach einer Standby-Antwort bei 33001.

### Geändert

- Sunny Boy Storage (lesender Test): Die Diagnose enthält zusätzlich Firmware,
  Gerätezustände, die Betriebsart der Wirkleistungsvorgabe und das
  Rückfallverhalten bei Kommunikationsausfall. Grundlage für den
  [Schreibtest-Plan](docs/sbs-schreibtest.md).

## [2026.11-beta3] - 2026-11-11

### Geändert

- Der Sperrgrund im manuellen Betrieb nennt den wirksamen Grenzwert und die
  Freigabeschwelle, etwa „Max-SoC 95 % sperrt Ladung (frei ab 92 %)“.
  Automationen, die den bisherigen Text wörtlich auswerten, müssen angepasst
  werden.
- Die Entitäten „Minimaler Ladestand“ und „Maximaler Ladestand“ sind bei neuen
  Installationen aktiviert. Bestehende Installationen bleiben unverändert; die
  Entitäten lassen sich in der Entitätsverwaltung aktivieren (Home Assistant lädt
  die Integration danach neu), die Werte bleiben auch unter „Konfigurieren →
  Akku“ einstellbar.
- **Peak-Vorladen aus dem Netz rechnet jetzt mit Verlusten und Zykluskosten.**
  Bisher genügte ein fester Preisabstand zur kommenden Spitze (Standard 10 ct).
  Jetzt muss der erwartete Spitzenpreis zusätzlich die Ladekosten samt Lade- und
  Entladeverlusten und Zykluskosten decken:
  `Spitzenpreis ≥ (Ladepreis / η_Laden + Zykluskosten + Marge) / η_Entladen`.
  Ohne eigene Arbitrage-Annahmen gelten 90 %/90 % und 3 ct/kWh; dann wird ab etwa
  28 ct Ladepreis mehr Abstand verlangt als bisher (bei 38 ct rund 12 ct, bei 48 ct
  rund 15 ct). Der feste Preisabstand gilt weiter als zusätzliche Mindestbedingung.
  Es wird dadurch nie häufiger aus dem Netz geladen als bisher, an Hochpreistagen
  seltener. Betroffen ist nur, wer **Reserveplanung mit Netzladen erlauben**
  eingeschaltet hat. Laden bei negativen Preisen ist nicht betroffen.
- Als Spitzenpreis zählt jetzt der mit der erwarteten Last gewichtete Mittelpreis der
  noch kommenden Spitzen-Slots (Attribut `peak_preis_kuenftig_ct`); bereits
  abgelaufene Viertelstunden der laufenden Stunde zählen nicht mehr mit.
- Ungültige Arbitrage-Annahmen sperren das Peak-Vorladen, bis sie korrigiert sind.
- Der Reserveplan zeigt unter `precharge`, ob und warum Vorladen wirtschaftlich
  zulässig ist.
- Wirkungsgrad und Zykluskosten des Akkus kommen jetzt für alle Berechnungen aus
  einem gemeinsamen Akkumodell. Ohne konfigurierte Arbitrage-Annahmen gelten 90 %
  Lade- und 90 % Entladewirkungsgrad und 3 ct/kWh Zykluskosten; die Steuerung rechnet
  damit wie bisher. Die Werte stehen im neuen Diagnosesensor „Akkumodell“.
- Wer unter **Konfigurieren → Optionale Funktionen → Wirtschaftlichkeitsvergleich**
  eigene Wirkungsgrade eingetragen hat: Der Entladewirkungsgrad bestimmt jetzt auch
  die Peak-Reserve. Bei 95 % wird der Reserveanteil über dem Mindest-SoC rund 5 %
  kleiner, bei 85 % rund 6 % größer.
- Der Horizont-Planer (Schattenbetrieb) rechnet mit denselben Werten statt fest mit
  95 % und 3 ct. Seine Vergleichszahlen sind mit früheren nicht direkt vergleichbar.
- Zwei Reservezweige der Strategie (SoC unter 20 % und SoC unter 75 % bei
  schwacher Prognose heute und morgen) sind entfernt. Sie waren vollständig vom
  Zweig „SoC unter 80 %“ überdeckt und lieferten denselben Modus. Der Akkumodus
  ändert sich nicht. In der Begründung steht in diesen Fällen jetzt
  „SOC<80 Wintermodus“, die Entscheidungs-ID ist `reserve_winter` statt
  `reserve_low` oder `reserve_forecast`.

### Behoben

- Ein interner Fehler im Steuerzyklus bleibt nicht mehr unbemerkt. Bisher wurde
  die Bewertung still ausgesetzt, das Gerät führte den letzten Befehl weiter,
  und weder Störmeldung noch Schreibstillstand wurden ausgelöst. Hält ein
  solcher Fehler 30 Sekunden an, schreibt Opti Akku bei erteilter
  Schreibfreigabe „Akku Pause“, meldet den Vorfall und hält die Pause, bis der
  Fehler 60 Sekunden lang nicht mehr auftritt. Das gilt auch im manuellen
  Modus; die Auswahl bleibt erhalten. Ist das Gerät nicht erreichbar, bleibt es
  beim letzten Befehl; Meldung und Schreibstillstand zeigen das an.
- Ein hängender Steuerzyklus wird nach 120 Sekunden gemeldet. Schreiben kann
  Opti Akku in diesem Zustand nicht.
- Manuelle SoC-Sperren gelten nur noch für die laufende manuelle Sitzung. Bisher
  blieb eine einmal gesetzte Lade- oder Entladesperre über den Wechsel zur
  Strategie, über Neustarts und über eine geänderte Min-/Max-SoC-Grenze hinweg
  bestehen und sperrte später einen manuellen Modus, obwohl der SoC innerhalb der
  Grenzen lag. Die Sperren werden jetzt bei jedem Moduswechsel, bei geändertem
  Min- oder Max-SoC und beim Start zurückgesetzt und sofort neu bestimmt.
- Eine laufende Erneuerung des bereits aktiven Modus wird nicht mehr abgebrochen,
  wenn sich währenddessen nur eine PV-Prognose, die Preisreihe, die Zellspreizung
  oder der Tibber-Cache aktualisiert. Bisher folgten darauf eine Sicherheits-Pause
  und in „Akku Dynamisch“ erneut 330 Sekunden Begrenzung auf 500 W. Die neue
  Information wirkt mit der nächsten Bewertung. Moduswechsel, der aktuelle Preis,
  EV-Zustände und ungültige Quellen brechen weiterhin sofort ab. Geänderte
  Einstellungen werden wie bisher nach dem Ende der laufenden Schreibsequenz
  übernommen. Huawei ist unverändert.
- Der Horizont-Planer misst das Prognosealter wie Bedarfsprofil und
  Clipping-Abschätzung ab `last_reported`. Eine unverändert neu abgerufene
  Solcast-Prognose galt dort bisher nach Ablauf der Altersgrenze als veraltet
  (`pv_forecast_stale`).
- Leitermodi außerhalb der Planer-Sprache (etwa `Akku Automatisch`,
  `Akku schnell Entladen`, Beobachtung) zählen im Schattenplaner als eigene
  Kategorie `ladder_unrated` statt als Abweichung `other` und verzerren die
  Uneinigkeitsquote nicht mehr. Bestehende Zähler bleiben erhalten; ihre
  bisherigen `other`-Sekunden werden nicht nachträglich aufgeteilt.
- Native Tibber-Preise bleiben gültig, solange ihre datierten Intervalle den
  aktuellen Zeitpunkt abdecken. Bisher verwarf ein über `price_max_age` hinaus
  gealterter Abruf den ganzen Snapshot, obwohl die Day-Ahead-Preise noch galten.
  `price_max_age` steuert nun nur noch den Abrufrhythmus; harte Obergrenze sind
  24 Stunden seit dem letzten erfolgreichen Abruf. Fehlgeschlagene Abrufe
  bleiben als `price_provider_error` sichtbar. Siehe [Preisquellen](PRICE_SOURCES.md).
- SMA: Ein alter Sollwert in 40149 wirkt nicht mehr in den 2 s nach einem 802.
  Bisher wurde nur ein positiver Entladesollwert gelöscht; ein negativer
  Ladesollwert (nach „schnell Laden“, „Netzladen“ oder „0.2C Laden“) blieb
  stehen, und die Automatik-Erneuerung 802 → 2 s → 803 konnte dadurch alle
  120 s kurz mit ihm laden. Jetzt wird ein Sollwert mit anderer Wirkrichtung
  als der neue Befehl unter bestätigtem 802 auf 0 gesetzt, notfalls direkt nach
  dem eigenen 802 vor der Wartezeit. Nach Neustart oder Neuladen ist der
  Gerätewert unbekannt; der erste Befehl mit 802 setzt ihn deshalb einmal
  vor der Wartezeit auf 0.
  Unter 803-Sperren bleibt er wirkungslos stehen. Die Sicherheits-Pause nach
  einem Schreibfehler löscht einen Sollwert beider Richtungen, solange 802 noch
  bestätigt ist.
- Ladedeckel: Pause nur noch, wenn L3, L4, die Extrempreis-Reserve oder die
  EV-Sperre an dieser Stelle tatsächlich halten würden. Eine bloß aktive
  Peak-Reserve weit unter dem SoC hielt den Akku sonst dauerhaft in Pause.
- Kein Peak-Vorladen bei Preisniveau EXPENSIVE oder VERY_EXPENSIVE oder wenn
  der laufende Slot selbst zur Spitze zählt (neues Attribut
  `aktueller_slot_peak`). Negativpreis-Laden bleibt unverändert.
- Ein guter Tages-Score leert den Peak-Horizont nur noch bei mindestens drei
  Stunden bis Sonnenuntergang; sonst gilt der Nachthorizont. Ein fast voller
  Akku entlud sonst am frühen Winterabend nicht in die Spitze.
- Das Balancing-Haltefenster hält nur noch bei erkanntem Preisniveau bis
  NORMAL, also nicht bei EXPENSIVE, VERY_EXPENSIVE oder fehlendem Niveau; die Option „Balancing-Halten vor Preisspitzen“
  behält ihren 60-ct-Deckel. Siehe [Betrieb](docs/operation.md).

## [2026.11-beta2] - 2026-11-05

### Hinzugefügt

- Option `opti_balancing_halten_vor_peak`, standardmäßig aus
  ([#199](https://github.com/Optic00/ha-opti-akkusteuerung/pull/199)):
  Ein bestehendes Balancing-Haltefenster kann bei Watchdog „aus“ und gültigem
  Preis bis einschließlich 60 ct/kWh Vorrang vor L1/L2 erhalten. Keine
  Verlängerung oder nachgeholten Halteminuten, kein erzwungenes Netzladen;
  Schutzregeln, 90-%-Grenze sowie EV- und Extrempreis-Entladesperren bleiben.
  Ohne PV können höhere Haus-Netzkosten entstehen. Siehe [Betrieb](docs/operation.md).

## [2026.11-beta1] - 2026-11-02

### Hinzugefügt

- Optionales Balancing-Haltefenster nach bestätigtem Abschluss
  ([#197](https://github.com/Optic00/ha-opti-akkusteuerung/pull/197)): 0 bis 6 Stunden,
  standardmäßig aus. Hält vor dem Ladedeckel die Entladesperre mit unveränderten
  Balancing-Ladegrenzen und ohne erzwungenes Mindestladen aus dem Netz. Die feste
  Frist bleibt über Neustarts erhalten; unter 90 % SoC ist das Fenster inaktiv.
  Peak- und Schutzregeln behalten Vorrang. Ohne PV wird der Hausbedarf während
  des Haltens aus dem Netz gedeckt. Siehe [Betrieb](docs/operation.md).

### Behoben

Alle Korrekturen aus [#196](https://github.com/Optic00/ha-opti-akkusteuerung/pull/196).

- Balancing-Abschluss mit Done-SoC 100 ist jetzt erreichbar; an der oberen
  SoC-Grenze genügt Gleichheit für die Bestätigung über 30 Minuten.
- Die Zellspannungs-Reserve sperrt jetzt auch manuell gewählte Entladung:
  Manuelle Entlademodi werden wie beim MinSOC-Schutz auf „nur Laden“ oder Pause
  umgesetzt.
- Die Zellspannungs-Reserve sperrt manuelle Entladung auch ohne aktivierte
  Strategie nach 60 Sekunden unter oder an der Reserve. Der eigene Haltezustand
  bleibt bei Quellenausfall und über Neustarts erhalten, bis die Freigabegrenze
  erreicht oder die Reserve abgesenkt oder deaktiviert wird.
- Bei aktiver Strategie sperren ein unbekannter MinSOC-Schutzzustand oder ein
  aktiver Schutz ohne gültigen Auslöser die manuelle Entladung, solange die
  Zellspannungs-Reserve eingeschaltet ist.
- Ein geänderter Balancing-Done-SoC verwirft die bisherigen Bestätigungsminuten.
  Der Abschluss erfordert erneut 30 Bestätigungsminuten am neuen Ziel.

## [2026.10-beta13] - 2026-11-01

### Hinzugefügt

- Optionale Zellspannungs-Reserve für den MinSOC-Schutz
  ([#191](https://github.com/Optic00/ha-opti-akkusteuerung/pull/191)): Mit der Quelle
  „Niedrigste Zellspannung“ (schnell aktualisiert, höchstens 180 s alt) und
  `input_number.opti_zellspannung_reserve_v` (Standard 0 = aus, sonst 2,90 bis 3,10 V,
  empfohlener Start 3,00 V) beendet Opti die Entladung, sobald die niedrigste Zelle
  unter Last mindestens 60 Sekunden lang die Reserve erreicht. Der Schutz endet bei
  Reserve + 0,20 V und bleibt bei Quellenausfall bestehen. Eine während des Haltens
  angehobene Reserve erhält ihn, eine abgesenkte oder 0 beendet ihn. Ohne Quelle oder
  mit 0 ändert sich nichts. Siehe [Betrieb](docs/operation.md).

## [2026.10-beta12] - 2026-10-31

### Hinzugefügt

- SMA Sunny Boy Storage als ausschließlich lesendes Testprofil über Modbus TCP
  ([#170](https://github.com/Optic00/ha-opti-akkusteuerung/issues/170),
  [#171](https://github.com/Optic00/ha-opti-akkusteuerung/pull/171)). Der Eintrag bleibt
  im Shadow-Modus, bietet keine Steuermodi oder Übernahme in eine aktive Steuerung
  und weist jeden Schreibversuch ab. Diagnose und Registerabzug dienen dem
  [SBS-Lesetest](docs/sbs-lesetest.md); Werte, Vorzeichen und Skalierung am Gerät
  sind noch nicht bestätigt.
- Schattenvergleich Peak-Rangfolge für L1/L2 (`sensor.opti_peak_rank`,
  [#168](https://github.com/Optic00/ha-opti-akkusteuerung/pull/168),
  [#177](https://github.com/Optic00/ha-opti-akkusteuerung/pull/177)). Er steuert
  nichts und zeigt, ob eine Preisrangfolge die Energie für eine spätere,
  teurere Spitze zurückhalten würde. Der Sensor ist standardmäßig deaktiviert;
  sein Aktivieren lädt die Integration nach 30 Sekunden neu. Bei aktiver
  Schreibfreigabe schreibt Opti Akku dabei „Akku Pause“, bis die Strategie
  wieder übernimmt, und ein manuell gewählter Modus endet
  ([#183](https://github.com/Optic00/ha-opti-akkusteuerung/issues/183)).

### Behoben

- Ein bereits abgelaufener Peak-Slot der laufenden Stunde hebelt die
  Fensterprüfung beim Peak-Vorladen nicht mehr aus; für die Reserveberechnung
  bleibt er berücksichtigt
  ([#175](https://github.com/Optic00/ha-opti-akkusteuerung/issues/175),
  [#176](https://github.com/Optic00/ha-opti-akkusteuerung/pull/176)).

## [2026.10-beta11] - 2026-10-27

### Geändert

- CI prüft zusätzlich HA 2026.10.4; die Mindestversion bleibt HA 2026.9.1 (#173).

### Behoben

- Nächtliches Halten bei langem Peak-Horizont und Erholung nach fehlenden
  Eingabewerten korrigiert (#169).

## [2026.10-beta10] - 2026-10-22

### Geändert

- Morgen- und Sonnentag-Score nutzen nach ausreichender Datenabdeckung ein
  gespeichertes gleitendes 24-h-Mittel der Basislast. Bis dahin gilt die bisherige
  60-Minuten-Hochrechnung; `load_source` zeigt den verwendeten Pfad (#124, #163).

### Behoben

- SMA-Nacht-Standby mit Betriebscode 16777213 gilt bei SoC an oder unter MinSOC,
  höchstens 50 W PV- und Akkuleistung und ohne angefordertes Netzladen nicht mehr
  als Verbindungsstörung. Der Schreib-Watchdog pausiert; ein tatsächlicher Fehler
  mit demselben Code bleibt unter diesen Bedingungen vorübergehend unerkannt (#103, #164).
- Anzeigename „Schattenplaner Horizont“ wiederhergestellt; Entity-IDs bleiben erhalten (#165, #166).

## [2026.10-beta9] - 2026-10-21

### Hinzugefügt

- Standardmäßig deaktivierter „Schattenplaner Horizont“ mit Empfehlungen über bis
  zu 36 Stunden und stündlicher Aufzeichnung von PV-Prognosen und Preisen; ohne Steuerung (#160).
- Diagnose „Opti PV Spitze“ zur Freigabe maximaler PV-Ladeleistung bei echtem
  Netto-Überschuss über 200 W und SoC unter 85 %. Die Freigabe hält bis 87 % und
  endet nach 60 Sekunden ohne Überschuss (#159).

### Geändert

- Die Peak-Leiter erlaubt tagsüber PV-Überschussladen über „Akku Dynamisch“ auch
  in teuren Preisphasen, sofern PV-Überschussladen erlaubt ist (#158).
- Prognose-Altersgrenze gilt auch für Bedarfsprognose, Clipping und Planer;
  neue Einträge starten mit zwölf Stunden. Pessimistische 0-kWh-Prognosen sind gültig (#103, #161).
- Routinezustand wird höchstens einmal pro Minute gespeichert, Schutzübergänge
  sofort. „Mindestgewinn beim Entladen“ ist als reine Anzeige gekennzeichnet.

### Behoben

- Zulässiges Peak-Vorladen und Netzladen unter der Einspeisevergütung haben auch
  am oder unter MinSOC Vorrang. Bei bestätigter externer SMA-Sollwertvorgabe wird
  vor dem Netzladen ein verbliebener Entlade-Sollwert gelöscht (#154, #156).
- Langer Peak-Horizont bleibt nachts bei Hauslastschwankungen erhalten (#124, #161).
- Tages-Score ist ohne gültigen Hausverbrauch nicht verfügbar.

## [2026.10-beta8] - 2026-10-20

### Hinzugefügt

- SMA-Betriebscode als Attribut `inverter_status` der Bereitschaftsdiagnose (#103, #149).

### Geändert

- Sperrwächter bewertet nur für den jeweiligen Modus bestätigte Schreibvorgänge,
  frühestens zehn Sekunden nach dem Moduswechsel. Höchstens drei Erneuerungen der
  Sollwerte je Vorfall mit mindestens 30 Sekunden Abstand (#40, #150).
- Lade- und Entladestärke in 1-W-Schritten einstellbar; Huawei rundet weiter auf
  die Schrittweite des Aktors ab (#147, #148).

### Behoben

- SMA-Sicherheits-Pause liest einen veralteten Betriebsstatus erneut, damit sie
  nach langsamen oder fehlgeschlagenen Befehlen nicht allein am Alter des Status
  scheitert. Unzulässige Betriebszustände sperren weiterhin alle Schreibzugriffe (#152).

## [2026.10-beta7] - 2026-10-13

### Hinzugefügt

- Passiver Vergleich von Refill- und Peak-Reserve in `refill_reserve_comparison`
  mit Unterschieden in SoC-Prozentpunkten und kWh sowie gespeicherten Zeitsummen (#42, #134).

### Behoben

- Eigene optionale Altersgrenze für geglätteten Hausverbrauch verhindert falsche
  Quellenfehler bei unverändertem Mittelwert. Ohne Angabe gilt die allgemeine
  Altersgrenze; Setzen oder Ändern startet das Verbrauchsprofil neu (#144).

## [2026.10-beta6] - 2026-10-11

### Hinzugefügt

- Standardmäßig deaktivierte Clipping-Prognose schätzt PV-Energie über der
  AC-Überschussgrenze und vergleicht sie mit freier Akkukapazität (#137, #140).
- Standardmäßig deaktivierte Diagnose zum Zurückhalten von PV-Ladung bis zu
  Preisen unter der Einspeisevergütung mit Energiebilanz; ohne Steuereingriff (#136, #141).

### Geändert

- AC-Überschussgrenze ist schon in der Ersteinrichtung unter „Akku und
  Leistungsgrenzen“ sichtbar. Erkannte SMA-Modelle zeigen einen vorgeschlagenen
  Startwert; er wird nicht automatisch gesetzt, 0 bleibt „aus“ (#135, #139).

## [2026.10-beta5] - 2026-10-11

### Hinzugefügt

- `branch` an „Geplante Ladeleistung“ und ergänzter „Entscheidungsgrund“ machen
  Regeln und Begrenzungen nachvollziehbar; `branch` wird nicht historisiert (#129, #130).
- Passiver Vergleich fester und aus Kosten und Wirkungsgraden berechneter
  Peak-Vorladeschwellen in `precharge_comparison`; ohne Änderung der Steuerung (#41, #131).
- Private Meldung von Sicherheitslücken und eigene Issue-Vorlage für Fragen (#132).

## [2026.10-beta4] - 2026-10-08

### Behoben

- Automatischer MinSOC-Schutz bleibt bei springendem BMS-Ladestand stabil:
  Bei MinSOC 10 % bleibt er bis 13 % aktiv, auch über Neustarts und Sensorlücken.
  Geänderte Grenzen werden neu bewertet; zulässiges Netz-Vorladen und
  Netz-Balancing bleiben oberhalb der harten Untergrenze möglich. Vorschau,
  Entscheidungsgrund und Betriebsdokumentation angepasst (#127).

## [2026.10-beta3] - 2026-10-04

### Geändert

- Reserveplan zeigt Sonnentag-Score, Horizontgrund und Fehler der EV-Bereinigung.
- Neue Einträge wählen bei mittlerem gültigem Sonnentag-Score zunächst den
  kurzen Peak-Horizont; fehlende Scores führen weiter zum langen Horizont.

### Behoben

- Aktivierter EV-Abzug gilt auch für Tages-, Morgen- und Sonnentag-Score;
  bereits ausgeschlossene Wallbox-Leistung wird nicht doppelt abgezogen (#124).
- Nativer Tibber-Abruf wartet auf die vollständig geladene Integration und
  prüft deren Bereitschaft bei regulären Aktualisierungen erneut. Die bisherige
  fünfminütige Fehlerwartezeit entfällt für diesen Startfall; echte Abruffehler
  behalten sie. Kein zusätzlicher Opti-Reload erforderlich.

## [2026.10-beta2] - 2026-10-02

### Behoben

- Rundungsfehler in Lastprofil und Messquellenvergleich behoben: Vollständig
  erfasste Stunden erscheinen nicht mehr fälschlich als Aufwärmphase oder Aufbau
  des Mittelwerts. Echte Messlücken bleiben erkennbar.

## [2026.10-beta1] - 2026-10-02

### Hinzugefügt

- Optionaler EV-Abzug aus Hausverbrauch, Genauigkeitsmessung, Historienimport
  und Peak-Reserve; standardmäßig aus. Aktivierung oder geänderte Zuordnung
  setzt gelernte Profile und Genauigkeitsdaten zurück.
- Zusätzliche Reservewerte bis zum nächsten PV-Nachladen im passiven Journal.

### Geändert

- Wechsel auf den Veröffentlichungsmonat Oktober nach `2026.9-beta11`.
- Quellenalarme nennen betroffene Quellen und dämpfen kurze Fehler, ohne die
  Wartezeit anderer Fehler zu verlängern.

## [2026.9-beta11] - 2026-09-27

### Behoben

- Nachts entfallen HA-Meldung und Push, wenn ausschließlich die optionale
  PV-Erzeugungsquelle ungültig ist. Der Fehler bleibt in Sensor und Diagnose
  sichtbar. Bei Tageslicht, unbekanntem Sonnenstand oder weiteren Quellenfehlern
  wird nach 60 Sekunden gemeldet; ein Tagesalarm wird nachts nach 60 Sekunden entfernt.

## [2026.9-beta10] - 2026-09-25

### Hinzugefügt

- EV-Entladesperre unterstützt evcc-Modus `smart` ab evcc 0.316; `alwaysCharge`
  bleibt ohne eigene HA-Quelle nicht erkennbar.
- Meldung nach 15 Minuten aktiver Strategie ohne Schreibfreigabe.

### Behoben

- Vorladen schaltet innerhalb eines Preisfensters nicht mehr im Viertelstundentakt um.
- Langsame Journal-Schreibvorgänge verzögern die Regelung nicht mehr.
- 24-Stunden-Vergleich und begonnene Bedarfsprognose-Vergleiche laufen nach
  Neustarts weiter; eine stillstehende Referenz wird gekennzeichnet.

## [2026.9-beta9] - 2026-09-22

### Hinzugefügt

- Passiver 24-Stunden-Vergleich für Standard-Einträge mit privatem Journal zu
  Refill-Prognosen, Profilreife und aktiven bzw. vorgeschlagenen Werten. Start und
  Stopp ändern weder Strategie noch Schreibfreigabe oder Abfragetakt.

### Behoben

- Push-Auswahl „Home Assistant“ lässt sich speichern; ein bestehendes
  zusätzliches Push-Ziel kann entfernt werden.

## [2026.9-beta8] - 2026-09-22

### Geändert

- Altersgrenze 0 gilt auch für Ruhe-Zellspreizung und separat zugeordnete
  Wärmepumpen-Leistung. Verfügbarkeit der HA-Quelle wird vertraut; eingefrorene,
  weiterhin verfügbare Werte werden nicht erkannt. Standard bleibt 900 Sekunden.
- „PV-Prognose morgen“ ist bei neuen Installationen aktiviert; bestehende
  deaktivierte Entitäten, IDs und eigene Namen bleiben erhalten.
- Anleitungen zu direkten Quellen, Shadow-Übernahme und Fehlermeldungen
  überarbeitet; fehlende deutsche Texte ergänzt.

## [2026.9-beta7] - 2026-09-21

### Hinzugefügt

- Geprüfte Übernahme der Einstellungen eines geladenen Shadow-Eintrags in einen
  neuen Standard-Eintrag. Shadow bleibt lesend; Strategie und Schreiben starten
  ausgeschaltet. Lerndaten und Aufzeichnungen werden nicht kopiert.
- Diagnose „Letzte SMA-Steuerwerte“ für quittierte Registerwerte, Zeitpunkt und
  Ausführungsstatus; kein unabhängiger Nachweis der Gerätewirkung (#105).
- Altersgrenze 0 für externe HA-Leistungsquellen; Standard bleibt 900 Sekunden.
- Untermenüs für optionale Funktionen und Diagnose sowie Refill-Anzeigen für
  fehlende Energie und Deckungsgrad.

### Geändert

- Ohne Bedarfsprognose entfällt der Diagnoseblock `strategy_comparison`.
- Dokumentation zu Prognoseentitäten und direkter Quellenzuordnung ergänzt (#106).

## [2026.9-beta6] - 2026-09-21

### Geändert

- Alte 0-W-Werte ausdrücklich gewählter Ausschlusslasten dürfen weitergelten,
  wenn die Quelle Ausfälle zuverlässig als `unavailable` meldet. Positive Werte
  und echte Ausfälle bleiben überwacht.
- Prognoseunabhängige Ladegrenze nach der Einrichtung konfigurierbar, auch bei
  automatischer Moduswahl; nach Neustart oder Neuladen aus. Temperatur-, SoC-
  und Balancing-Grenzen bleiben wirksam.
- Verbindungs- und Quellenwarnungen nennen konkrete Prüfschritte.

### Behoben

- Reine Verbindungsänderungen desselben bestätigten SMA-Geräts erhalten
  Lerndaten; die Schreibfreigabe muss erneut geprüft werden.
- Ungültige Release-Tags werden vor dem Paketbau verständlich abgewiesen.

## [2026.9-beta5] - 2026-09-19

### Hinzugefügt

- Optionaler Restwertschutz hält Energie für wertvollere spätere Restlast,
  ohne selbst Netzladung auszulösen.
- Optionale Auto-Vorbereitung berücksichtigt Abfahrtszeit und Ladebedarf.
- Begrenzter Zusatzpuffer bis zehn SoC-Punkte für künftige Preisspitzen über 60 ct/kWh.

### Behoben

- Resttages-Score nutzt bei aktivierter Profiloption das vollständig gelernte
  Onlineprofil statt überbewerteter kurzer Lastspitzen; bei unsicheren Daten
  bleibt die bisherige 60-Minuten-Hochrechnung aktiv (#88).
- Entladung endet auch exakt am eingestellten Mindest-SoC.

## [2026.9-beta4] - 2026-09-18

### Hinzugefügt

- Rein informativer Arbitrage-Vergleich anhand selbst eingetragener Kosten-,
  Zyklen- und Effizienzannahmen.
- Bedarfsprognose zeigt, ob erwarteter PV-Überschuss nach dem Hausverbrauch
  ausreicht, den benötigten Batteriepuffer wieder aufzufüllen.

### Geändert

- SMA-Befehlsnachweis unterscheidet Leistungsmessungen vor und nach dem
  Schreibvorgang; kein Sollwert-Readback oder Nachweis physischer Wirkung.
- Passiver Profilvergleich läuft bei eingeschalteter Bedarfsprognose auch auf
  aktiv steuernden Einträgen, ohne deren Strategie zu ändern.

## [2026.9-beta3] - 2026-09-17

### Behoben

- Unveränderte evcc-Werte für Modus, Ladestatus und Smart Cost werden nicht mehr
  allein wegen ihres Alters verworfen. Nicht verfügbare oder unbekannte Werte
  bleiben ungültig; die Quelle muss Verbindungsverluste an HA melden.
- Fehlermeldungen und Betriebsdokumentation erläutern die Ausfallmeldung durch
  Integrationen und MQTT-Bridges.

## [2026.9-beta2] - 2026-09-17

### Hinzugefügt

- Optionales evcc-`smart_cost_active` sperrt die Hausakku-Entladung bei bewusstem
  günstigen Netzladen im Modus `pv`.
- Passiver Vergleich der 60-Minuten-Prognose mit gelerntem Stundenprofil im
  Shadow-Modus; die aktive Strategie bleibt unverändert.

### Geändert

- Diagnose und Befehlsnachweis trennen Adapterausführung, Sollwert-Rücklesung
  und physische Wirkung deutlicher.

### Behoben

- Ladedeckel beendet Laden bei `maxsoc` auch während gehaltener Peak-Reserve;
  geplante Peak-Entladung und fälliges Balancing behalten Vorrang.

## [2026.9-beta1] - 2026-09-15

### Hinzugefügt

- Erste öffentliche HACS-Beta mit geführter Einrichtung, SMA-STP-SE-Modbus,
  optionaler PV-/Preis-/Verbrauchsstrategie, EV-Entladesperre, Migrationshilfe
  und Shadow-Aufzeichnung. Huawei über die vorhandene Huawei-Solar-Integration
  bleibt experimentell.
- Neue Einträge starten ohne Schreibfreigabe; Shadow-Einträge bleiben lesend.
- Manuelles Installations-ZIP enthält `custom_components/opti_akku/`;
  HACS nutzt den Komponentenordner aus dem Release-Tag.

### Geändert

- Kalender-Version `2026.9-beta1` ersetzt die interne `0.5.2b6`, ohne deren
  Steuerlogik zu ändern. Jahres- und Monatsangabe bezeichnen Opti Akku.
- Frühere YAML-Lösung bleibt im Legacy-Archiv erhalten. Bestehende
  Integrationseinträge bei der Migration beibehalten.

[Unreleased]: https://github.com/Optic00/ha-opti-akkusteuerung/compare/2026.12-beta3...HEAD
[2026.12-beta3]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.12-beta3
[2026.12-beta2]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.12-beta2
[2026.12-beta1]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.12-beta1
[2026.11-beta11]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta11
[2026.11-beta10]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta10
[2026.11-beta9]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta9
[2026.11-beta8]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta8
[2026.11-beta7]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta7
[2026.11-beta6]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta6
[2026.11-beta5]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta5
[2026.11-beta4]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta4
[2026.11-beta3]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta3
[2026.11-beta2]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta2
[2026.11-beta1]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.11-beta1
[2026.10-beta13]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta13
[2026.10-beta12]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta12
[2026.10-beta11]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta11
[2026.10-beta10]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta10
[2026.10-beta9]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta9
[2026.10-beta8]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta8
[2026.10-beta7]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta7
[2026.10-beta6]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta6
[2026.10-beta5]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta5
[2026.10-beta4]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta4
[2026.10-beta3]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta3
[2026.10-beta2]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta2
[2026.10-beta1]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.10-beta1
[2026.9-beta11]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta11
[2026.9-beta10]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta10
[2026.9-beta9]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta9
[2026.9-beta8]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta8
[2026.9-beta7]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta7
[2026.9-beta6]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta6
[2026.9-beta5]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta5
[2026.9-beta4]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta4
[2026.9-beta3]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta3
[2026.9-beta2]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta2
[2026.9-beta1]: https://github.com/Optic00/ha-opti-akkusteuerung/releases/tag/2026.9-beta1
