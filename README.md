<p align="center"><img src="docs/brand/logo.svg" width="128" alt="Home Heating Control"></p>

# Home Heating Control

Heizungssteuerung mit Zonen für Home Assistant. Pro Raum (Zone) entscheidet die Integration anhand von
Zeitplan, Anwesenheit, Fenstern und Frost, ob geheizt wird und auf welche Temperatur (Komfort oder ECO).
Grundlage ist eine **Basis-Solltemperatur**, die du selbst liefern kannst, z. B. aus einer Heizkurve.

> **Status:** frühe Testphase (0.x). Bitte erst an einem Raum ausprobieren und Rückmeldungen als Issue melden.

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ingo-home-iot&repository=home-heating-control&category=integration)

## Was sie kann

- **Zonen** aus HA-Bereichen mit Thermostaten, werden bei der Einrichtung automatisch vorgeschlagen
- **Entscheidung** pro Zone: Fenster offen → aus; Heizung aktiv/Party/ECO plus Anwesenheit → Komfort oder ECO;
  Frostschutz bei niedriger Außentemperatur
- **Schalter:** Heizung aktiv, Party (mit Dauer und Zieltemperatur), Komfort dauerhaft, ECO dauerhaft
  (die beiden schließen sich aus), je Zone Heizung und ECO
- **Regler:** Korrektur der Solltemperatur, Mindesttemperatur ausgeschalteter Zonen bei Frost,
  Party – Dauer, Party – Temperatur, je Zone ECO-Absenkung
- Befehle an die Thermostate nur bei echter Abweichung, jeder Befehl steht im Protokoll
- Je Zone ein Sensor „Entscheidung“ mit Grund und Temperaturen

Das genaue Verhalten steht in [docs/VERHALTEN.md](docs/VERHALTEN.md).

## Installation über HACS

1. HACS öffnen → oben rechts **⋮ → Benutzerdefinierte Repositories**
2. URL `https://github.com/ingo-home-iot/home-heating-control`, Typ **Integration**
3. „Home Heating Control" suchen und **Herunterladen**
4. Home Assistant **neu starten**
5. Einstellungen → Geräte & Dienste → **Integration hinzufügen** → Home Heating Control

Solange es nur Pre-Releases gibt, in HACS bei der Integration **Beta-Versionen anzeigen** einschalten.

### Manuell

Den Ordner `custom_components/home_heating_control` nach `/config/custom_components/` kopieren und HA neu starten.

## Einrichtung

Du brauchst: einen Sensor mit der **Basis-Solltemperatur**, einen **Außentemperatur-Sensor**, einen
**Zeitplan** (`schedule`), die **Personen** und Thermostate (`climate`) in Bereichen. Optional je Raum ein
Fenster-/Türkontakt. Die Zonen legt die Einrichtung anhand der Bereiche an, später kannst du sie ändern.

### Bett-Sensor (optional, ab 0.1.12)

In den allgemeinen Einstellungen kannst du einen **Bett-Sensor** (`binary_sensor` oder `input_boolean`, „an" = alle im Bett) wählen und eine **Wartezeit** (Standard 10 Minuten). Je Zone schaltest du **„Folgt dem Bett"** ein (Standard: aus). Ist das Bett belegt, wird der Zeitplan in diesen Zonen unterbrochen und mit ECO-Temperatur geheizt (Grund `bed_eco`). Party und „Komfort dauerhaft" haben Vorrang. Ohne Bett-Sensor ändert sich nichts.

### Vorheizen (optional, ab 0.2.0)

Je Zone schaltest du **„Vorheizen"** ein (Standard: aus). Dann beginnt die Zone schon vor dem nächsten Zeitplanstart, auf Komfort zu heizen, damit der Raum rechtzeitig warm ist. In den allgemeinen Einstellungen legst du fest, wie viele **Minuten ein Grad** Erwärmung etwa dauert (Standard 20) und die **Höchstzeit** (Standard 90 Minuten). Beispiel: Raum 18 °C, Komfort 20 °C, 20 min/Grad → Start 40 Minuten vor dem Zeitplanstart. Der Grund steht dann als `preheat` im Entscheidungssensor. Ohne Schalter ändert sich nichts.

### Sonnen-Absenkung (optional, ab 0.4.1)

Scheint die Sonne durchs Fenster, senkt die Steuerung die **Komfort**-Solltemperatur der Zone leicht ab (gedacht für die Heizperiode). In den allgemeinen Einstellungen wählst du den **Helligkeits-Sensor** (Lux, z. B. deine Wetterstation), die **Helligkeit bei klarem Himmel** (Standard 85 000 lx), zwei **Schwellwerte** in Prozent (Standard 50 und 75 %), die **größte Absenkung** (Standard 0,5 °C) und die **Wartezeit** (Standard 10 Minuten, gegen vorbeiziehende Wolken). In den Zoneneinstellungen gibst du die **Fensterrichtung** an (z. B. Südost); Zonen ohne Richtung bleiben unverändert. Ab 0.4.2 wird die Helligkeit mit der Helligkeit eines klaren Himmels bei der aktuellen Sonnenhöhe verglichen, sodass auch tiefe Wintersonne am Vormittag erkannt wird. Die Sonne muss auch wirklich in dieses Fenster scheinen (Sonnenstand aus `sun.sun`). Nur bei Komfort, nicht bei ECO, Vorheizen, Fenster offen oder Party mit eigener Temperatur. Im Entscheidungssensor stehen `sun_reduction` (tatsächlich abgezogene Absenkung, bei ECO 0), `sun_active` (Sonne scheint ins Fenster der Zone, auch bei ECO) und der gemessene Sonnenanteil in Prozent als `sun_share`; daran kannst du die Referenz und die Schwellen einstellen. Ohne Helligkeits-Sensor ändert sich nichts. Details in [docs/VERHALTEN.md](docs/VERHALTEN.md).

### Raumtemperatur-Sensor (optional, ab 0.3.0)

In den Zoneneinstellungen kannst du einen zusätzlichen **Raumtemperatur-Sensor** wählen. Er steuert die Heizung nicht, sondern wird beim Vorheizen genutzt und im Entscheidungssensor als `room_temperature` neben `thermostat_temperature` angezeigt, zum Vergleichen. Ohne Auswahl ändert sich nichts.

### Heizzeit je Zone (ab 0.2.0)

Der Sensor **Heizzeit heute** zeigt je Zone, wie viele Stunden die Thermostate heute aktiv geheizt haben (Beginn jeden Tag um Mitternacht). So siehst du, was Absenkungen und Vorheizen tatsächlich bewirken. Das Statistik-Dashboard von Home Assistant kann den Wert über die Tage vergleichen.

### Geräteseite (ab 0.7.2)

Auf der Geräteseite des Hauptgeräts stehen unter **Steuerung** nur die Grundschalter (Heizung aktiv, Komfort dauerhaft, ECO dauerhaft). Unter **Konfiguration** stehen die Modi mit ihren Einstellungen direkt untereinander: Homeoffice (Schalter, Beginn, Ende, Ende-Datum), Korrektur Solltemperatur, Mindesttemperatur, Party (Schalter, Dauer, Temperatur), Urlaub (Schalter, Rückkehr). Trennlinien zwischen Gruppen kennt Home Assistant dort nicht; die Gruppierung läuft über die gemeinsame Namensvorsilbe.

### Urlaub mit Rückkehr-Datum (ab 0.2.0)

Am Hauptgerät gibt es den Schalter **Urlaub** und das Feld **Urlaub – Rückkehr**. Im Urlaub wird nur noch auf ECO-Temperatur (oder Frostschutz) geheizt, auch wenn ein Handy zu Hause liegt. Ein paar Stunden vor der Rückkehr (Einstellung „Urlaub: Vorlauf vor Rückkehr", Standard 6 h) heizt die Steuerung wieder nach Zeitplan, damit es bei der Ankunft warm ist. Drei Stunden nach dem Rückkehr-Zeitpunkt endet der Urlaub von selbst. Ohne Rückkehr-Zeitpunkt dauert er, bis du ihn ausschaltest.

### Homeoffice (optional, ab 0.5.0)

Ist tagsüber jemand zu Hause (Homeoffice, Urlaub zu Hause), der Zeitplan aber „aus“, bleibt es auf ECO kühl. Am Hauptgerät gibt es dafür den Schalter **Homeoffice** und das Feld **Homeoffice – Ende-Datum**. Solange der Schalter an ist, gilt montags bis freitags im eingestellten Zeitfenster (Standard 07:00 bis 15:00, direkt änderbar über die Zeitfelder **Homeoffice – Beginn** und **Homeoffice – Ende** am Hauptgerät, ab 0.6.0; die Einstellungen „Homeoffice: von" und „Homeoffice: bis" sind nur der Startwert, danach gelten die Zeitfelder; das Ende muss nach dem Beginn liegen) der Zeitplan als „an": es wird auf die normale Komforttemperatur geheizt, sofern jemand zu Hause ist. Am Wochenende und außerhalb des Fensters gilt nur der normale Zeitplan. Ist „Homeoffice – Ende (Datum)" leer, läuft Homeoffice, bis du den Schalter ausschaltest; sonst schaltet er sich zu diesem Zeitpunkt von selbst aus. Fenster offen, Bett-Sensor, Abwesenheit und Urlaub behalten ihre Wirkung. Das Vorheizen richtet sich weiter nur nach dem normalen Zeitplan. Der Entscheidungssensor zeigt im Attribut `homeoffice`, ob das Zeitfenster gerade gilt.

### Handverstellung am Thermostat (optional, ab 0.2.0)

Stellst du ein Thermostat direkt am Ventil um, setzt die Steuerung es sonst beim nächsten Durchlauf zurück. Mit **„Handverstellung respektieren für"** (Minuten, Standard 0 = aus) lässt sie deinen Wert stehen, bis die Zeit um ist oder sich die Lage ändert (z. B. der Zeitplan wechselt). Das Ende steht im Attribut `manual_override_until` des Entscheidungssensors.

### Probleme und Meldungen (ab 0.2.0)

Jede Zone hat einen Diagnose-Sensor **Problem**. Er geht an, wenn ein Thermostat über 30 Minuten nicht erreichbar ist, einen Befehl ablehnt oder (optional) ein Fenster zu lange offen steht. Trägst du in den allgemeinen Einstellungen einen **notify-Dienst** ein (z. B. `notify.mobile_app_mein_handy`), bekommst du dazu eine Meldung. Ohne Eintrag bleibt es beim Sensor, den du auch für eigene Automationen nutzen kannst.

## Entwicklung

```
python3 -m venv venv && venv/bin/pip install pytest-homeassistant-custom-component ruff
venv/bin/python -m pytest -q
venv/bin/ruff check . && venv/bin/ruff format .
```

## Lizenz

MIT, siehe [LICENSE](LICENSE).

### Attribute des Entscheidungssensors (ab 0.7.0)

Der Entscheidungssensor jeder Zone nennt im Attribut `thermostats` die Thermostate der Zone. Die Dashboard-Karte nutzt das, um die Thermostate selbst zu finden.
