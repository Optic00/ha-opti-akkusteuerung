## Steuerung und Schreibschutz

> **Achtung: aktive Akkusteuerung.** Bei freigegebenen Schreibzugriffen beeinflusst
> Opti Akku das Lade- und Entladeverhalten. Falsche Einstellungen oder Fehler
> können zusätzliche Stromkosten, unerwünschten Betrieb oder Schäden verursachen.
> Herstellervorgaben beachten und vor der Freigabe andere schreibende Steuerungen
> deaktivieren. Shadow bleibt strikt lesend. Dieser Hinweis ist keine Zusicherung
> eines vollständigen Haftungsausschlusses.

### Strikt lesender Shadow-Test

Bei einer neuen Einrichtung ist **Shadow-Modus** vorausgewählt. Dieser
Eintrag kann grundsätzlich keine Modbus-Schreibbefehle senden, auch keine
Pause beim Beenden. Die Sperre gilt zusätzlich im Gerätetreiber. Es gibt
keinen Schalter zur Schreibfreigabe; über die Optionen lässt sich die Sperre
nicht aufheben. Für einen späteren schreibenden Betrieb ist ein neuer,
ausdrücklich dafür angelegter Eintrag erforderlich.

Für einen Vergleich neben einer bestehenden Steuerung:

1. Shadow-Modus bei der Einrichtung eingeschaltet lassen. Die bisherige
   Steuerung bleibt aktiv, die Single-Writer-Bestätigung bleibt aus.
2. Quellen und Strategieparameter passend zur bestehenden Steuerung einstellen.
   Optional deren Modus-Entität als Vergleichsquelle auswählen.
   Den Schalter **Strategie berechnen** der Shadow-Instanz einschalten, damit sie echte
   Entscheidungen berechnet. Dies erteilt im Shadow-Modus keine Schreibrechte.
3. Auf der Geräteseite **24-Stunden-Test starten** drücken.
4. **Shadow-Aufzeichnung** zeigt Status, Start, feste Deadline, Stichproben,
   Quellenfehler, Abweichungen, Einstellungsänderungen und Beobachtungslücken.

Die Aufzeichnung schreibt höchstens alle 15 Sekunden eine Stichprobe in
`<config>/opti_akku_shadow/<Sitzungs-ID>.jsonl`. Diese privaten Betriebsdaten
gehören nicht ins Repository und liegen nicht unter `www`. Jede neue Sitzung
bekommt eine eigene Datei; erneutes Drücken während einer laufenden Sitzung
verlängert sie nicht. Ein HA-Neustart erhält die ursprüngliche Deadline. Mit **Shadow-Test beenden**
lässt sich die Aufzeichnung vorzeitig beenden; der Eintrag bleibt lesend.

Die Journaldateien werden nicht automatisch gelöscht und können in HA-Backups
enthalten sein. Nach Auswertung nicht mehr benötigte Sitzungen gezielt im
privaten Verzeichnis entfernen; niemals eine laufende Aufzeichnung löschen.

Nach 24 Stunden endet nur die Aufzeichnung. Die Integration bleibt strikt
lesend. `completed` bedeutet Fristende, nicht lückenlose Datenabdeckung.
Abweichende Modi sind zunächst Vergleichsbefunde: Die neue Instanz muss
Mittelwerte und Hysterese erst aufbauen und übernimmt alte Helferzustände
nicht automatisch. Ein Shadow-Test belegt keine physische Wirkung der
Schreibregister und ersetzt keinen späteren begleiteten Schreibtest.

### Passiver Vergleich während der aktiven Steuerung

Auch ein Standard-Eintrag kann mit **24-Stunden-Vergleich starten** ein
privates Journal führen. Die laufende Steuerung bleibt unverändert aktiv.
Start und Stopp verändern weder Schreibfreigabe noch Strategie und lösen
keine zusätzlichen Gerätebefehle aus. **Status des 24-Stunden-Vergleichs** zeigt den
Aufzeichnungsstatus; **24-Stunden-Vergleich beenden** stoppt nur das Journal.

Die Aufzeichnung schreibt im Hintergrund. Solange ein Schreibvorgang läuft,
werden weitere Stichproben ausgelassen, damit die Steuerung weiter aktualisiert
werden kann. Die Zeitstempel zeigen diese Lücken; fehlende Werte werden nicht
nachgetragen. Start und Stopp warten auf einen noch laufenden Journalzugriff,
bevor die Sitzung gewechselt wird.
Solange ein Start oder Stopp läuft, wird eine weitere Aktion mit einem Hinweis
abgewiesen.
Bleibt die Festplatte dauerhaft hängen, können auch das Entladen und Neuladen
der Integration auf laufende Speicherzugriffe warten. Bei freigegebenen
Schreibzugriffen und erreichbarem, identifiziertem Gerät wird der Pause-Befehl
zuvor versucht. Das Warten bestätigt keine physische Wirkung dieses Befehls.

Zusätzlich zu Modus und Messwerten enthält jede Stichprobe ausgewählte
Refill-Prognosen, die Profilreife sowie aktive Werte, beobachtende Kandidaten
und ihre Differenzen. Die Kandidaten bleiben rein informativ. `read_only` und `observation_only`
in einer Journalzeile beziehen sich auf die Aufzeichnung; `entry_shadow_mode`
und `write_enabled` zeigen separat, ob der Eintrag steuern darf. Fehlende oder
historisch ersetzte Profilwerte sind kein Beleg für eine belastbare Reserve.

Der Vergleich ist nur aussagekräftig, wenn die Referenz-Entität weiterhin von
einer laufenden Entscheidungslogik gesetzt wird. Ist die alte Automation
abgeschaltet, bleibt der Helfer stehen und jede Abweichung ist bedeutungslos.
Ändert sich die Referenz während der Sitzung nie, obwohl Opti Akku mindestens
dreimal den Modus wechselt, zeigt der Status `reference_static: true`; die
Diagnose übernimmt diesen Hinweis.

Für diese Aufzeichnung gelten dasselbe private Verzeichnis, die feste
24-Stunden-Frist und die Hinweise zu Datenlücken und Datenschutz wie beim
Shadow-Journal. Sie startet nur auf ausdrücklichen Knopfdruck. Ein vollständiger
Lauf belegt noch keine Einsparung oder physische Wirkung der Steuerbefehle.

### Vom Shadow-Test zur aktiven Steuerung

Unter **Integration hinzufügen → Opti Akku** steht bei geladenen
Shadow-Einträgen **Shadow-Einstellungen für aktive Steuerung übernehmen** zur
Auswahl. Auch das Konfigurationsmenü eines Shadow-Eintrags erklärt diesen Weg
unter **Aktive Steuerung einrichten**.

1. Passenden Shadow-Eintrag auswählen und die Übernahme bestätigen. Der
   Assistent legt einen **neuen Standard-Eintrag** an. Der alte Eintrag wird
   weder entsichert noch gelöscht oder automatisch deaktiviert.
2. Die vorbelegten Quellen, Grenzen und Funktionen prüfen. Die Gerätekennung
   wird vor der Übernahme und beim Speichern erneut lesend geprüft. Ein
   vorhandener Standard-Eintrag für dasselbe Gerät verhindert ein Duplikat.
   Bei Huawei müssen zusätzlich die Steuerentitäten zugeordnet und die
   Temperaturquelle geprüft werden. Nach den Benachrichtigungen folgen die
   erweiterten Grenzen und alle bereits konfigurierten Zusatzfunktionen auf
   ihren vorhandenen Einstellungsseiten.
3. Die bisherige schreibende Steuerung deaktivieren und dies im letzten Schritt
   bestätigen. Erst dann lässt sich die Übernahme speichern. Anschließend am
   neuen Eintrag **Strategie berechnen**, **Betriebsart → Strategie** und bewusst
   **Schreibzugriffe freigeben** einschalten. Bei deaktivierter optionaler
   Strategie stattdessen eine verfügbare manuelle Betriebsart wählen.
4. Modus, Entscheidungsgrund, Befehlsnachweis und tatsächliche Akkuleistung beim
   ersten Schreibbetrieb beobachten. Ist kein weiterer Vergleich nötig, den
   alten Shadow-Eintrag deaktivieren, um zusätzliche Abfragen zu vermeiden.

Übernommen werden Verbindung, Quellen, aktuelle Einstellungen und konfigurierte
optionale Funktionen. Schreibfreigabe, vorübergehende Ladegrenzen-Übersteuerung,
manuelle Betriebsart, gelernte Profile und Aufzeichnungen werden **nicht**
kopiert. **Strategie berechnen** ist zunächst aus und kann im letzten Schritt
bewusst aktiviert werden; die Schreibfreigabe bleibt beim neuen Eintrag immer
aus. Neue Profile müssen sich erst aufbauen oder erneut importiert werden;
auch bisherige Strategie- und Balancing-Zustände bleiben beim Shadow-Eintrag.
Ändern sich Verbindung, gespeicherte Konfiguration oder andere feste
Einstellungen während der Einrichtung, muss die Übernahme neu gestartet
werden. Normale Strategieaktualisierungen des Ladepreises und Netzlade-Boosters
blockieren das Speichern nicht: Es gelten die im Assistenten angezeigten und
geprüften Werte. Bei deaktivierter Strategie wird die Tarifseite übersprungen;
der erfasste Netzlade-Booster wird trotzdem übernommen. Vor einer späteren
Strategieaktivierung die Tarifwerte prüfen. Nicht geladene Einträge zuerst
aktivieren und ihre Verbindung prüfen.

In Beta 6 und älter gibt es diese Einstellungsübernahme noch nicht. Dort ist
ein neuer Eintrag mit abgewähltem Shadow-Modus und manueller Eingabe der
Einstellungen erforderlich.

### Schreibender Betrieb

Die Strategieparameter werden über **Konfigurieren** gepflegt. Die zugehörigen
Zahl- und Konfigurationsschalter-Entitäten sind bei neuen Einträgen standardmäßig
deaktiviert und können bei Bedarf aktiviert werden. Die Vorgaben sind konservativ. Automatisches Netzladen und Balancing über das Netz sind bei neuen Einträgen
ausgeschaltet. **Reserveplanung mit Netzladen erlauben** aktiviert auch
preisabhängiges Vorladen und Laden bei negativen Preisen; es ist keine reine
Haltefunktion. Gespeicherte und ausdrücklich importierte Werte bleiben erhalten.

Beide Netzladefälle laden nur im günstigsten Fenster vor der nächsten Spitze:
Einstieg bis 0,5 ct/kWh über dem Horizont-Tief `min_preis_vor_peak_ct`. Läuft
`Akku Netzladen` bereits, hält das Fenster bis 1,5 ct/kWh über dem Tief. Diese
Hysterese verhindert, dass Viertelstundenpreise mit Schwankungen um bis zu
1 ct/kWh den Modus im Viertelstundentakt zwischen Vorladen und Reserve halten
umschalten. Peak-Vorladen findet außerdem nie in einem teuren Slot statt:
Bei Preisniveau EXPENSIVE oder VERY_EXPENSIVE oder wenn der laufende Slot selbst
zur Spitze zählt (Attribut `aktueller_slot_peak` der Peak-Reserve), ist es
gesperrt. Läuft die Spitze bereits, fehlt `min_preis_vor_peak_ct`; ohne diese
Sperre wäre das Fenster dann offen und der Akku könnte mitten in der Spitze
laden, obwohl Stunden später günstigere Preise folgen. Laden bei negativen
Preisen ist davon nicht betroffen.

Eine Spitze beendet das Fenster nur, wenn sich Vorladen für sie gegen das bis
dahin erreichbare Tief lohnt. Eine knappe Mini-Spitze am Abend (etwa 54,6 gegen
52,2 ct) lässt das Fenster offen, damit ein tieferes Nachttief dahinter zählt
(#276). Das gilt auch für das Laden bei negativen Preisen, das dasselbe Fenster
nutzt. Ohne gültiges Akkumodell endet das Fenster wie bisher an der ersten
Spitze. Der Rangschutz (`peak_rank`) rechnet sein mögliches Nachladen nach
derselben Fensterregel. Er stuft jeden Kandidaten-Slot aus dessen eigener
Stunde ein und zählt einen Slot, der dort selbst Spitze ist, nicht als
Vorladefenster. Laden unter der Einspeisevergütung bleibt dort möglich. Die
Wirtschaftlichkeit prüft er wie das Template am mit Last und Restdauer bis zum
Horizontende gewichteten Mittel der noch kommenden Spitzen. Die Sperre bei
Preisniveau EXPENSIVE oder VERY_EXPENSIVE bildet er nicht nach; der Rangschutz
bleibt eine Näherung.

Nur zur Beobachtung (Schattenwert, steuert nichts) zeigt die Peak-Reserve das
**Nachladetal**: das günstigste Nicht-Spitzen-Tief vor der nächsten Spitze, die
teurer ist als der laufende Slot (`nachlade_tal_preis_ct`,
`nachlade_tal_beginn`). `nachlade_tal_kwh` ist, was die Slots bis 2 ct über dem
Tief bei der eingestellten maximalen Ladeleistung laden könnten,
`nachlade_tal_bedarf_kwh` die Kernreserve über dem Mindest-SoC (vorsichtig,
nicht nur der Bedarf bis zum Tal). Der letzte Slot zählt nur bis
zum Horizontende.
`tal_entladen_schatten` ist an, wenn das Tal reicht und der laufende Preis die
Vorladeschwelle des Akkumodells gegen das Tal schlägt. Dann würde Entladen statt
Halten wahrscheinlich sparen. Ob die Leiter später danach entscheidet, hängt von
dieser Beobachtung ab (#276).

Peak-Vorladen muss sich außerdem rechnen. Der feste **Preisabstand für Netzladen**
(Standard 10 ct/kWh) bleibt als Mindestdifferenz zum Peak-Durchschnitt bestehen.
Zusätzlich muss der erwartete Spitzenpreis die Ladekosten samt Lade- und
Entladeverlusten und Zykluskosten decken:
`Spitzenpreis ≥ (Ladepreis / η_Laden + Zykluskosten + Marge) / η_Entladen`.
Als Spitzenpreis zählt der mit der erwarteten Last gewichtete Mittelpreis der noch
kommenden Spitzen-Slots (`peak_preis_kuenftig_ct` an der Peak-Reserve); bereits
abgelaufene Viertelstunden zählen nicht. Die Werte kommen aus dem Akkumodell
(`sensor.opti_battery_model`). Ohne eigene Annahmen gelten 90 % Lade- und
Entladewirkungsgrad, 3 ct/kWh Zykluskosten und keine Marge. Faustregel: Bis etwa
28 ct Ladepreis entscheidet wie bisher der feste Preisabstand, darüber die neue
Schwelle; sie verlangt je 10 ct höherem Ladepreis rund 2,3 ct mehr Abstand (bei
38 ct rund 12 ct, bei 48 ct rund 15 ct). Läuft `Akku Netzladen` bereits, darf der
Spitzenpreis bis zu 1 ct/kWh unter der Schwelle liegen, damit der Modus an der
Schwelle nicht im Viertelstundentakt wechselt. Eigene Werte unter **Konfigurieren →
Optionale Funktionen → Wirtschaftlichkeitsvergleich** verschieben die Schwelle;
sind sie ungültig, findet kein Peak-Vorladen statt, bis sie korrigiert sind. Ob und
warum Vorladen wirtschaftlich zulässig ist, zeigt der Reserveplan unter `precharge`.

Peak-Vorladen lädt nur, was die PV bis zur Spitze nicht selbst liefert. Die
Peak-Reserve rechnet dafür den erwarteten PV-Überschuss bis zum Beginn der ersten
Spitze: Solcast-P10 je Halbstunde abzüglich der Stundenlast, begrenzt auf die maximale
Ladeleistung und mit dem Ladewirkungsgrad des Akkumodells. P10 statt Median, weil
der Median an trüben Tagen deutlich zu hoch liegen kann. Aus dem Netz geladen wird
nur bis zum **Vorladeziel** (`vorlade_ziel_soc` an der Peak-Reserve, im Reserveplan
`precharge_target_soc`): Reserve minus diese PV. Die Peak-Leiter hält weiter die
volle Reserve; die PV lädt sie bis zur Spitze auf. Fehlt eine Solcast-Prognose mit
Intervallen, zählt keine PV und es wird wie bisher bis zur Reserve vorgeladen.
Halbstunden ohne Prognose zählen mit 0; bei mehreren Prognosequellen gilt die, die am weitesten reicht. Zusätzlich lädt Peak-Vorladen nicht aus dem
Netz, solange tagsüber die PV gerade mehr als 50 W über dem Hausverbrauch liefert
oder überhaupt Strom ins Netz eingespeist wird
(`binary_sensor.opti_vorladen_pv_ueberschuss`, Ein nach 60 s, Aus nach 5 min).
Die 50-W-Totzone fängt Messversatz zwischen Netz- und Akkumessung ab; ist dieser
Versatz größer als 50 W, kann das Vorladen tagsüber gesperrt bleiben.
Fehlen Netz- oder Akkumesswerte, ist Peak-Vorladen tagsüber ebenfalls gesperrt.
Nachts (`sun.sun` unter dem Horizont) sperrt der Sensor nur bei mehr als 100 W
Einspeisung; Messversatz und Zählerrauschen bleiben dort ohne Wirkung. Die
Ausverzögerung von 5 Minuten gilt auch beim Übergang zur Nacht. Die PV-Prognose wird bis 37 Stunden im Voraus gelesen.

In teuren und sehr teuren Preisphasen entlädt der Akku bei Hausbedarf. Tagsüber
setzt die Strategie dafür „Akku Dynamisch“ statt „Akku nur Entladen“, solange
**PV-Überschussladen erlauben** eingeschaltet ist und der Ladedeckel nicht
erreicht ist. So geht Solarüberschuss während einer Abendspitze in den Akku
statt ins Netz. Nachts bleibt es bei „Akku nur Entladen“.

Tagsüber leert ein guter Tages-Score (über 2) den Horizont der Peak-Reserve,
weil PV den Akku bis zum Abend wieder füllen soll. Das gilt nur, solange noch
mindestens drei Stunden bis Sonnenuntergang bleiben. Bei fast vollem Akku ist
der Score auch kurz vor Sonnenuntergang hoch, weil kaum noch Ladebedarf
besteht; ohne diese Grenze ignorierte die Reserve eine Abendspitze am frühen
Winterabend. Danach und bei fehlendem Sonnenuntergang gilt der normale
Nachthorizont bis zum nächsten Sonnenaufgang.

Die prognose- und SoC-abhängige Ladedrossel (schonendes Laden an guten Tagen)
wird bei PV-Spitzen gelöst: Ist **PV-Überschussladen erlauben** eingeschaltet,
steht die Strategie auf „Akku Dynamisch“ oder „Akku nur Laden“ und gingen mehr
als 200 W Überschuss vor dem Akku ins Netz (Einspeisung − Netzbezug +
Akkuleistung), lädt der Akku unter 85 % SoC mit **Max. Ladeleistung**. Die
Freigabe hält, solange der SoC unter 87 % liegt; verschwindet der Überschuss,
endet sie erst nach 60 Sekunden durchgehend ohne Überschuss, damit kurze
Wolkeneinbrüche keine Schreibsequenzen am Wechselrichter auslösen. Den
Halte-Zustand führt der Binärsensor **Opti PV Spitze** (Attribut
`kein_ueberschuss_seit`); die geplante Ladeleistung zeigt im Attribut
`drossel_frei`, ob die Freigabe gerade wirkt. Temperaturgrenzen, Balancing-Taper
und die manuelle Ladegrenze bleiben davon unberührt und sperren sofort; fehlen
Einspeise-, Bezugs- oder Akkuleistung, Temperatur oder SoC, fällt der
Binärsensor sofort auf `off` und verwirft den Timer. Nach einem Neustart oder
einer Wiederherstellung älter als 90 Sekunden braucht die Freigabe einen neuen
vollen Einstieg. Ist er jünger, gilt ein wiederhergestellter Halte-Zustand
weiter, bis die reguläre Rücknahmebedingung erfüllt ist. Im Modus „Akku Netzladen“ gilt die Freigabe nie,
damit Netzladen nicht mit Maximalleistung aus dem Netz zieht. Schalten
Arbitrage-Halten oder die Auto-Vorbereitung nachträglich auf „Akku nur Laden“
oder „Akku Dynamisch“, hebt die Steuerung die Drossel unter denselben
Bedingungen ebenfalls auf (Hinweis `PV-Spitze` in `charge_power_limits`).
Eine eingetragene [Ladekurve](configuration.md#ladekurve-am-ladeende) hebt die
Freigabe nicht auf; sie bleibt als Obergrenze wirksam.

Die eigentliche Steuerung hat drei getrennte Ebenen:

1. Der Schalter **Strategie berechnen** ist die Hauptfreigabe für die Steuerung,
   einschließlich der manuellen Modi. Ist er aus, gilt immer Pause.

2. In den Integrationsoptionen muss bestätigt werden, dass keine zweite
   Steuerung parallel auf den Wechselrichter schreibt.
3. Erst der Schalter **Schreibzugriffe freigeben** erlaubt Modbus-Schreibzugriffe.

Die automatische MinSOC-Regel sperrt Entladung bei oder unter dem eingestellten
Minimum. Nach diesem Eintritt hält sie den Schutz bis drei Prozentpunkte darüber;
bei engem Abstand zum Maximum wird das Band auf den halben Abstand begrenzt.
Bei MinSOC 10 % gibt sie also ab 13 % wieder frei. Der eigene Schutzzustand bleibt
über Neustarts und ungültige SoC-Messungen erhalten. Ein Wechsel dieses
Schutzes (wie auch von PV-Spitze, Ladedeckel und langem Peak-Horizont) wird
sofort gespeichert; übrige Routinezustände (Zähler, Berichte) schreibt Opti
Akku einmal pro Minute. Ein geordneter Stopp oder HA-Neustart speichert
sofort, ein harter Absturz verliert höchstens die letzte Minute davon.
Bewusste Aktionen wie Schreibfreigabe, Einstellungen oder Pause speichern
weiterhin direkt. Änderungen der Min-/Max-Grenzen
setzen den Haltezustand zurück; liegt der SoC über dem neuen Minimum, wird
der Schutz freigegeben. Andere Gründe für „Akku nur Laden“ aktivieren ihn nicht.
Zulässiges Peak-Vorladen und Netzladen unter der Einspeisevergütung haben auch
bei oder unter MinSOC Vorrang, denn „Akku Netzladen“ entlädt nicht. Ein leerer
Akku kann so vor einer Preisspitze günstig nachladen. Meldet der
Wechselrichter dabei `not_ready` (bei SMA-Hybridgeräten nachts mit leerem Akku
üblich), wird dieses Netzladen nicht geschrieben: Die Bereitschaftssperre gilt
unverändert, der Befehl folgt erst nach `ready`. Netz-Balancing ist nur
innerhalb des Haltebandes möglich; bei oder unter MinSOC behält die
Entladesperre dort Vorrang. Die Schutzregeln der manuellen Modi gelten separat weiter.
Der Schutz im Halteband hat wie die harte MinSOC-Regel Vorrang vor der
PV-Vorbereitung fürs Auto. Dadurch kann der Hausakku während einer Autoladung
Solarüberschuss aufnehmen, bis die Freigabegrenze erreicht ist.
Ab `maxsoc` folgt statt „Akku nur Laden“ eine Pause, damit der Entladeschutz den
Akku nicht darüber hinaus lädt. Unter `maxsoc` lädt er wieder; die Hysterese des
Ladedeckels gilt hier nicht, weil der Akku sonst bei engem Min-/Max-Bereich in
der Pause festhinge. Das gilt auch für die Zellspannungs-Reserve. Fälliges
PV-Balancing und das Balancing-Haltefenster dürfen weiter über `maxsoc` laden.

Optional ergänzt eine Zellspannungs-Reserve den MinSOC-Schutz, weil der SoC unten
um mehrere Prozentpunkte driften kann und das BMS bei etwa 2,8 V Zellspannung
abschaltet. Dafür die Quelle „Niedrigste Zellspannung“ (Balancing-Gruppe, Volt
oder Millivolt) angeben und `input_number.opti_zellspannung_reserve_v` auf 0 (aus)
oder 2,90 bis 3,10 V setzen; empfohlener Start sind 3,00 V. Als Quelle eignet sich
nur ein schnell aktualisierter Sensor (z. B. ein BMU-Wert im Takt von etwa 30 s),
kein 10-Minuten-Detailwert; Werte älter als 180 s gelten als veraltet.
Erreicht die niedrigste Zelle unter Last mindestens 60 Sekunden lang die Reserve
(damit Lastspitzen nicht auslösen), gilt der Schutz wie bei MinSOC („Akku nur
Laden“, Grund „Zellspannungs-Reserve“). Er endet, sobald die niedrigste Zelle
0,20 V über der Reserve liegt, praktisch beim ersten Nachladen. Eine erhöhte
Reserve erhält das Halten; eine abgesenkte Reserve oder Reserve 0 beendet es.
Fällt die Quelle während des Haltens aus, bleibt der Schutz bestehen; ein neuer
Einstieg braucht immer einen gültigen Wert. Ohne Quelle oder mit Reserve 0
(Standard) entscheidet nur die SoC-Regel wie bisher. SoC- und Zellspannungs-Schutz
halten unabhängig voneinander; das Attribut
`ausloeser` des Schutzes nennt `soc`, `zellspannung`, `beide` oder `aus`.

Die Zellspannungs-Reserve gilt auch für manuelle Entlademodi, einschließlich
„Akku Automatisch“, und bei deaktivierter Strategie. Ohne Strategie laufen
die 60-Sekunden-Entprellung und das Halten unabhängig von den Strategie-Timern.
Ein aktiver manueller Zellschutz wird sofort gespeichert und bleibt über
Neustarts erhalten; nur eine noch laufende Entprellung beginnt danach neu.
Bei aktiver Strategie sperren ein unbekannter Schutzzustand oder ein aktiver
Schutz ohne gültigen `ausloeser` ebenfalls die manuelle Entladung, wenn die
Reserve größer als 0 ist. Der Auslöser `soc` allein bleibt dem separaten
manuellen SoC-Schutz zugeordnet.

Eine Änderung von `input_number.opti_balancing_done_soc` setzt die bisherigen
Balancing-Bestätigungsminuten zurück. Für den Abschluss müssen erneut 30
Minuten am neuen Ziel bestätigt werden; unter 100 % muss der SoC über dem Ziel
liegen, bei einem Ziel von 100 % genügt das Erreichen von 100 %.

Die Bestätigung während der Einrichtung aktiviert keine Schreibzugriffe. Bei
einem neuen Setup ist die Schreibfreigabe aus. Eine gespeicherte Freigabe wird
nur bei aktivierter Strategie, unveränderter Gerätebindung und gültigen gespeicherten
Einstellungen wiederhergestellt, solange die Single-Writer-Bestätigung weiter gesetzt ist.

Bei aktivierter Strategie stehen für SMA über **Betriebsart** `Strategie`
und neun manuelle Modi zur Auswahl. Ohne Strategie ersetzt **Beobachtung** (Select-Rohwert `observation`) den
Strategiemodus; Dynamisch und berechnetes Netzladen entfallen:

- Akku Automatisch
- Akku schnell Laden
- Akku schnell Entladen
- Akku Pause
- Akku nur Laden
- Akku Netzladen
- Akku nur Entladen
- Akku Dynamisch
- Akku 0.2C Laden

Ein erzwungener manueller Modus wird nach einem Neustart nicht fortgesetzt.
Ohne aktivierte Strategie wird auch die Schreibfreigabe nicht wiederhergestellt.
Zuerst wieder einen manuellen Modus wählen, dann die Schreibfreigabe setzen.

Ausnahme ist das Neuladen, das Home Assistant etwa 30 Sekunden nach dem
Aktivieren einer standardmäßig deaktivierten Opti-Entität ausführt. Dabei bleiben
manueller Modus, Schreibfreigabe und die prognoseunabhängige Ladegrenze erhalten.
Beim Entladen schreibt Opti Akku trotzdem kurz „Akku Pause“. Die Übernahme
entfällt, wenn diese Pause nicht bestätigt wurde, sich Verbindung oder Quellen
geändert haben oder der Eintrag zwischendurch deaktiviert wurde. Ein manuelles
„Neu laden“ bis 90 Sekunden nach dem Aktivieren einer Entität behält den Modus
ebenfalls.

Vor jeder Steuerungsbewertung müssen die Profilprüfung und aktuelle Messungen erfolgreich
sein. Ohne lesbare Seriennummer bleibt die Schreibfreigabe gesperrt. Bei SMA STP SE
prüft Opti Akku die Geräteidentität (Gerätetyp, Modell, Seriennummer) in jedem Abruf.
Meldet ein SMA-Identitäts- oder Messregister einen einzelnen Modbus-Fehler, liest
der Treiber genau dieses Register sofort ein zweites Mal. Werte aus früheren Abrufen
werden nie weiterverwendet. Scheitert auch der zweite Versuch, fehlt der Wert, und
es gilt die Pause wie bisher (etwa ohne gültige Ein-Wechselrichter-Bilanz,
SoC, Batterietemperatur oder Batterieleistung; ohne Seriennummer geht die
Verbindung auf `offline`). Verbindungsfehler, Zeitüberschreitungen und vertauschte
Antworten, nach denen die Modbus-Bibliothek die Verbindung trennt, werden nicht
wiederholt, sondern wie ein Verbindungsfehler behandelt.
Nach dem Wechsel in **Akku Dynamisch** begrenzt der SMA-Treiber die Ladeleistung
330 Sekunden lang auf höchstens 500 W. Folgt auf Dynamisch nur eine Pause von
weniger als 60 Sekunden (etwa eine kurze Schutzpause), läuft diese Begrenzung ab
ihrem ursprünglichen Beginn weiter, statt neu zu starten. Nach einer längeren
Pause, einem anderen Modus dazwischen, einer Sicherheits-Pause nach einem
Schreibfehler sowie nach jedem Neustart oder Neuladen der Integration beginnt sie
neu.
Aktualisiert sich während einer Erneuerung des bereits aktiven Modus nur eine
Prognose, die Preisreihe oder der Tibber-Cache, schreibt Opti Akku die Erneuerung
zu Ende und bewertet danach neu; eine Sicherheits-Pause entsteht dadurch nicht.
Sicherheitsgrenzen für SoC, Messwerte und Quellen gelten auch im
manuellen Betrieb.

Manuelles Laden ist zusätzlich unter 5 °C und ab 50 °C gesperrt. Das ist eine
konservative Bediengrenze dieser Integration, keine zugesicherte
Herstellergrenze. Die automatische Strategie behält ihre ursprüngliche
Temperaturabsenkung und Ladeabschaltung bei. Bei manueller Automatik oder
Dynamik bleibt an einer SoC- oder Temperaturgrenze die zulässige Gegenrichtung
aktiv. Treffen Entlade- und Ladesperren zusammen, folgt Pause. Eine EV-Sperre
überstimmt weder die Temperaturgrenze noch Max-SoC.

Max-SoC begrenzt auch alle manuellen Lademodi. Wer manuell darüber hinaus laden
will, hebt Max-SoC vorübergehend an (Entität „Maximaler Ladestand“ oder
„Konfigurieren → Akku“). Der Grund nennt Grenze und Freigabeschwelle, etwa
„Max-SoC 95 % sperrt Ladung (frei ab 92 %)“.

Ab 45 °C begrenzt die berechnete Ladeleistung auch manuelle Schnell- und
0.2C-Vorgaben. Manuelle SoC-Sperren lösen sich erst mit bis zu drei
Prozentpunkten Abstand zur Grenze; bei engem Min-/Max-SoC-Bereich beträgt
der Abstand höchstens die Hälfte dieses Bereichs. Die SoC-Sperren gelten für
die laufende manuelle Sitzung: Ein Moduswechsel, ein geänderter Min- oder
Max-SoC sowie Neustart und Neuladen setzen sie zurück; sie werden sofort aus
dem aktuellen SoC neu bestimmt. Nicht konfigurierte EV-Ladepunkte beteiligen sich
nicht an der Entladesperre; fehlende Daten eines konfigurierten Ladepunkts
halten eine bereits aktive Sperre weiterhin fest. Optional kann je Ladepunkt
der evcc-Binärsensor `smart_cost_active` ausgewählt werden. Dann sperrt auch
aktives Laden im Modus `pv` (evcc vor 0.316) oder `smart` (ab 0.316) die
Entladung, solange Smart Cost aktiv ist. Normales PV-Laden ohne aktives Smart
Cost sperrt nicht. Fehlt der konfigurierte Smart-Cost-Wert während eines
erkannten Ladevorgangs in einem dieser Modi oder meldet
die Quellintegration ihn als unbekannt oder nicht verfügbar, gilt der Ladepunkt
als unverfügbar. Die Automatik hält dann eine
bereits aktive Sperre; in manueller Betriebsart wird die Entladung
vorsorglich gesperrt, bis die Quellen fünf Minuten lang gültig sind und keine
Schnellladung melden. Das gilt mit und ohne eingeschaltete Strategie.
Die Modi `now` und das ältere `minpv` sperren bei aktivem Laden weiterhin
unabhängig von der optionalen Smart-Cost-Quelle. Die neue evcc-Option
`alwaysCharge` innerhalb von `smart` wird ohne eigene HA-Quelle nicht erkannt:
Sie sperrt die Hausakku-Entladung nur bei aktivem Smart Cost. Wer unabhängig
davon eine Entladesperre braucht, verwendet `now`. Unbekannte Moduswerte gelten
als unverfügbar und lösen keine neue automatische Sperre aus. In manuellen
Betriebsarten wird die Entladung bei fehlendem Modus vorsorglich gesperrt.
Modus, Ladestatus und Smart Cost bleiben gültig, solange die Quellintegration
keinen ungültigen Zustand meldet. Deshalb muss die Integration oder MQTT-Bridge
einen Verbindungsausfall an Home Assistant weitergeben: als `unavailable`, über
ein Verfügbarkeitstopic oder mit `expire_after`.

Der Ladedeckel sperrt ab `maxsoc` weiteres Laden und bleibt mit drei
Prozentpunkten Hysterese aktiv. Ohne weitere Sperre bleibt Entladen erlaubt.
Trifft der Ladedeckel auf einen Reserve-Haltefall oder die aktive
EV-Schnelllade-Sperre, setzt die Strategie stattdessen Pause. So entlädt sie den
Akku nicht selbst unter den Ladedeckel, um ihn anschließend wieder bis zur
Reserve zu laden. Als Reserve-Haltefall gilt nur, was die Peak-Leiter an dieser
Stelle auch halten würde: L3 (teurer Slot, SoC höchstens an der Reserve für
sehr teure Slots, ausreichender Halte-Spread), L4 (Preis höchstens NORMAL, SoC
höchstens an der Gesamtreserve) oder die Extrempreis-Reserve. L3 und L4 nutzen
das Halteband von 2 Prozentpunkten im Modus „Akku nur Laden“ und in der vom
Ladedeckel selbst gehaltenen Pause (aktiver Ladedeckel mit unverändertem
`maxsoc`; eine Pause aus anderem Grund erhält kein Band); dasselbe Band gilt dann auch für die
vorgelagerte L2-Entladung. Die Extrempreis-Reserve gewährt ihr Band weiterhin
nur im Modus „Akku nur Laden“; in der Deckel-Pause kann sie daher knapp über
der Reserve abfallen, und L1 entlädt bis zur Reserve. Liegt der SoC deutlich
über der benötigten Reserve, bleibt Entladen erlaubt, bis die Reserve erreicht
ist. Die geplante Entladung während eines teuren Peak-Fensters
bleibt davon unberührt.
Ein fälliger Balancing-Zyklus hat weiterhin Vorrang und darf den Akku gezielt
bis 100 Prozent laden.

Tagsüber hält der Balancing-Watchdog „Akku nur Laden“ (PV-Vollladung) nur, wenn
die PV-Prognose den Vollstand erreichbar macht: Der prognostizierte
PV-Überschuss bis Sonnenuntergang (`pv_surplus_kwh` von
`sensor.opti_forecast_score`, mit dem eingestellten Prognose-Optimismus) muss
die Energie bis 100 Prozent (`needed_full_kwh`) decken. Hat die Prognose das
Tor heute geöffnet, bleibt es bis 80 Prozent dieses Bedarfs offen, damit
Prognose-Updates nicht flattern. Ein kurzer Prognoseausfall behält diesen Tag. Liegt der SoC
bereits über dem Done-SoC (die 30-Minuten-Bestätigung läuft), hält der
Watchdog unabhängig von der Prognose, damit der Abschluss nicht abbricht. Nach
einem bestätigten Abschluss bleibt er bis zum Ende des Haltetags „aus“ (weder
PV-Vollladung noch Netzladen), auch wenn eine hohe Zellspreizung ihn weiter
fällig hält. An dunklen Tagen bleibt der
Watchdog „aus“ (Grund „warte auf PV-Tag“), die übrige Strategie darf entladen, und mit eingeschaltetem
`input_boolean.opti_balancing_netzladen` nutzt der Watchdog auch tagsüber ein
Netzfenster nach denselben Regeln wie nachts. Ist keine Tagesprognose
konfiguriert, hält er wie bisher ohne Tor. Fällt eine konfigurierte Prognose aus
oder fehlt der Sonnenuntergang, bleibt das Tor zu; nur ein heute schon
geöffnetes Tor hält weiter. Ab Intervall plus Karenz Tagen ist der Zyklus
überfällig: Dann hält der Watchdog tagsüber wieder ohne Tor, damit der Abschluss
nicht unbegrenzt aufgeschoben wird. Das Attribut `pv_gate` zeigt `offen`, `zu`, `ueberfaellig`,
`halten (Abschluss laeuft)`, `abgeschlossen`, `keine Prognose`,
`Prognose ausgefallen, offen`, `Prognose ausgefallen, zu`, `nicht faellig` oder nachts
`nacht`; `pv_gate_tag` nennt den Tag, an dem die Prognose das Tor geöffnet hat.
Mit einer konfigurierten positiven Mindestladeleistung kann „Akku nur Laden“
weiterhin etwas Netzstrom ziehen.

Die optionale **Balancing-Haltezeit** (`input_number.opti_balancing_haltezeit_h`)
verhindert danach ein sofortiges Entladen durch den Ladedeckel. Standard ist
0 Stunden (aus); einstellbar sind bis zu 6 Stunden in Schritten von 0,5 Stunden.
Nach dem bestätigten Abschluss (30 Minuten am Done-SoC-Ziel) hält „Akku nur Laden“
die Entladesperre aufrecht und erlaubt PV-Nachladen mit den bestehenden strengen
Balancing-Ladegrenzen (ab 96 % höchstens 0,02C, davor ab 92 % höchstens 0,05C).
Es wird kein Mindestladen aus dem Netz erzwungen. Ohne PV bezieht das Haus während
des Haltens seinen Bedarf jedoch aus dem Netz; dadurch können Stromkosten entstehen.
Das Fenster hält nur bei erkanntem Preisniveau VERY_CHEAP, CHEAP oder NORMAL.
Bei EXPENSIVE, VERY_EXPENSIVE oder fehlendem Preisniveau hält es nicht: Dann
entscheiden die nachfolgenden Regeln, meist der Ladedeckel mit Entladen. Das
Fenster selbst, seine Frist und der bestätigte Abschluss bleiben davon
unberührt. Ein vorzeitiges Ende anhand von BMS-Daten gibt es nicht.
MinSOC-Schutz, zulässiges Netzladen, Peak-Vorladen und Peak-Entladung haben standardmäßig Vorrang.

Die Option **Balancing-Halten vor Preisspitzen**
(`input_boolean.opti_balancing_halten_vor_peak`) ist standardmäßig aus. Eingeschaltet
gibt sie einem bestehenden Haltefenster Vorrang vor Peak-Entladung durch L1 und
L2, sofern der Balancing-Watchdog „aus“ und der aktuelle Preis
gültig und höchstens 60 ct/kWh ist. Bei höherem, fehlendem oder ungültigem Preis
gilt die bisherige Priorität. Die Option verlängert das Fenster nicht und holt
keine verdrängten Halteminuten nach. Sie erzwingt kein Netzladen; Schutzregeln,
die 90-%-SoC-Grenze sowie EV- und Extrempreis-Entladesperren bleiben wirksam.
Ohne PV kann der Vorrang vor Peak-Entladung die Netzkosten des Hauses erhöhen.

Das Haltefenster endet an einer festen Frist ab dem gespeicherten Abschluss.
Eine Änderung der Haltezeit während eines laufenden Fensters verschiebt dessen Ende;
Neustarts und SoC-Sprünge verändern es nicht. Bei SoC unter 90 % ist das Fenster
inaktiv; steigt der SoC wieder, kann es nur bis zur ursprünglichen Frist wirken.
Während der Haltezeit und am Kalendertag ihres Endes wird kein erneuter
Balancing-Abschluss bestätigt.
Deshalb kann „Tage seit 100 %“ am Endtag um eins steigen und das nächste Balancing
bis zu einen Tag früher fällig werden.
Fehlende Abschlussfreigabe, ungültiger oder zukünftiger Zeitstempel und ungültiger
SoC aktivieren kein Halten. Der abgeleitete Zustand
`binary_sensor.opti_balancing_haltefenster_aktiv` zeigt Ende, Restminuten und
Abschluss sowie bei SoC unter 90 % innerhalb der Frist den Abbruchgrund an.

Der Diagnosesensor **Befehlsnachweis** trennt drei Aussagen, die nicht
gleichgesetzt werden dürfen:

- **Adapterausführung abgeschlossen** bedeutet bei SMA nur, dass die
  Modbus-Schreibsequenz ohne gemeldeten Fehler beendet wurde. Die verwendeten
  BMS- und Sollwertregister werden nicht zurückgelesen.
- Bei Huawei werden verfügbare Steuerentitäten und der Forced-Status geprüft.
  Diese Rücklesung bleibt partiell, weil die TOU-Tabelle nicht unabhängig
  zurückgelesen werden kann.
- **Physische Wirkung** bleibt unbestätigt. Eine gemessene Akkuleistung oder
  das Ausbleiben einer Sperrverletzung beweist keine exakte Sollwertübernahme.

Eine Sperrverletzung liegt vor, wenn der Akku in **Pause**, **nur Laden**,
**Netzladen** oder **nur Entladen** länger als 30 Sekunden mit mehr als 200 W in
die gesperrte Richtung arbeitet. Bewertet wird nur ein bestätigt geschriebener
Befehl für genau diesen Modus, frühestens 10 Sekunden nach dem Moduswechsel.
Opti Akku erneuert die Sollwerte danach höchstens dreimal im Abstand von
mindestens 30 Sekunden. Hält die Verletzung an, bleibt die Meldung aktiv, und
es gilt wieder der reguläre Erneuerungsabstand von 120 Sekunden.

Ohne Moduswechsel schreibt Opti Akku einen Befehl vor Ablauf der regulären
Erneuerung nach 120 Sekunden nur neu, wenn sich ein tatsächlich wirksamer
SMA-Registerwert ändert. Der Vergleich nutzt dieselbe Registerabbildung wie die
Schreibfolge, einschließlich Begrenzung auf die Modellleistung und der
Einschwingbegrenzung in **Akku Dynamisch**. Deren Ende gilt als Änderung, sobald
es einen dieser Werte um mindestens eine Stufe ändert. Endet sie während eines
Schreibvorgangs, schreibt der nächste Zyklus einmal zusätzlich.
Leistungswerte zählen dabei in 50-W-Stufen; ob ein Lade- oder Entladefenster offen
oder geschlossen ist, zählt exakt.
Geschrieben wird immer der tatsächliche Wert. In **Akku Pause** löst etwa eine
geänderte Ladeleistung keine neue Schreibfolge aus. Bei Huawei führt weiterhin
jede Parameteränderung zu einem neuen Befehl.

Der ältere Sensor **Befehlsbestätigung** bleibt aus Kompatibilitätsgründen
erhalten. Sein Zustand **Kein offener Befehl** sagt nur, dass aktuell keine
Transaktion aussteht.

### SMA-Befehle prüfen

**Letzte SMA-Steuerwerte** zeigt die zuletzt durch den Modbus-Transport
quittierten Register und Werte als kompakten String, etwa `40151=803, 40793=0`.
Die Attribute enthalten die Registerfolge, den angeforderten Modus, den
Zeitpunkt der letzten quittierten Schreiboperation und den Ausführungsstatus.
Das ergänzt den bisherigen Sensor **Letzter Schreibzugriff**, der nur den
Zeitpunkt zeigt.

Eine vollständige Folge meldet `completed`. Nach Fehler oder Überholung kann
die Anzeige auch die quittierten Schreiboperationen des anschließenden
Pauseversuchs enthalten (`failed_safe_pause` bzw. `superseded_safe_pause`).
Scheitert dieser Versuch, bleiben nur die tatsächlich quittierten Teile mit
Status `failed` bzw. `superseded` sichtbar. Ein Timeout kann trotzdem am Gerät
angekommen sein; solche unbestätigten Schreiboperationen werden nicht als
quittierte Werte ausgegeben. Ohne neue quittierte Werte bleibt der vorherige
Nachweis mit seinem ursprünglichen Zeitpunkt stehen. Den aktuellen Fehler
zusätzlich unter **Letzter Fehler** und **Befehlsnachweis** prüfen.
Ein später bestätigter Schreibvorgang löscht unter **Letzter Fehler** nur Lese-,
Schreib- und Sperrverletzungsfehler. Ein überholter Befehl ohne bestätigten
Schreibvorgang löscht nichts. Warnungen beim Wiederherstellen nach einem
Neustart und nicht übernommene Einstellungen bleiben sichtbar, bis ein anderer
Fehler sie ersetzt oder die Integration neu geladen wird.

Die Anzeige ist **keine unabhängige Registerrücklesung** und kein Nachweis der
physischen Wirkung. Sie beginnt nach Neustart oder Neuladen leer; im Shadow-Modus
bleibt sie leer. Die detaillierten Attribute werden nicht mit jedem Abruf in
Recorder gespeichert. Bei Huawei bleibt der vorhandene Befehlsnachweis
maßgeblich, da dort über HA-Steuerentitäten statt direkt auf SMA-Register
geschrieben wird.

Die drei Nachweisstufen werden getrennt bewertet:

| Stufe | Belastbare Aussage | Derzeitiger SMA-Stand |
|---|---|---|
| Transport | Die vollständige Modbus-Schreibfolge endete ohne gemeldeten Fehler. | Als **Adapterausführung abgeschlossen** sichtbar. |
| Sollwertübernahme | Der Wechselrichter meldet den tatsächlich übernommenen Modus und Sollwert aus einer unabhängigen Quelle. | Nicht unterstützt. Die verwendete Registerfamilie wird nicht zurückgelesen. |
| Physische Wirkung | Eine frische Gerätemessung zeigt die erwartete Lade- oder Entladerichtung beziehungsweise den Stillstand. | Nur als Beobachtung prüfbar; kein Nachweis des exakten Sollwerts. Bei SMA nennt der Befehlsnachweis den Abschlusszeitpunkt des frischen Modbus-Lesevorgangs und den Ausführungszeitpunkt getrennt. Bei Huawei bleibt der Messzeitpunkt leer, solange der Gerätezeitpunkt der zugrunde liegenden HA-Entität nicht sicher weitergegeben wird. |

Ein begleiteter Hardwaretest soll deshalb Modell, Firmware, Ausgangs-SoC,
Modus, angeforderten Wert, Befehlsnachweis und die Akkuleistung aus einem
späteren erfolgreichen Geräteabruf gemeinsam festhalten. Der im
Befehlsnachweis enthaltene Leistungswert wurde vor dem Schreiben gelesen und
eignet sich dafür nicht. Zuerst **Akku Pause**, danach **Akku schnell Laden**
und **Akku schnell Entladen** mit kleinen Sollwerten in sicherem Abstand zu
Min- und Max-SoC prüfen. Bei **Akku Pause** soll die Akkuleistung nahe 0 W
liegen; Laden und Entladen sollen jeweils die passende Richtung zeigen. Die
Schalter **Strategie berechnen** und **Schreibzugriffe freigeben** sowie die
Single-Writer-Bestätigung in den Optionen müssen aktiv sein. Für einen
unbegrenzten Schnellladetest muss die Batterietemperatur mindestens 5 und
weniger als 45 °C betragen. Andere schreibende Steuerungen müssen aus sein und
ein lokaler Rückweg muss bereitstehen. Eine passende Leistungsrichtung belegt
nur die Wirkung dieses Versuchs;
BMS-Begrenzungen, Rampen, PV-Leistung und Hauslast können die Höhe verändern.

Für jede geprüfte Modell-/Firmwarekombination vor dem Versuch eine passende
Leistungstoleranz, Beobachtungsdauer und lokale Abbruchmöglichkeit festlegen.
Sollwertübernahme nur dann als geprüft festhalten, wenn eine unabhängige
Geräteanzeige oder Schnittstelle den übernommenen Modus und Wert bestätigt.
Fehlt diese Quelle, bleibt dieser Nachweis offen, auch bei passender
Leistungsrichtung. Ein stabiler Modus muss außerdem über mindestens zwei
tatsächlich ausgeführte Befehlserneuerungen beobachtet werden. Der reguläre
Erneuerungsabstand beträgt 120 Sekunden.

Die automatisierten Ausfalltests decken veraltete Daten vor und während einer
Schreibfolge, Abbruch und Zeitüberschreitung, fehlgeschlagene Bereinigung,
mehrfache Abbruchsignale, konkurrierende Befehle, Neuladen der Integration und
die Sperre nach einer Wiederverbindung bis zur erneuten Gerätebereitschaft ab.
Sie belegen das Verhalten des Adapters, nicht das Verhalten jeder
Wechselrichter-Firmware. Ein realer Kommunikationsabbruch während eines
Schreibvorgangs und die spätere Rückkehr zur Eigenregelung bleiben deshalb
getrennte Hardware-Abnahmen.

Bei SMA zeigt der Diagnosesensor **Wechselrichter-Bereitschaft** im Attribut
`inverter_status` den zuletzt gelesenen Betriebszustand aus Register 33003.
Nur die konfigurierten Betriebscodes (Standard 235 und 2119) gelten als
schreibbereit; jeder andere Wert ergibt `not_ready`. Fehlt der Wert oder ist
er ungültig, steht der Sensor auf `offline` und das Attribut ist leer. Nach
einer Störung meldet der erste gültige Betriebscode `recovering`, erst der
zweite `ready`. Das Attribut wird im
Verlauf gespeichert, damit sich eine nächtliche Bereitschaftsmeldung
nachträglich einem Gerätezustand zuordnen lässt.

Beim Ausschalten versucht die Integration, den Wechselrichter in Pause zu
setzen. Das ist ein Best-Effort-Vorgang. Hardware-, Netzwerk- oder
Protokollfehler können den Stopp verhindern. Dann bleibt die Pause offen: Der
Diagnosesensor **Ausstehende Pause** und eine Meldung zeigen sie an, auch nach
einem HA-Neustart. Opti Akku holt sie bei ausgeschalteter Schreibfreigabe nach,
sobald das Gerät wieder schreibbereit ist, bei SMA also nicht in der nächtlichen
Bereitschaft. Zwischen zwei Versuchen liegen mindestens zwei
Minuten; nach einem Neuladen oder Neustart beginnt diese Frist neu.
Voraussetzung sind dasselbe Gerät und die unveränderte Bestätigung, dass nur
Opti Akku schreibt. Wer stattdessen eine andere Steuerung einsetzen will, muss
diese Pause vorher abwarten oder die Bestätigung in den Optionen entfernen.
Wurde ein SMA-Wechselrichter ausgetauscht, wird die alte Pause nicht nachgeholt;
das alte Gerät dann selbst prüfen. Lässt sich die offene Pause keinem Gerät
zuordnen, bleibt sie angezeigt, bis die Schreibfreigabe erneut ein- und
ausgeschaltet wurde. Kann Home Assistant den Zustand nicht speichern, etwa bei
vollem Datenträger, erscheint eine Meldung: Eine wiederhergestellte Steuerung
sendet bis dahin keinen Befehl, und ein Ausschalten kann nach einem Neustart
verloren sein. Opti Akku wiederholt das Speichern in jedem Abruf. Auch eine bestätigte Pause ist
keine nachgewiesene dauerhafte Sperre. Ob und wann der Wechselrichter nach einem
Timeout oder HA-Ausfall seine Eigenregelung übernimmt, wurde nicht unabhängig
nachgewiesen. Der Diagnosesensor **Rückgabe an Gerätesteuerung** zeigt diese
fehlende Fähigkeit ausdrücklich als **Nicht unterstützt** an.

Die reale Ausfallabnahme umfasst getrennt das Ausschalten der Schreibfreigabe,
einen geordneten HA-Neustart sowie einen beaufsichtigten Kommunikations- oder
HA-Ausfall während aktiver Steuerung. Während HA nicht erreichbar ist, muss
die Gerätewirkung lokal beobachtbar bleiben. Je Versuch festhalten, ob und
wann der Akku pausiert, einen alten Sollwert weiterverfolgt oder in
Eigenregelung wechselt. Nach Wiederverbindung Geräteidentität, aktuelle
Messwerte und Bereitschaft prüfen; die vorherige manuelle Modusauswahl darf
nach einem HA-Neustart nicht wiederhergestellt sein.

Zum Abschluss neue Schreibzugriffe ausschalten, den tatsächlichen
Gerätezustand prüfen und den vorbereiteten Rückweg aus
[Migration und Rückweg](migration.md#rückweg) ausführen. Die bisherige
Steuerung erst wieder aktivieren, wenn kein neuer Writer mehr läuft; ihre
erwartete Wirkung anschließend erneut beobachten. Eine verbleibende
0-W-Begrenzung ist keine bestätigte Rückgabe an die Eigenregelung. Für Huawei
eine ausstehende Pause am bisherigen Gerätepfad abschließen, bevor die alte
Steuerung wieder schreibt. Zusätzlich die fortbestehenden TOU- und
Netzladeeinstellungen aus [Huawei-Steuerung](../HUAWEI_CONTROL.md) prüfen.

## Meldungen bei Quellenfehlern und Neustart

Quellen- und Verbindungsfehler müssen mindestens 60 Sekunden anhalten, bevor
eine Meldung entsteht. Solange derselbe Fehler besteht, erzeugen weitere
Abfragen keine erneute Meldung. Nach 60 Sekunden ohne Fehler wird der Vorfall
beendet. Schreibstillstand, Sperrverletzung und eine ausstehende Pause werden
ohne diese Wartefrist gemeldet; für den ersten Tibber-Abruf gilt die gesonderte
Startfrist.
Schreibstillstand bedeutet: bei freigegebenen Schreibzugriffen seit mehr als
240 Sekunden kein bestätigter Schreibvorgang. Die Frist läuft ab dem späteren
Zeitpunkt von letztem bestätigtem Schreibvorgang und Einschalten der
Schreibfreigabe; nach langer abgeschalteter Freigabe beginnt sie also neu.

Bricht der Steuerzyklus mit einem internen Fehler ab, bleibt der letzte Befehl
zunächst bestehen. Ein einzelner Ausreißer führt zu keinem Schreibzugriff und
keiner Meldung. Hält der Fehler 30 Sekunden an, schreibt Opti Akku bei
erteilter Schreibfreigabe „Akku Pause“, meldet einen internen Fehler und hält
die Pause, bis der Fehler 60 Sekunden lang nicht mehr aufgetreten ist. Die
Pause wird in dieser Zeit höchstens alle 120 Sekunden erneuert; scheitert sie,
folgen bis zu drei weitere Versuche im Abstand von 30 Sekunden, danach höchstens
alle 120 Sekunden, und zusätzlich meldet der Schreibfehler. Das gilt auch im
manuellen Modus, weil ohne Bewertung dessen Schutzgrenzen nicht prüfbar sind;
die manuelle Auswahl bleibt erhalten und gilt nach dem Vorfall wieder. Ist der
Wechselrichter nicht erreichbar oder nicht bereit, bleibt es beim letzten
Befehl; Verbindungsmeldung und nach 240 Sekunden der Schreibstillstand zeigen
das an, und sobald das Gerät wieder bereit ist, folgt die Pause. Ohne
Schreibfreigabe greift Opti Akku nicht ein und meldet nur. Der Diagnosesensor
**Aktiver Modus** zeigt in diesem Zustand „Akku Pause“; der Grund sagt, ob die Pause
bestätigt ist. Ursache und Typ stehen in `last_error` und im
Home-Assistant-Protokoll. Nach dem Vorfall beginnt in „Akku Dynamisch“ die
330-Sekunden-Begrenzung neu. Schließt ein Steuerzyklus 120 Sekunden lang gar
nicht ab, meldet ein unabhängiger Watchdog den hängenden Zyklus; schreiben kann
Opti Akku in diesem Zustand nicht.

Beim nativen Tibber-Preisbezug wartet Opti Akku, bis die Tibber-Integration
vollständig geladen und ihr Preisdienst verfügbar ist. Die Bereitschaft wird
bei regulären Aktualisierungen nach frühestens 15 Sekunden erneut geprüft,
ohne Tibber dabei aufzurufen. Je nach Terminierung kann ein weiterer Takt vergehen.
Auch wenn Tibber länger als fünf Minuten zum Starten braucht, beginnt der
Preisabruf danach automatisch; Opti Akku muss nicht neu geladen werden.
Nach einem tatsächlichen Abruffehler beträgt die Wartezeit weiterhin fünf
Minuten. Ohne gültige Preise bleibt die preisabhängige Strategie in Pause.
Für die Meldung fehlender Preise gilt beim Start weiterhin die sechsminütige
Startfrist.

Ist ausschließlich die optionale PV-Erzeugungsquelle ungültig und steht
`sun.sun` auf `below_horizon`, entfallen die HA-Störmeldung und der Push für
Quellenfehler. Der Fehler bleibt in der Diagnose sichtbar. Bei Tageslicht,
unbekanntem Sonnenstand oder weiteren Quellenfehlern gilt die Meldefrist von
60 Sekunden weiterhin. Steuerung und andere Alarme ändern sich dadurch nicht.

Meldet ein erreichbarer Wechselrichter nachts `not_ready` mit einem als
Standby belegten Rohstatus, während der SoC bei oder unter MinSOC liegt oder
der MinSOC-Schutz noch hält und weder PV noch Akku mehr als 50 W liefern,
wertet Opti Akku das als Standby mit leerem Akku (#103), nicht als Störung.
Fordert die Strategie in dieser Zeit Netzladen an, gilt die Ausnahme nicht:
Ein stillstehendes Gerät wäre dann ein Fehler, und das Ladefenster darf
nicht unbemerkt verstreichen.
Sicher ist das nicht: Der Code bedeutet bei SMA nur „Information liegt nicht
vor“. Ein Fehler, der denselben Code bei stillstehendem Gerät meldet, bliebe
bis zum Sonnenaufgang oder bis zur nächsten Aktivität verdeckt. Es entstehen dann weder HA-Störmeldung noch Push, und
der Schreib-Watchdog zählt diese Zeit nicht als Schreibstillstand. Der
Diagnosesensor **Wechselrichter-Bereitschaft** bleibt auf `not_ready` und
zeigt zusätzlich das Attribut `standby: night_empty` neben dem rohen
`inverter_status`; die Diagnose führt den Zustand unter `health.standby`.
Schreibzugriffe bleiben bis `ready` gesperrt. `offline`, `recovering`,
Tageslicht, ein nicht leerer Akku oder ein nicht belegter Rohstatus melden
weiterhin nach 60 Sekunden.

Als Standby belegte Codes stehen in `SMA_STANDBY_STATUS_CODES`
(`alerts.py`). Belegt ist bisher nur 16777213: Diesen Wert meldet ein STP SE in
Register 33003 nachts bei leerem Akku ohne Ertrag, im Normalbetrieb steht dort
235 (#103). Der Wert bedeutet bei SMA „Information liegt nicht vor“; er gilt
nur unter den oben genannten Bedingungen als Standby, in jeder anderen Lage
meldet er weiterhin als Störung.

Ein Neuladen der Integration oder HA-Neustart beginnt eine neue
Vorfallserkennung. Ein weiterhin vorhandener Quellenfehler kann deshalb nach
erneuten 60 Sekunden wieder melden. Häufige Neustarts können diese Meldungen
wiederholen. Der Shadow-Eintrag verschickt keine solchen Störungsmeldungen;
seine Fehler bleiben in den Diagnoseanzeigen sichtbar.

Ist **Strategie berechnen** aktiv und die Alleinsteuerung bestätigt, die
Schreibfreigabe aber 15 Minuten lang aus, meldet Opti Akku, dass der Akku nicht
gesteuert wird. Bei einem absichtlich lesenden 24-Stunden-Vergleich ist das
erwartet. Die Strategie muss für diesen Vergleich eingeschaltet bleiben.
Außerhalb eines solchen Vergleichs die Schreibfreigabe prüfen. Wer dauerhaft
nur beobachten will, schaltet die Strategie in den Optionen ab. Verwirft ein
Neustart eine zuvor aktive Schreibfreigabe, etwa wegen
geänderter Gerätebindung oder ungültiger gespeicherter Einstellungen, steht der
Grund im letzten Fehler, im Log und in der Diagnose unter
`write_restore_blocked`.

Bei unveränderten, aber gültigen Messwerten die
[Altersgrenze der Quelle](configuration.md#unveränderte-externe-messwerte-und-ausfälle)
prüfen. Die Einstellung 0 vertraut ihrer HA-Verfügbarkeit. Tatsächlich
fehlende oder nicht verfügbare Werte bleiben Fehler; ihre Zeitstempel müssen
nicht künstlich erneuert werden.

## Entscheidungen nachvollziehen

Warum die Strategie eine Betriebsart, einen Ziel-Ladestand oder eine
Ladeleistung gewählt hat, zeigen diese Entitäten.

- **Aktiver Modus**: Der Verlauf zeigt, wann die Betriebsart gewechselt hat.
- **Entscheidungsgrund**: der Grund als Text, ebenfalls mit Verlauf. Die
  Attribute nennen die interne Regel (`decision_id`), die Betriebsart nach
  Strategie und Auto-Vorbereitung (`engine_mode`) und Begrenzungen der
  Ladeleistung danach (`charge_power_limits`), etwa durch die
  Auto-Vorbereitung oder die Ladekurve (`Ladekurve ab 93 % SoC: Obergrenze
  aktiv (frei ab 91 %)`). Weicht der aktive Modus von `engine_mode` ab, hat eine
  Schutzregel oder die manuelle Auswahl übernommen. Bei ausgeschalteter
  Strategie steht dort `Beobachtung` und `decision_id` ist `unknown`.
- **Ziel-Ladestand**: Das Attribut `branch` zeigt das Verhältnis aus erwartetem
  PV-Überschuss bis Sonnenuntergang und Akkukapazität und die gewählte Stufe.
  `(gehalten)` bedeutet, dass die Hysterese die vorige Stufe hält, obwohl die
  aktuelle Rechnung eine andere ergäbe.
- **Geplante Ladeleistung**: Das Attribut `branch` zeigt Prognose-Score,
  SoC-Stufe, manuelle Ladegrenze, Temperaturdrosselung, die Obergrenze
  **Max. Ladeleistung**, die PV-Spitzen-Freigabe und die Balancing-Begrenzung,
  jeweils nur wenn sie greifen. Der Wert nach „Ergebnis“ ist die geplante
  Ladeleistung der Strategie, nicht die gemessene. Die Ladekurve und andere
  spätere Begrenzungen stehen in `charge_power_limits`.
- **Opti Strategie Vorschau** (standardmäßig deaktiviert): Der Zustand ist der
  Modus, den die Strategie wählen würde. Die Attribute enthalten Grund,
  Ziel-SoC, Scores und Preisniveau.

Die `branch`-Attribute zeigen nur den aktuellen Stand unter
**Entwicklerwerkzeuge → Zustände**. Sie werden nicht aufgezeichnet, weil sich
der Text mit jedem Prozentpunkt SoC ändert. Ein eigenes Entscheidungsprotokoll
gibt es nicht.

## Planer im Schattenbetrieb

**Opti Schattenplaner Horizont** (`sensor.opti_plan_shadow`, Diagnose,
standardmäßig deaktiviert) rechnet alle paar Minuten einen Plan über die
bekannten Strompreise (Rest heute, morgen sobald veröffentlicht, höchstens
36 h): Wann aus dem Netz laden, wann entladen, wann halten, damit die Kosten
aus Netzbezug, entgangener Einspeisung und Zyklen über den Horizont minimal
werden. Eingaben sind SoC, Kapazität und Grenzen der Anlage, die Preisreihe,
die Solcast-Intervallprognose (konservativ P10, nicht der Median; Idee aus
Issue #155) und das stündliche Lastprofil der Peak-Reserve, ersatzweise der
60-Minuten-Hausverbrauch oder der eingestellte Peak-Verbrauch.

Der Planer **steuert nichts**. Er zeigt als Zustand den Modus, den er jetzt
wählen würde, in der Sprache der Leiter (`Akku Netzladen`, `Akku nur Laden`,
`Akku Dynamisch`, `Akku nur Entladen`, `Akku Pause`). Fehlen Daten, bleibt
der Zustand `unknown` und das Attribut `detail` nennt den Grund
(`price_series`, `pv_forecast_stale`, `horizon_short`, …). Die Attribute
ändern sich mit jeder Auswertung und werden deshalb nicht aufgezeichnet; nur
der Zustandsverlauf landet im Recorder.

Zum Auswerten nach einigen Wochen:

- `deviation` und `totals`: Sekunden je Abweichungsart heute (`today`) und
  seit Beginn (`total`), zeitgewichtet. `planner_grid_charge` heißt: der
  Planer würde aus dem Netz laden, die Leiter nicht; `planner_hold`: der
  Planer würde Energie halten, wo die Leiter entlädt; `planner_discharge`
  umgekehrt; `indifferent`: kein Modus könnte Energie bewegen (Akku leer oder
  voll), zählt nicht als Abweichung; `ladder_unrated`: die Leiter steht in
  einem Modus außerhalb der Planer-Sprache (etwa `Akku Automatisch`,
  `Akku schnell Entladen` oder Beobachtung), auch das ist weder Einigkeit noch
  Abweichung; `other`: sonstige Abweichung zwischen zwei Planer-Modi.
  `today_disagreement_percent` und `total_disagreement_percent` fassen das
  zusammen, ohne `indifferent`- und `ladder_unrated`-Zeiten im Nenner. Vor
  dieser Aufteilung gespeicherte Zähler werden weiter geladen; ihre
  `other`-Sekunden können noch Zeiten mit solchen Leitermodi enthalten. `executable_mode` mit `planned_charge_w`/`planned_discharge_w`
  ist der Zug, der den Planfluss exakt reproduziert (auch Teilflüsse); der
  Zustand ist die gröbere Einordnung in die Leiter-Sprache.
- `expected_saving_eur`: erwartete Ersparnis des Plans gegenüber reinem
  Eigenverbrauch über den Horizont, mit denselben Prognosen. Das ist keine
  Ersparnis gegenüber der Leiter; die lässt sich nur im Replay bestimmen.
- `soc_target_next_hours`: geplanter SoC am Ende der nächsten zwölf Stunden,
  `first_grid_charge`: Beginn der ersten geplanten Netzladung.
- `terminal_ct_kwh`: Wert, den der Planer einer am Horizontende noch
  gespeicherten kWh beimisst (Anteil am mittleren Preis, gedeckelt auf die
  Kosten einer Nachladung in der günstigsten Stunde).

Die Rechnung läuft in einem Hintergrund-Thread; das Lösen (Hauptplan plus
Prüfplan der Variante B) hat zusammen ein Budget von 1 s, danach
`budget_exceeded`. Aufbau der Slots und Auswertung des Plans liegen außerhalb
(Millisekunden). Neu gerechnet wird höchstens alle zehn Minuten oder sofort,
wenn Preise, Prognose, Batteriegrenzen oder Planer-Optionen sich ändern;
reines Lastrauschen unter 50 W löst keinen neuen Plan aus.
Solange die Entität deaktiviert ist, wird nichts gerechnet und nichts
gespeichert.

Die Integration speichert Schnappschüsse der PV-Prognose (P10 und Median je
Stunde, so weit Solcast sie liefert) und der Preisreihe in
`.storage/opti_akku.<eintrag>.planner_history`, rollierend für 60 Tage. Ein
Eintrag entsteht nur, wenn sich Prognose oder Preisreihe geändert haben
(typisch ein Dutzend PV- und ein bis zwei Preis-Einträge am Tag); Zeitachsen
sind explizit (Startstunde plus Index, Preissegmente mit Rasterlänge), Lücken
bleiben erhalten. Gemessen im Test: 60 synthetische Tage mit 12 PV- und 2
Preisänderungen täglich ergeben rund 530 kB im
eingerückten Store-Format (Zahlenlisten sind als Strings kodiert); gespeichert
wird gebündelt spätestens 15 min nach einer Änderung. Die Datei bleibt lokal und ist der
Export für spätere Replays mit damals verfügbaren Prognosen; das Attribut
`forecast_history` zeigt Umfang, Zeitraum und Lesefehler. Ein defekter
Speicher stört weder Start noch Steuerung. Mit der Option
`planner.history_always: true` wird die Historie auch bei deaktivierter
Entität geschrieben (Standard aus).

Voraussetzung ist eine Solcast-Entität mit `detailedForecast` (halbstündlich)
oder `detailedHourly`; für das Quantil P10 muss `pv_estimate10` enthalten
sein, für den Median `pv_estimate`. Eine Stunde zählt nur, wenn ihre
Intervalle alle 60 Minuten abdecken (beide Halbstunden oder die volle
Stundenzeile); eine nur halb belegte Stunde ist eine Lücke, an der der
Planungshorizont endet, statt die halbe Energie zu lesen. Die Prognose muss
die aktuelle Stunde abdecken; als Alter gilt die letzte Zustandsänderung der
Entität (Grenze aus **Maximales Alter von Prognosen**, Standard zwölf
Stunden), was den tatsächlichen Abrufzeitpunkt bei Solcast nur annähert. Fehlt bei aktivem `grid_check_quantile` das Prüfquantil, gibt es
keine Netzladeempfehlung (`grid_check_p50_missing`).

Lade- und Entladewirkungsgrad des Planers kommen aus dem Akkumodell
(`sensor.opti_battery_model`, Standard je 90 %).
Ohne Oberfläche einstellbar über die Optionen des Eintrags: `planner.wear_ct_kwh`
(Zyklenkosten je entladener kWh; ohne Angabe aus dem Akkumodell, Standard
3,33 ct, also 2 × 1,5 ct Durchsatzkosten / 90 % Entladewirkungsgrad),
`planner.terminal_factor` (0,8),
`planner.quantile` (`p10`), `planner.min_benefit_ct` (Variante A: Plan nur,
wenn sein erwarteter Vorteil gegenüber Eigenverbrauch über den Horizont diesen
Betrag erreicht, sonst Eigenverbrauch; `plan_source` zeigt es) und
`planner.grid_check_quantile` (Variante B, z. B. `p50`: Netzladen nur, wenn
auch der Plan mit dem Median-PV netzlädt; `grid_check` zeigt das Ergebnis).

## Vergleich mit dem evcc-Optimizer

**Opti Schattenvergleich evcc-Optimizer** (`sensor.opti_evcc_comparison`,
Diagnose) stellt den Modus der Leiter neben den
Akku-Plan des evcc-Optimizers (ab evcc 0.318). Er **steuert nichts** und
schreibt nichts an evcc. Voraussetzung ist der eingeschaltete Optimizer in
evcc (**Konfiguration → Experimentell**, Sponsor-Token). Den Automatikmodus
von evcc braucht der Vergleich nicht. Steuert evcc den Akku selbst, darf
Opti Akku keine Schreibfreigabe haben.

Einrichtung unter **Erweitert und Diagnose → Mit evcc-Optimizer vergleichen**.
Der Sensor ist von Anfang an aktiv, zeigt ohne Quelle aber keinen Wert
(`status: not_configured`); abgefragt wird erst, wenn eine Quelle eingetragen ist. Beide Quellen sind
optional, eine genügt:

- **Entität mit evcc-Suggestion:** der SoC-Sensor des Hausakkus aus der
  Integration ha-evcc. Sein Attribut `suggestion.action` ist evccs Empfehlung
  für den laufenden Slot. Ein Zustand, der länger als 15 Minuten nicht
  gemeldet wurde, gilt als veraltet.
- **evcc-Adresse** (z. B. `http://192.168.1.10:7070`, ohne Zugangsdaten):
  Opti Akku liest alle 5 Minuten im Hintergrund `/api/state?jq=.evopt` und
  leitet daraus für jeden Slot die Akku-Aktion mit evccs eigener Regel ab
  (Schwelle 50 W, Netzbezug und Einspeisung, SoC-Grenzen). Ein Ergebnis,
  das älter als 30 Minuten oder nicht `Optimal`/`Feasible` ist, wird
  verworfen; ein fehlgeschlagener Abruf verwirft auch den letzten Plan.
  Antworten über 2 MiB und Pläne mit mehr als 600 Slots werden nicht
  ausgewertet.

Eine Änderung dieser Optionen lädt die Integration nicht neu und unterbricht
die Steuerung daher nicht. Nach einem Adresswechsel wird der alte Plan sofort
verworfen. Abschalten lässt sich der Vergleich, indem beide Quellen geleert
werden. Wer stattdessen den Sensor deaktiviert und später wieder aktiviert,
lässt Home Assistant den Eintrag nach 30 Sekunden neu laden: Bei aktiver
Schreibfreigabe außerhalb des Schattenmodus schreibt Opti Akku dabei
„Akku Pause“, bis die Strategie wieder übernimmt, und ein manuell gewählter
Modus endet.

evcc-Aktionen in der Sprache der Leiter: `normal` = Akku Dynamisch, `hold` =
Akku nur Laden, `charge` = Akku Netzladen, `holdcharge` = Akku nur Entladen.
`discharge` (Entladen ins Netz) hat kein Gegenstück, für Akku Pause gibt es
in evcc keinen Modus. Der Zustand nennt die Abweichung: `agree`,
`evcc_grid_charge`, `ladder_grid_charge`, `evcc_hold`, `evcc_discharge`,
`evcc_no_charge`, `other` oder `ladder_unrated` (die Leiter steht in einem
Modus ohne evcc-Gegenstück, etwa manuell, Akku Automatisch oder Beobachtung;
diese Zeit zählt weder als Übereinstimmung noch im Nenner von
`disagreement_percent`). Die Suggestion hat Vorrang. Liegen beide
Quellen vor, zeigt `derivation_matches`, ob die Ableitung aus evopt evccs
eigene Empfehlung trifft.

Attribute: `suggestion` und `plan` mit Status je Quelle, im Plan `segments`
(Start, Ende, Aktion; höchstens 96) und `hours` je Aktion ab jetzt, dazu
`totals` mit Sekunden je Abweichung und Quelle, `disagreement_percent` sowie
`derivation_checked_seconds`/`derivation_mismatch_seconds`. Die Attribute
werden nicht aufgezeichnet. evcc rechnet mit eigenen Akku-Grenzen,
Lastprofil und Prognosen und kennt weder maxsoc-Deckel noch Peak-Reserve.
Eine Abweichung zeigt also, wo die Pläne auseinandergehen, nicht welcher
richtig ist.

## Diagnose herunterladen

Unter **Einstellungen -> Geräte & Dienste -> Opti Akku -> Drei-Punkte-Menü ->
Diagnose herunterladen** stellt Home Assistant eine kompakte Support-Datei
bereit. Sie enthält Betriebsart, Verbindungs- und Funktionsstatus,
zusammengefasste Fehlercodes, Zähler, Vorfälle und Peak-Zeiträume (Beginn, Ende,
Ladestand) des Betriebsberichts sowie den
Entscheidungsverlauf der letzten 24 Stunden. Der Verlauf ist in Abschnitte
gleicher Entscheidung geteilt und nennt je Abschnitt Beginn und Ende, Modus,
Regel, Entscheidungsgrund, Ladestand und Strompreis am Anfang und Ende sowie
Verbindungs- und Quellenstatus. Ein Abschnitt umfasst höchstens eine Stunde. Damit lässt sich etwa eine Nacht mit geplantem
Netzladen ohne weitere Screenshots nachvollziehen. Hostnamen mit Domain, IP-Adressen,
Seriennummern, Entity-IDs, Fahrzeugdaten und die gemessenen Energiesummen des
Betriebsberichts werden nicht exportiert. Der Entscheidungsgrund ist der Text der jeweiligen Regel und kann die
Zahlen enthalten, mit denen sie entschieden hat, etwa Ladestand, Preis,
Exportleistung oder Zellspannung. Prüfe die Datei trotzdem vor einer
Veröffentlichung und teile sie bevorzugt über die Issue-Vorlage statt als
vollständige Home-Assistant-Konfiguration.

### Wie viel Energie zum Nachfüllen fehlt

Die rein beobachtende Bedarfsprognose zeigt zusätzlich zu `refill_covered`:

- `refill_missing_kwh`: fehlende Batterieenergie bis zum Nachfüllziel, mindestens 0.
- `refill_coverage_percent`: Anteil des Nachfüllziels, den der prognostizierte
  Nettoüberschuss nach Ladeverlusten decken kann, höchstens 100 %.

Beispiel: Ein Ziel von 1,180 kWh und erwartete 1,173 kWh bedeuten 0,007 kWh
fehlende Energie und etwa 99,41 % Deckung. Das zeigt die Größenordnung hinter
einem `refill_covered: false`, statt eine neue Toleranzschwelle einzuführen.
Die Werte sind gerundet; solange rechnerisch etwas fehlt, bleibt die angezeigte
Deckung unter 100 %. Ein Abstand unter der Anzeigeauflösung kann als 0,000 kWh
erscheinen. `refill_covered` vergleicht weiterhin die ungerundeten Energien.

Der Bezugszeitraum steht in `refill_horizon_end`; es handelt sich nicht um die
PV-Tagesmenge. `refill_profile_ready` bleibt ein gesonderter Qualitätsnachweis.
Diese Angaben sind keine Ladefreigabe und ändern weder Reserve noch Steuerung.
