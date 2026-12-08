# Verhalten der Home-Heating-Control-Integration

Diese Beschreibung ist die Grundlage der Implementierung. Der Code wird nach dieser
Beschreibung geschrieben, nicht aus fremdem YAML oder Jinja übersetzt. Änderungen am
Verhalten zuerst hier, dann im Code und in den Tests.

## Begriffe

- **Zone**: ein Raum mit einem oder mehreren Thermostaten (`climate`-Entitäten).
- **Basis-Solltemperatur**: ein Sensor (z. B. aus einer Heizkurve). Daraus werden alle
  Zieltemperaturen berechnet.
- **Komforttemperatur** = Basis + Komfort-Offset der Zone.
- **Eco-Temperatur** = Basis + Eco-Offset der Zone. Optional (`eco_relative`): zusätzlich
  + Komfort-Offset, die Absenkung bezieht sich dann auf die Komforttemperatur der Zone.
- Beide Werte werden auf ganze °C gerundet, 0,5 immer aufwärts (20,5 wird 21, 22,5 wird 23).

## Globale Schalter

| Schalter | Bedeutung |
|---|---|
| Heizung aktiv (Wintermodus) | Aus: es wird nicht geheizt (Ausnahmen: Eco, Party). |
| Party | Heizt auch ohne Wintermodus, Zeitplan wird ignoriert (Komfort, wenn jemand zu Hause ist). Endet nach der eingestellten **Party – Dauer** von selbst; Zieltemperatur siehe **Party – Temperatur**. |
| Komfort dauerhaft | Zeitplan wird ignoriert, Komfort, wenn jemand zu Hause ist. Schaltet die Heizung nicht selbst ein. |
| ECO dauerhaft (global) | Alle Zonen: Eco-Temperatur, es wird geheizt, Zeitplan und Anwesenheit greifen nicht ein. |

**ECO dauerhaft** und **Komfort dauerhaft** schließen sich aus: Wer einen einschaltet, schaltet den anderen aus.

Je Zone gibt es zusätzlich einen eigenen **ECO**-Schalter mit derselben Wirkung nur für diese Zone.

## Party: Dauer und Temperatur

- **Party – Dauer** (Regler am Hauptgerät, Stunden, Standard 4, Schritt 0,5, **0 = endet nicht
  von selbst**). Beim Einschalten der Party wird das Ende berechnet und als Attribut
  `ends_at` am Party-Schalter angezeigt. Nach Ablauf schaltet sich die Party selbst aus.
  Eine Änderung der Dauer wirkt erst ab dem nächsten Start. Von Hand ausschalten beendet
  die Party sofort. Nach einem Neustart von HA läuft eine Party bis zu ihrem Ende weiter,
  eine abgelaufene bleibt aus.
- **Party – Temperatur** (Regler am Hauptgerät, ganze °C, **0 = Komforttemperatur der Zone**,
  Standard 0). Ist sie größer als 0, heizen alle Zonen während der Party auf diesen Wert
  (Grund `party`). Sie gilt nur dort, wo sonst Komfort gelten würde: nicht bei ECO, nicht bei
  offenem Fenster, nicht in ausgeschalteten Zonen, nicht ohne Person zu Hause.

## ECO-Absenkung als Regler

Je Zone gibt es einen Regler **ECO-Absenkung** (−15 bis +15 °C, Schritt 0,5). Er ist
dasselbe wie das Feld „Abweichung ECO" in den Zoneneinstellungen: Der Regler schreibt den Wert
dorthin, und eine Änderung in den Einstellungen zeigt der Regler nach dem Neuladen an. Es gibt
nur einen Wert, beide sind immer gleich.

## Eingänge je Zone

Basis-Solltemperatur, Komfort-Offset, Eco-Offset, Fensterkontakt (optional), Fensterrichtung für die Sonne (optional),
Bett-Sensor (optional, mit „Folgt dem Bett" je Zone),
Personen zu Hause (Anzahl), Zeitplan (an/aus), Außentemperatur, Frostgrenze,
Option „bei Abwesenheit mit Eco heizen" (Standard: ja).
Global zusätzlich: Homeoffice (Schalter, „bis", Zeitfenster; siehe unten).

## Entscheidung Modus (heat / off)

Reihenfolge, die erste zutreffende Regel gilt:

1. **Fenster offen** → `off`.
2. **Heizen gewünscht**, wenn (Wintermodus oder Party oder ECO) und
   (mindestens eine Person zu Hause **oder** „bei Abwesenheit mit Eco heizen" ist an) → `heat`.
3. **Frostschutz**: (Wintermodus oder Party) und Außentemperatur ≤ Frostgrenze → `heat`.
   Ist der Außensensor nicht verfügbar, gilt das als Frost (sichere Seite).
4. Sonst → `off`.

## Entscheidung Temperatur (nur bei `heat`)

- **Komfort**, wenn: kein ECO und (Zeitplan an oder Party oder Komfort dauerhaft)
  und mindestens eine Person zu Hause.
- Sonst **Eco**-Temperatur (ECO aktiv, niemand zu Hause oder Zeitplan aus).
- **Bett** (optional, ab 0.1.12): Ist ein Bett-Sensor eingestellt und für die Zone
  „Folgt dem Bett" gewählt, unterbricht ein belegtes Bett den **Zeitplan**: die Zone heizt
  ECO (Grund `bed_eco`). Party und „Komfort dauerhaft" haben Vorrang. Der Bett-Zustand
  wirkt erst, wenn er die eingestellte Wartezeit (Standard 10 min, in beide Richtungen)
  unverändert war; nach einem HA-Start gilt der aktuelle Zustand sofort. Fenster offen,
  Heizung aus und Abwesenheit bleiben unverändert.
- **Vorheizen** (optional, ab 0.2.0): Ist für die Zone „Vorheizen" gewählt, der Zeitplan
  gerade aus und jemand zu Hause, heizt die Zone schon vor dem nächsten Zeitplanstart auf
  Komfort (Grund `preheat`). Die Vorlaufzeit ist (Komfort − aktuelle Raumtemperatur) ×
  „Minuten je Grad", höchstens die eingestellte Höchstzeit. Die Raumtemperatur ist der
  Mittelwert von `current_temperature` der Thermostate der Zone. Einmal gestartet, bleibt
  das Vorheizen bis zum Zeitplanstart. Ein belegtes Bett (bei „Folgt dem Bett"), ECO und
  Abwesenheit verhindern es. Geprüft wird alle 5 Minuten.

## Sonnen-Absenkung (optional, ab 0.4.1; Sonnenanteil ab 0.4.2)

Scheint die Sonne durchs Fenster, wärmt sie den Raum ohne Heizung; das Thermostat am
Heizkörper merkt das oft spät. Die Steuerung senkt deshalb die **Komfort**-Solltemperatur
einer Zone leicht ab, solange die Sonne in ihr Fenster scheint. Gedacht ist die Funktion für
die **Heizperiode** (Sonnenhöhen bis etwa 35°). Im Sommer läuft die Heizung ohnehin nicht;
die Näherung unten ist dafür nicht ausgelegt.

Eingänge:

- **Helligkeits-Sensor** (allgemeine Einstellungen, Lux, z. B. von der Wetterstation). Leer = die
  ganze Funktion ist aus.
- **Fensterrichtung** je Zone (N, NO, O, SO, S, SW, W, NW, auch mehrere). Leer = aus (Standard).
- `sun.sun` für den Sonnenstand (Azimut und Höhe), den Home Assistant ohnehin mitbringt.

Ablauf:

1. **Sonnenanteil**: Die gemessene Helligkeit wird mit der Helligkeit verglichen, die bei
   klarem Himmel zur aktuellen Sonnenhöhe gehört: `Referenz × sin(Sonnenhöhe)`. Die
   **Referenz** ist die Helligkeit bei klarem Himmel und Sonne im Zenit (Standard 85 000 lx,
   aus Messungen vom 14.11.2026 abgeleitet). Ergebnis in Prozent: klarer Himmel etwa 100 %,
   dünne Wolken 50 bis 70 %, bedeckt 20 bis 40 %. Damit zählt dieselbe Helligkeit bei tiefer
   Wintersonne als Sonne, bei hoher Sonne nicht. Der aktuelle Wert steht als `sun_share` im
   Entscheidungssensor, zum Einstellen der Referenz.
2. **Stufe nach Sonnenanteil**: unter dem unteren Schwellwert (Standard 50 %) keine
   Absenkung, ab dem unteren die **halbe**, ab dem oberen (Standard 75 %) die **volle**
   Absenkung. Die **größte Absenkung** ist einstellbar (Standard 0,5 °C, 0 bis 2 °C).
3. Jede Stufe wird auf ganze **0,5-°C-Schritte abgerundet** (Thermostat-Auflösung). Bei einer
   größten Absenkung von 0,5 °C gibt es also nur „keine" oder „voll"; die halbe Stufe wirkt
   erst ab 1 °C.
4. **Wartezeit** (Standard 10 min): Eine neue Stufe gilt erst, wenn sie so lange unverändert
   angehalten hat, in beide Richtungen. Vorbeiziehende Wolken erzeugen kein Hin und Her.
5. **Sonne im Fenster**: Die Sonne muss mindestens 5° über dem Horizont stehen (darunter ist
   der Sonnenanteil unzuverlässig und die Sonne wärmt kaum) und höchstens 60° seitlich der
   Fensterrichtung. Sonnenanteil und Sonnenstand werden bei jeder neuen Helligkeitsmeldung
   und zusätzlich alle 5 Minuten geprüft.
6. Die Absenkung wird von der **gerundeten** Komforttemperatur abgezogen (20 °C wird 19,5 °C).
   Das Thermostat bekommt damit Werte im 0,5-°C-Raster.

Sie gilt nur bei Komfort (Grund `schedule_comfort` oder `comfort_forced`). **Nicht** betroffen
sind ECO, Abwesenheit, Fenster offen, Frostschutz, Party mit eigener Party-Temperatur und
Vorheizen. Der Entscheidungssensor zeigt im Attribut `sun_reduction` die **tatsächlich
abgezogene** Absenkung (bei ECO also 0), im Attribut `sun_active`, ob die Sonne gerade in das
Fenster der Zone scheint und die Stufe erreicht ist (auch bei ECO, dann ohne Wirkung), und den
Sonnenanteil in Prozent im Attribut `sun_share` (ab 0.4.3 ist `sun_reduction` nur noch der
angewendete Wert). Der eigene Sonnenwert wird nicht als
Handverstellung gewertet.

**Änderung gegenüber 0.4.1:** Dort galten feste Lux-Schwellen (15 000 und 25 000 lx). Die
passten nicht zur tiefen Wintersonne am Vormittag. Die Schlüssel `sun_threshold_low` und
`sun_threshold_high` werden nicht mehr gelesen; die neuen Felder heißen
`sun_share_low`, `sun_share_high` und `sun_reference_lux`.

## Raumtemperatur-Sensor (optional, ab 0.3.0)

Je Zone lässt sich ein zusätzlicher Temperatursensor angeben. Er **regelt nichts**. Er wird
nur (1) beim Vorheizen statt der Thermostat-Messung als Raumtemperatur genommen und (2) im
Entscheidungssensor als Attribut `room_temperature` neben `thermostat_temperature` gezeigt,
damit man beide vergleichen kann. Ist der Sensor nicht verfügbar, gilt wieder die
Thermostat-Messung. Hintergrund: Das Thermostat misst am Heizkörper und liest oft zu warm;
in offenen Wohnungen zeigt ein Fühler zudem die Luft mehrerer Räume.

## Heizzeit je Zone (ab 0.2.0)

Je Zone gibt es den Sensor **Heizzeit heute** (Stunden, `total` mit täglichem Neubeginn um
Mitternacht). Gezählt wird die Zeit, in der mindestens ein Thermostat der Zone laut
`hvac_action` aktiv `heating` meldet (Genauigkeit etwa eine Minute). Der Wert überlebt einen
Neustart am selben Tag. Damit lässt sich beurteilen, was ECO-Absenkung oder Vorheizen bringen.

## Urlaub mit Rückkehr-Datum (ab 0.2.0)

Der Schalter **Urlaub** und das Feld **Urlaub – Rückkehr** (Datum und Uhrzeit) stehen am Hauptgerät.
Bei Urlaub gilt „niemand zu Hause": ECO (bzw. Frostschutz, wenn „bei Abwesenheit mit ECO
weiterheizen" aus ist), egal was die Personen melden. Ab „Vorlauf vor Rückkehr" Stunden
(Standard 6) **vor** dem Rückkehr-Zeitpunkt gilt „jemand kommt heim": die Zonen heizen wieder
nach Zeitplan (mit Vorheizen, falls an). Drei Stunden **nach** dem Rückkehr-Zeitpunkt endet der
Urlaub von selbst (Schalter geht aus), danach zählen wieder die echten Personen. Ohne
Rückkehr-Zeitpunkt dauert der Urlaub, bis du den Schalter ausschaltest. Das Attribut `vacation`
des Entscheidungssensors zeigt `off`, `away`, `returning` oder `over`. Der Zustand überlebt
einen Neustart.


**Aufräumen der Datumsfelder (ab 0.7.3):** Endet Urlaub oder Homeoffice durch Zeitablauf, werden **Urlaub – Rückkehr** bzw. **Homeoffice – Ende-Datum** automatisch geleert. Ein Zeitpunkt, der beim Einschalten schon in der Vergangenheit liegt, wird verworfen (der Modus läuft dann bis zum Ausschalten). Vergangene Zeitpunkte bei ausgeschaltetem Modus werden minütlich gelöscht, künftige bleiben stehen. War der Urlaub nach einem Neustart noch an und die Rückkehr längst vorbei, wird er beendet.

## Homeoffice (optional, ab 0.5.0)

Tagsüber zu Hause, aber der Zeitplan ist „aus": ohne Homeoffice heizt die Zone ECO
(`schedule_off_eco`). Am Hauptgerät gibt es den Schalter **Homeoffice** und das Feld
**Homeoffice – Ende-Datum** (Datum und Uhrzeit; leer = bis zum Ausschalten).

Eingänge: Schalter, „bis" und zwei Uhrzeiten. Die Uhrzeiten sind ab 0.6.0 Zeit-Entitäten am
Hauptgerät (**Homeoffice – Beginn** und **Homeoffice – Ende**), merken sich ihren Wert
über Neustarts und starten mit den Werten aus den allgemeinen Einstellungen
(`homeoffice_start`, Standard 07:00, und `homeoffice_end`, Standard 15:00). Die
Einstellungen sind nur der Startwert; danach zählt die Entität. Das Ende muss nach dem
Beginn liegen, sonst wird die Eingabe abgelehnt (`homeoffice_window`).

Regel: Das **Homeoffice-Fenster** gilt, wenn Homeoffice an ist, „bis" nicht erreicht ist,
der Tag Montag bis Freitag ist und die Uhrzeit (lokal) mindestens dem Beginn und unter dem
Ende liegt. Im Fenster zählt der Zeitplan als „an", zusammen mit dem echten Zeitplan
(ODER). Alles Weitere bleibt unverändert: Komfort nur, wenn jemand zu Hause ist; Fenster
offen, Frostschutz, ECO, Urlaub und ein belegtes Bett (bei „Folgt dem Bett") wirken wie
beim Zeitplan; die Sonnen-Absenkung greift ebenfalls (Grund `schedule_comfort`). Eine
eigene Temperatur gibt es nicht, es gilt die Komforttemperatur der Zone.

Zeitpunkte: Beginn und Ende des Fensters sowie das Ende „bis" werden jede Minute geprüft
(derselbe Takt wie die Problemprüfung). Ist „bis" erreicht, geht der Schalter aus. Ein
„bis" in der Vergangenheit wird beim Einschalten verworfen. Vorheizen richtet sich nur nach
dem echten Zeitplan (`next_event`), nicht nach dem Homeoffice-Beginn. Der Zustand
(Schalter und „bis") überlebt einen Neustart. Attribute: am Entscheidungssensor
`homeoffice` (Fenster gilt gerade), am Schalter `window_active`.

## Handverstellung am Thermostat (optional, ab 0.2.0)

Ist in den allgemeinen Einstellungen „Handverstellung respektieren für" > 0 Minuten, erkennt
die Steuerung, wenn die Solltemperatur direkt am Thermostat geändert wurde (Wert weicht von
unserem letzten Befehl und vom Wunschwert ab; Meldungen innerhalb von 60 s nach einem eigenen
Befehl zählen als Echo). Dann sendet sie dieser Zone **keine Temperatur** mehr, bis die Zeit
abgelaufen ist **oder** sich der Grund der Entscheidung ändert (z. B. Zeitplanwechsel, Fenster,
Abwesenheit), je nachdem was zuerst eintritt. Moduswechsel (z. B. Fenster auf = aus) werden
weiter gesendet. Während der Pause zeigt der Entscheidungssensor den Zustand `manual_override`; das Attribut
`manual_override_until` nennt das Ende, `decision_reason` den Grund, der
ohne Pause gelten würde.
Standard 0 = aus (die Steuerung setzt den Wert wie bisher zurück).

## Probleme und Meldungen (ab 0.2.0)

Je Zone gibt es einen Diagnose-Sensor **Problem** (`binary_sensor`, an = Problem, Attribut
`problems`). Arten: `thermostat_unavailable` (Thermostat seit über 30 Minuten nicht erreichbar),
`command_failed` (ein Thermostat hat einen Befehl abgelehnt, verschwindet beim nächsten
erfolgreichen Senden), `window_open_long` (nur wenn „Meldung: Fenster offen nach" > 0).
Geprüft wird jede Minute. Ist ein **notify-Dienst** eingestellt, kommt bei jedem neu
auftretenden Problem eine Meldung, nicht wiederholt. Ein abgelehnter Befehl stoppt die
übrigen Zonen nicht mehr.

## Bewusste Abweichungen von Bestandsverhalten

1. Ist die Basis-Solltemperatur nicht verfügbar, wird **keine** Temperatur gesendet
   (Thermostat behält den letzten Wert). Der Modus wird trotzdem gesetzt.
2. Frostvergleich mit Dezimalwerten (5,9 °C zählt bei Grenze 5 nicht als Frost).
3. Rundung: HAs Template-Filter `round(0)` rundet zur geraden Zahl (22,5 wird 22, 20,5 wird 20).
   Die Integration rundet 0,5 immer aufwärts. Bei ganzzahliger Basis und ganzzahligen
   Offsets (wie im Haushalt heute) gibt es keinen Unterschied.
4. Jede Entscheidung trägt einen **Grund** (z. B. `window_open`, `away_eco`,
   `schedule_comfort`), sichtbar als Attribut, damit nachvollziehbar ist, warum ein Raum
   gerade so heizt.

## Befehle an die Thermostate

- Nur senden, wenn Modus oder Zieltemperatur abweichen.
- Nach einem Moduswechsel zu `heat` kurz warten (3 s), dann Temperatur setzen.
- Auslöser für eine Neuberechnung: Änderung von Zeitplan, Basis-Solltemperatur (2 s
  entprellt), Personen, Fenster, Schaltern, Frost-Schwelle überschritten/unterschritten,
  Start von HA.
- Handeingriffe am Thermostat werden nicht sofort zurückgesetzt, sondern beim nächsten
  Auslöser.

## Noch offen (bewusst nicht Teil von Schritt 1)

- Einrichtungsdialog (Zonen, Offsets, Entitäten), Schalter/Zahlen-Entitäten der Integration,
  Übergang der bisherigen Helfer, Anpassung der LUMEN-Heizungskarte.
