"""Controller: sammelt Eingangswerte, entscheidet je Zone und steuert die Thermostate.

Die eigentliche Entscheidung steckt in engine.py. Dieser Teil kümmert sich um
Auslöser, Entprellung des Fensters, Befehle nur bei Änderung und die Anzeige-Entitäten.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    EventStateChangedData,
    async_call_later,
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from . import const
from .engine import (
    Decision,
    HvacTarget,
    Reason,
    ZoneInputs,
    comfort_temperature,
    decide,
    eco_temperature,
    frost,
    sun_in_window,
    sun_reduction,
    sun_share,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass
class Zone:
    """Laufzeitzustand einer Zone."""

    subentry_id: str
    name: str
    thermostats: list[str]
    window_entity: str | None
    follow_bed: bool
    preheat: bool
    room_sensor: str | None
    sun_azimuths: list[float]
    comfort_offset: float
    eco_offset: float
    eco_relative: bool
    eco: bool = False
    enabled: bool = True
    window_open: bool = False
    sun_reduction: float = 0.0  # Absenkung laut Sonne (Eingang der Entscheidung)
    sun_applied: float = 0.0  # davon tatsächlich im Sollwert abgezogen
    decision: Decision | None = None
    comfort_temp: int | None = None
    eco_temp: int | None = None
    preheat_event: datetime | None = None
    command_failed: bool = False
    heating_seconds: float = 0.0
    heating_day: date | None = None
    manual_until: datetime | None = None
    manual_reason: Reason | None = None
    manual_timer: CALLBACK_TYPE | None = field(default=None, repr=False)
    last_sent: dict[str, float] = field(default_factory=dict)
    sent_at: datetime | None = None
    problems: frozenset[str] = frozenset()
    window_timer: CALLBACK_TYPE | None = field(default=None, repr=False)


def _float_state(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Zahlenwert eines Sensors, None wenn nicht verfügbar oder keine Zahl."""
    if entity_id is None:
        return None
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


class HeatingController:
    """Steuert alle Zonen einer Integration."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        data = entry.data
        self._base_entity: str = data[const.CONF_BASE_TEMP]
        self._outdoor_entity: str = data[const.CONF_OUTDOOR_TEMP]
        self._schedule_entity: str = data[const.CONF_SCHEDULE]
        self._persons: list[str] = list(data[const.CONF_PERSONS])
        self._frost_threshold: float = float(
            data.get(const.CONF_FROST_THRESHOLD, const.DEFAULT_FROST_THRESHOLD)
        )
        self.disabled_min_temp: float = float(const.DEFAULT_DISABLED_MIN_TEMP)
        self._away_eco: bool = bool(data.get(const.CONF_AWAY_ECO, True))
        self._reaction_time: float = float(
            data.get(const.CONF_REACTION_TIME, const.DEFAULT_REACTION_TIME)
        )

        self._bed_entity: str | None = data.get(const.CONF_BED)
        self._bed_delay: float = float(
            data.get(const.CONF_BED_DELAY, const.DEFAULT_BED_DELAY)
        )
        self._preheat_min_per_k: float = float(
            data.get(const.CONF_PREHEAT_MIN_PER_K, const.DEFAULT_PREHEAT_MIN_PER_K)
        )
        self._preheat_max: float = float(
            data.get(const.CONF_PREHEAT_MAX, const.DEFAULT_PREHEAT_MAX)
        )
        self._notify_service: str | None = data.get(const.CONF_NOTIFY) or None
        self._window_alert: float = float(
            data.get(const.CONF_WINDOW_ALERT, const.DEFAULT_WINDOW_ALERT)
        )
        self._manual_minutes: float = float(
            data.get(const.CONF_MANUAL, const.DEFAULT_MANUAL)
        )
        self._vacation_lead: float = float(
            data.get(const.CONF_VACATION_LEAD, const.DEFAULT_VACATION_LEAD)
        )
        self._sun_entity: str | None = data.get(const.CONF_SUN_ENTITY) or None
        self._sun_reference: float = float(
            data.get(const.CONF_SUN_REFERENCE, const.DEFAULT_SUN_REFERENCE)
        )
        # Schwellen sind in Prozent eingestellt, gerechnet wird mit Anteilen
        self._sun_low: float = (
            float(data.get(const.CONF_SUN_LOW, const.DEFAULT_SUN_LOW)) / 100
        )
        self._sun_high: float = (
            float(data.get(const.CONF_SUN_HIGH, const.DEFAULT_SUN_HIGH)) / 100
        )
        self._sun_max: float = float(
            data.get(const.CONF_SUN_MAX, const.DEFAULT_SUN_MAX)
        )
        self._sun_delay: float = float(
            data.get(const.CONF_SUN_DELAY, const.DEFAULT_SUN_DELAY)
        )
        self.sun_share: float | None = None  # zuletzt gemessener Sonnenanteil
        self.sun_stage_reduction = 0.0  # übernommene Absenkung (nach Wartezeit)
        self._sun_pending: float | None = None
        self._sun_timer: CALLBACK_TYPE | None = None
        self.vacation = False
        self.vacation_return: datetime | None = None
        self._vacation_unsub: CALLBACK_TYPE | None = None
        self._homeoffice_start: time = dt_util.parse_time(
            str(data.get(const.CONF_HOMEOFFICE_START, const.DEFAULT_HOMEOFFICE_START))
        ) or time(7, 0)
        self._homeoffice_end: time = dt_util.parse_time(
            str(data.get(const.CONF_HOMEOFFICE_END, const.DEFAULT_HOMEOFFICE_END))
        ) or time(15, 0)
        self.homeoffice = False
        self.homeoffice_until: datetime | None = None
        self._homeoffice_window = False  # zuletzt gemeldeter Zustand des Zeitfensters
        self.bed_occupied = False
        self._bed_timer: CALLBACK_TYPE | None = None

        self._last_account: datetime | None = None
        self.flags: dict[str, bool] = dict.fromkeys(const.FLAGS, False)
        self.correction: float = 0.0
        self.party_hours: float = float(const.DEFAULT_PARTY_HOURS)
        self.party_temp: float = float(const.DEFAULT_PARTY_TEMP)
        self.party_until: datetime | None = None
        self._party_unsub: CALLBACK_TYPE | None = None
        self.zones: dict[str, Zone] = {}
        for subentry_id, subentry in entry.subentries.items():
            if subentry.subentry_type != const.SUBENTRY_ZONE:
                continue
            sub = subentry.data
            self.zones[subentry_id] = Zone(
                subentry_id=subentry_id,
                name=subentry.title,
                thermostats=list(sub[const.CONF_THERMOSTATS]),
                window_entity=sub.get(const.CONF_WINDOW),
                follow_bed=bool(sub.get(const.CONF_FOLLOW_BED, False)),
                preheat=bool(sub.get(const.CONF_PREHEAT, False)),
                room_sensor=sub.get(const.CONF_ROOM_SENSOR) or None,
                sun_azimuths=[
                    float(const.SUN_DIRECTIONS[d])
                    for d in sub.get(const.CONF_SUN_DIRECTIONS, [])
                    if d in const.SUN_DIRECTIONS
                ],
                comfort_offset=float(sub.get(const.CONF_COMFORT_OFFSET, 0)),
                eco_offset=float(sub.get(const.CONF_ECO_OFFSET, 0)),
                eco_relative=bool(sub.get(const.CONF_ECO_RELATIVE, False)),
            )

        self.skip_reload = False
        self._frost_active: bool | None = None
        self._running = False
        self._dirty = False
        self._started = False
        self._unsubs: list[CALLBACK_TYPE] = []

    # --- Lebenszyklus -----------------------------------------------------------------

    async def async_start(self) -> None:
        """Auslöser registrieren, erste Berechnung nach dem Start von HA."""
        watched = {self._base_entity, self._schedule_entity, *self._persons}
        window_map = {
            zone.window_entity: zone
            for zone in self.zones.values()
            if zone.window_entity
        }
        watched.update(window_map)
        if self._bed_entity:
            watched.add(self._bed_entity)
        self._unsubs.append(
            async_track_state_change_event(
                self.hass, sorted(watched), self._handle_state_change
            )
        )
        self._unsubs.append(
            async_track_state_change_event(
                self.hass, [self._outdoor_entity], self._handle_outdoor_change
            )
        )
        if self._manual_minutes > 0:
            thermostats = sorted(
                {t for zone in self.zones.values() for t in zone.thermostats}
            )
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, thermostats, self._handle_thermostat_change
                )
            )
        if self._sun_active():
            assert self._sun_entity is not None
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, [self._sun_entity], self._handle_sun_change
                )
            )
            self._unsubs.append(
                async_track_time_interval(
                    self.hass,
                    self._handle_sun_tick,
                    timedelta(minutes=const.SUN_CHECK_INTERVAL),
                )
            )
        if any(zone.preheat for zone in self.zones.values()):
            self._unsubs.append(
                async_track_time_interval(
                    self.hass,
                    self._handle_preheat_tick,
                    timedelta(minutes=const.PREHEAT_CHECK_INTERVAL),
                )
            )
        self._unsubs.append(
            async_track_time_interval(
                self.hass,
                self._handle_watchdog,
                timedelta(minutes=const.WATCHDOG_INTERVAL),
            )
        )
        self._unsubs.append(async_at_started(self.hass, self._handle_started))

    @callback
    def async_stop(self) -> None:
        """Alle Auslöser und Zeitgeber beenden."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_party_timer()
        self._cancel_bed_timer()
        self._cancel_vacation_timer()
        self._cancel_sun_timer()
        for zone in self.zones.values():
            if zone.window_timer:
                zone.window_timer()
                zone.window_timer = None
            self._clear_manual(zone)

    async def _handle_started(self, _hass: HomeAssistant) -> None:
        self._started = True
        if self.vacation_phase() == "over":
            self.vacation = False
        self._schedule_vacation()
        self._end_homeoffice_if_over()
        self._homeoffice_window = self.homeoffice_window()
        self.bed_occupied = self._bed_live()
        self.sun_stage_reduction = self._sun_live()
        for zone in self.zones.values():
            zone.window_open = self._window_live(zone)
        self._frost_active = self._frost_now()
        self.request_update()

    # --- Auslöser ---------------------------------------------------------------------

    @callback
    def _handle_state_change(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        if entity_id == self._bed_entity:
            self._debounce_bed()
            return
        for zone in self.zones.values():
            if zone.window_entity == entity_id:
                self._debounce_window(zone)
                return
        self.request_update()

    @callback
    def _handle_outdoor_change(self, _event: Event[EventStateChangedData]) -> None:
        """Außentemperatur: nur neu berechnen, wenn sich der Frost-Zustand ändert."""
        now = self._frost_now()
        if now != self._frost_active:
            self._frost_active = now
            self.request_update()

    @callback
    def _handle_preheat_tick(self, _now: datetime) -> None:
        """Regelmäßig prüfen, ob das Vorheizen beginnen muss (der Zeitplan meldet das nicht)."""
        self.request_update()

    # --- Sonne ------------------------------------------------------------------------------

    def _sun_active(self) -> bool:
        """Sonnen-Absenkung ist an: Helligkeits-Sensor gesetzt, Höchstwert > 0, eine Zone mit Richtung."""
        return (
            self._sun_entity is not None
            and self._sun_max > 0
            and any(zone.sun_azimuths for zone in self.zones.values())
        )

    def _sun_elevation(self) -> float | None:
        sun = self.hass.states.get("sun.sun")
        return None if sun is None else _float_attr(sun.attributes.get("elevation"))

    def _sun_live(self) -> float:
        """Absenkung, die zu Helligkeit und Sonnenhöhe jetzt passt (noch ohne Wartezeit)."""
        if not self._sun_active():
            return 0.0
        elevation = self._sun_elevation()
        if elevation is None or elevation < const.SUN_MIN_ELEVATION:
            self.sun_share = None
            return 0.0
        self.sun_share = sun_share(
            _float_state(self.hass, self._sun_entity), elevation, self._sun_reference
        )
        return sun_reduction(
            self.sun_share, self._sun_low, self._sun_high, self._sun_max, const.SUN_STEP
        )

    @callback
    def _cancel_sun_timer(self) -> None:
        if self._sun_timer is not None:
            self._sun_timer()
            self._sun_timer = None
        self._sun_pending = None

    @callback
    def _handle_sun_change(self, _event: Event[EventStateChangedData]) -> None:
        self._evaluate_sun()

    @callback
    def _evaluate_sun(self) -> None:
        """Eine neue Stufe gilt erst, wenn sie die Wartezeit durchgehalten hat.

        Die Helligkeit meldet sich oft; der Zeitgeber läuft deshalb weiter, solange die
        neue Stufe dieselbe bleibt (sonst käme er bei laufenden Meldungen nie ans Ziel).
        """
        live = self._sun_live()
        if live == self.sun_stage_reduction:
            self._cancel_sun_timer()
            return
        if self._sun_delay <= 0:
            self._cancel_sun_timer()
            self.sun_stage_reduction = live
            self.request_update()
            return
        if self._sun_timer is not None and self._sun_pending == live:
            return
        self._cancel_sun_timer()
        self._sun_pending = live

        @callback
        def _commit(_now: Any) -> None:
            self._sun_timer = None
            self._sun_pending = None
            self.sun_stage_reduction = self._sun_live()
            self.request_update()

        self._sun_timer = async_call_later(self.hass, self._sun_delay * 60, _commit)

    @callback
    def _handle_sun_tick(self, _now: datetime) -> None:
        """Sonnenstand wandert: Stufe und Zonen regelmäßig neu prüfen."""
        if not self._started:
            return
        self._evaluate_sun()
        if any(
            self._zone_sun_reduction(zone) != zone.sun_reduction
            for zone in self.zones.values()
        ):
            self.request_update()

    def _zone_sun_reduction(self, zone: Zone) -> float:
        """Absenkung für diese Zone: Stufe der Helligkeit, wenn die Sonne in ihr Fenster scheint."""
        if self.sun_stage_reduction <= 0 or not zone.sun_azimuths:
            return 0.0
        sun = self.hass.states.get("sun.sun")
        if sun is None:
            return 0.0
        if not sun_in_window(
            _float_attr(sun.attributes.get("azimuth")),
            _float_attr(sun.attributes.get("elevation")),
            zone.sun_azimuths,
            const.SUN_MIN_ELEVATION,
            const.SUN_WINDOW_ANGLE,
        ):
            return 0.0
        return self.sun_stage_reduction

    @callback
    def _handle_thermostat_change(self, event: Event[EventStateChangedData]) -> None:
        """Erkennt, ob jemand die Solltemperatur am Thermostat selbst verstellt hat."""
        old, new = event.data["old_state"], event.data["new_state"]
        if old is None or new is None or not self._started:
            return
        if STATE_UNAVAILABLE in (old.state, new.state):
            return
        before = _float_attr(old.attributes.get("temperature"))
        after = _float_attr(new.attributes.get("temperature"))
        if after is None or before is None or after == before:
            return
        entity_id = new.entity_id
        for zone in self.zones.values():
            if entity_id in zone.thermostats:
                self._check_manual(zone, entity_id, new, after)

    @callback
    def _check_manual(
        self, zone: Zone, entity_id: str, state: State, value: float
    ) -> None:
        decision = zone.decision
        if decision is None or decision.mode is not HvacTarget.HEAT:
            return
        if zone.last_sent.get(entity_id) == value:
            return  # das sind wir selbst
        now = dt_util.utcnow()
        if zone.sent_at is not None and now - zone.sent_at < timedelta(
            seconds=const.MANUAL_ECHO_SECONDS
        ):
            return  # Echo eines eben gesendeten Befehls
        if decision.temperature is not None and value == _clamp_to_thermostat(
            float(decision.temperature), state
        ):
            return  # entspricht ohnehin dem Wunsch
        self._clear_manual(zone)
        zone.manual_until = now + timedelta(minutes=self._manual_minutes)
        zone.manual_reason = decision.reason

        @callback
        def _expired(_now: datetime) -> None:
            self._manual_expired(zone)

        zone.manual_timer = async_track_point_in_utc_time(
            self.hass, _expired, zone.manual_until
        )
        _LOGGER.info(
            "Zone %s: Thermostat von Hand auf %s gestellt, Steuerung pausiert bis %s",
            zone.name,
            value,
            dt_util.as_local(zone.manual_until).strftime("%H:%M"),
        )
        async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    @callback
    def _manual_expired(self, zone: Zone) -> None:
        zone.manual_timer = None
        self._clear_manual(zone)
        self.request_update()
        async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    @callback
    def _clear_manual(self, zone: Zone) -> None:
        if zone.manual_timer is not None:
            zone.manual_timer()
            zone.manual_timer = None
        zone.manual_until = None
        zone.manual_reason = None

    @callback
    def _handle_watchdog(self, _now: datetime) -> None:
        """Minütlich auf Probleme prüfen (nicht erreichbar, Fenster lange offen)."""
        if self._started:
            self._account_heating(_now)
            self._update_problems()
            self._check_homeoffice()

    @callback
    def _account_heating(self, now: datetime) -> None:
        """Heizzeit je Zone aufsummieren: Zeit, in der ein Thermostat aktiv heizt."""
        today = dt_util.as_local(now).date()
        last, self._last_account = self._last_account, now
        elapsed = 0.0 if last is None else min((now - last).total_seconds(), 300.0)
        for zone in self.zones.values():
            if zone.heating_day != today:
                zone.heating_day = today
                zone.heating_seconds = 0.0
            if elapsed > 0 and self._zone_heating(zone):
                zone.heating_seconds += elapsed
        async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    def _zone_heating(self, zone: Zone) -> bool:
        for entity_id in zone.thermostats:
            state = self.hass.states.get(entity_id)
            if state is not None and state.attributes.get("hvac_action") == "heating":
                return True
        return False

    @callback
    def restore_heating(self, subentry_id: str, hours: float, day: date) -> None:
        """Heizzeit nach einem Neustart fortsetzen (nur vom selben Tag)."""
        zone = self.zones[subentry_id]
        if day == dt_util.as_local(dt_util.utcnow()).date():
            zone.heating_seconds = hours * 3600
            zone.heating_day = day

    @callback
    def _update_problems(self) -> None:
        """Probleme je Zone neu bestimmen; neu aufgetretene werden gemeldet."""
        now = dt_util.utcnow()
        messages: list[str] = []
        changed = False
        for zone in self.zones.values():
            found: set[str] = set()
            if self._thermostat_unavailable(zone, now):
                found.add(const.PROBLEM_UNAVAILABLE)
            if zone.command_failed:
                found.add(const.PROBLEM_COMMAND)
            if self._window_open_too_long(zone, now):
                found.add(const.PROBLEM_WINDOW)
            new = frozenset(found)
            if new == zone.problems:
                continue
            messages.extend(
                _problem_message(self.hass, zone.name, problem)
                for problem in sorted(new - zone.problems)
            )
            zone.problems = new
            changed = True
        if changed:
            async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))
        if messages and self._notify_service:
            self.entry.async_create_background_task(
                self.hass, self._async_notify(messages), f"{const.DOMAIN} notify"
            )

    def _thermostat_unavailable(self, zone: Zone, now: datetime) -> bool:
        limit = timedelta(minutes=const.UNAVAILABLE_ALERT_MINUTES)
        for entity_id in zone.thermostats:
            state = self.hass.states.get(entity_id)
            if (
                state is not None
                and state.state == STATE_UNAVAILABLE
                and now - state.last_changed >= limit
            ):
                return True
        return False

    def _window_open_too_long(self, zone: Zone, now: datetime) -> bool:
        if self._window_alert <= 0 or zone.window_entity is None:
            return False
        state = self.hass.states.get(zone.window_entity)
        return (
            state is not None
            and state.state == STATE_ON
            and now - state.last_changed >= timedelta(minutes=self._window_alert)
        )

    async def _async_notify(self, messages: list[str]) -> None:
        """Meldung an den eingestellten notify-Dienst senden (Fehler nur loggen)."""
        service = str(self._notify_service).removeprefix("notify.")
        if not self.hass.services.has_service("notify", service):
            _LOGGER.warning("notify-Dienst notify.%s nicht gefunden", service)
            return
        try:
            await self.hass.services.async_call(
                "notify",
                service,
                {"title": "Heizung", "message": "\n".join(messages)},
                blocking=True,
            )
        except HomeAssistantError as error:
            _LOGGER.warning("Meldung konnte nicht gesendet werden: %s", error)

    def _bed_live(self) -> bool:
        if self._bed_entity is None:
            return False
        state = self.hass.states.get(self._bed_entity)
        return state is not None and state.state == STATE_ON

    @callback
    def _cancel_bed_timer(self) -> None:
        if self._bed_timer is not None:
            self._bed_timer()
            self._bed_timer = None

    @callback
    def _debounce_bed(self) -> None:
        """Bett-Zustand erst nach der Wartezeit übernehmen (kurzes Aufstehen zählt nicht)."""
        self._cancel_bed_timer()
        live = self._bed_live()
        if live == self.bed_occupied:
            return
        if self._bed_delay <= 0:
            self.bed_occupied = live
            self.request_update()
            return

        @callback
        def _commit(_now: Any) -> None:
            self._bed_timer = None
            self.bed_occupied = self._bed_live()
            self.request_update()

        self._bed_timer = async_call_later(self.hass, self._bed_delay * 60, _commit)

    @callback
    def _debounce_window(self, zone: Zone) -> None:
        if zone.window_timer:
            zone.window_timer()
            zone.window_timer = None
        if self._reaction_time <= 0:
            zone.window_open = self._window_live(zone)
            self.request_update()
            return

        @callback
        def _commit(_now: Any) -> None:
            zone.window_timer = None
            zone.window_open = self._window_live(zone)
            self.request_update()

        zone.window_timer = async_call_later(self.hass, self._reaction_time, _commit)

    # --- Eingaben von den Entitäten ------------------------------------------------------

    @callback
    def set_flag(self, name: str, value: bool, *, update: bool = True) -> None:
        """Globalen Schalter setzen. ECO und Komfort dauerhaft schließen sich aus."""
        self.flags[name] = value
        if value and name == const.FLAG_ECO:
            self.flags[const.FLAG_COMFORT_ALWAYS] = False
        elif value and name == const.FLAG_COMFORT_ALWAYS:
            self.flags[const.FLAG_ECO] = False
        if update:
            self.request_update()

    @callback
    def set_correction(self, value: float, *, update: bool = True) -> None:
        """Globale Korrektur der Basis-Solltemperatur setzen."""
        self.correction = value
        if update:
            self.request_update()

    @callback
    def set_disabled_min_temp(self, value: float, *, update: bool = True) -> None:
        """Mindesttemperatur für ausgeschaltete Zonen bei Frost (0 = aus)."""
        self.disabled_min_temp = value
        if update:
            self.request_update()

    @callback
    def set_party_temp(self, value: float, *, update: bool = True) -> None:
        """Zieltemperatur während der Party (0 = Komforttemperatur der Zone)."""
        self.party_temp = value
        if update:
            self.request_update()

    @callback
    def set_party_hours(self, value: float) -> None:
        """Dauer der nächsten Party in Stunden (0 = unbegrenzt). Wirkt ab dem nächsten Start."""
        self.party_hours = value

    @callback
    def start_party(self) -> None:
        """Party starten. Mit Dauer > 0 endet sie nach dieser Zeit von selbst."""
        until = (
            dt_util.utcnow() + timedelta(hours=self.party_hours)
            if self.party_hours > 0
            else None
        )
        self._set_party(until)

    @callback
    def restore_party(self, until: datetime | None) -> None:
        """Party nach einem Neustart fortsetzen; abgelaufene Party bleibt aus."""
        if until is not None and until <= dt_util.utcnow():
            self._set_party_off()
            return
        self._set_party(until, update=False)

    @callback
    def stop_party(self) -> None:
        """Party beenden (von Hand oder nach Ablauf der Dauer)."""
        self._set_party_off()
        self.request_update()

    @callback
    def _set_party(self, until: datetime | None, *, update: bool = True) -> None:
        self._cancel_party_timer()
        self.flags[const.FLAG_PARTY] = True
        self.party_until = until
        if until is not None:
            self._party_unsub = async_track_point_in_utc_time(
                self.hass, self._party_expired, until
            )
        if update:
            self.request_update()

    @callback
    def _set_party_off(self) -> None:
        self._cancel_party_timer()
        self.flags[const.FLAG_PARTY] = False
        self.party_until = None

    @callback
    def _cancel_party_timer(self) -> None:
        if self._party_unsub is not None:
            self._party_unsub()
            self._party_unsub = None

    @callback
    def _party_expired(self, _now: datetime) -> None:
        """Dauer abgelaufen: Party beenden und Schalter in der Anzeige nachziehen."""
        self._party_unsub = None
        _LOGGER.info("Party-Dauer abgelaufen, Party wird beendet")
        self.stop_party()
        async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    # --- Urlaub ---------------------------------------------------------------------------

    def vacation_phase(self, now: datetime | None = None) -> str:
        """off, away (verreist), returning (kommt bald heim) oder over (vorbei)."""
        if not self.vacation:
            return "off"
        now = now or dt_util.utcnow()
        back = self.vacation_return
        if back is None:
            return "away"
        if now >= back + timedelta(hours=const.VACATION_GRACE_HOURS):
            return "over"
        if now >= back - timedelta(hours=self._vacation_lead):
            return "returning"
        return "away"

    @callback
    def set_vacation(self, value: bool, *, update: bool = True) -> None:
        """Urlaub ein- oder ausschalten. Eine schon vergangene Rückkehr wird beim Einschalten verworfen."""
        if (
            value
            and self.vacation_return is not None
            and dt_util.utcnow() >= self.vacation_return
        ):
            _LOGGER.info("Rückkehr-Zeitpunkt lag in der Vergangenheit, wird verworfen")
            self.vacation_return = None
        self.vacation = value
        self._schedule_vacation()
        if update:
            self.request_update()

    @callback
    def set_vacation_return(
        self, value: datetime | None, *, update: bool = True
    ) -> None:
        """Rückkehr-Zeitpunkt setzen (None = unbestimmt)."""
        self.vacation_return = None if value is None else dt_util.as_utc(value)
        self._schedule_vacation()
        if update:
            self.request_update()

    @callback
    def _cancel_vacation_timer(self) -> None:
        if self._vacation_unsub is not None:
            self._vacation_unsub()
            self._vacation_unsub = None

    @callback
    def _schedule_vacation(self) -> None:
        """Zeitgeber auf den nächsten Phasenwechsel (Vorlauf vor der Rückkehr, Ende)."""
        self._cancel_vacation_timer()
        phase = self.vacation_phase()
        back = self.vacation_return
        if back is None or phase in ("off", "over"):
            return
        boundary = (
            back - timedelta(hours=self._vacation_lead)
            if phase == "away"
            else back + timedelta(hours=const.VACATION_GRACE_HOURS)
        )

        @callback
        def _tick(_now: datetime) -> None:
            self._vacation_unsub = None
            if self.vacation_phase() == "over":
                self.vacation = False
                self.vacation_return = None
                _LOGGER.info("Urlaub beendet")
            else:
                self._schedule_vacation()
            self.request_update()
            async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

        self._vacation_unsub = async_track_point_in_utc_time(self.hass, _tick, boundary)

    # --- Homeoffice -----------------------------------------------------------------------

    def homeoffice_window(self, now: datetime | None = None) -> bool:
        """Gilt Homeoffice gerade? An, Werktag (Mo-Fr), im Zeitfenster, Ende nicht erreicht."""
        if not self.homeoffice:
            return False
        now = now or dt_util.utcnow()
        until = self.homeoffice_until
        if until is not None and now >= until:
            return False
        local = dt_util.as_local(now)
        if local.weekday() >= 5:
            return False
        return self._homeoffice_start <= local.time() < self._homeoffice_end

    @callback
    def _end_homeoffice_if_over(self) -> bool:
        """Homeoffice ausschalten, wenn das Ende erreicht ist. True, wenn es ausging."""
        until = self.homeoffice_until
        if self.homeoffice and until is not None and dt_util.utcnow() >= until:
            self.homeoffice = False
            self.homeoffice_until = None
            _LOGGER.info("Homeoffice beendet")
            return True
        return False

    @callback
    def _clear_stale_dates(self) -> bool:
        """Vergangene Rückkehr/Ende-Zeitpunkte löschen, solange der jeweilige Modus aus ist."""
        now = dt_util.utcnow()
        cleared = False
        if self.vacation and self.vacation_phase(now) == "over":
            # z. B. nach einem Neustart: Urlaub war an, die Rückkehr ist inzwischen lange vorbei
            self.vacation = False
            self.vacation_return = None
            cleared = True
        if (
            not self.vacation
            and self.vacation_return is not None
            and now >= self.vacation_return
        ):
            self.vacation_return = None
            cleared = True
        if (
            not self.homeoffice
            and self.homeoffice_until is not None
            and now >= self.homeoffice_until
        ):
            self.homeoffice_until = None
            cleared = True
        return cleared

    @callback
    def _check_homeoffice(self) -> None:
        """Minütlich: Ende erreicht oder Zeitfenster begonnen/beendet? Dann neu rechnen."""
        ended = self._end_homeoffice_if_over()
        ended = self._clear_stale_dates() or ended
        window = self.homeoffice_window()
        if ended or window != self._homeoffice_window:
            self._homeoffice_window = window
            self.request_update()
            async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    @callback
    def set_homeoffice(self, value: bool, *, update: bool = True) -> None:
        """Homeoffice ein- oder ausschalten. Ein abgelaufenes Ende wird beim Einschalten verworfen."""
        if (
            value
            and self.homeoffice_until is not None
            and dt_util.utcnow() >= self.homeoffice_until
        ):
            self.homeoffice_until = None
        self.homeoffice = value
        self._homeoffice_window = self.homeoffice_window()
        if update:
            self.request_update()
            async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    @property
    def homeoffice_start(self) -> time:
        """Beginn des Homeoffice-Zeitfensters."""
        return self._homeoffice_start

    @property
    def homeoffice_end(self) -> time:
        """Ende des Homeoffice-Zeitfensters (exklusiv)."""
        return self._homeoffice_end

    @callback
    def set_homeoffice_window(
        self,
        start: time | None = None,
        end: time | None = None,
        *,
        update: bool = True,
        validate: bool = True,
    ) -> None:
        """Zeitfenster ändern. Ende muss nach dem Beginn liegen (beim Wiederherstellen nicht geprüft)."""
        new_start = self._homeoffice_start if start is None else start
        new_end = self._homeoffice_end if end is None else end
        if validate and new_end <= new_start:
            raise ServiceValidationError(
                translation_domain=const.DOMAIN,
                translation_key="homeoffice_window",
            )
        self._homeoffice_start = new_start
        self._homeoffice_end = new_end
        self._homeoffice_window = self.homeoffice_window()
        if update:
            self.request_update()
            async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    @callback
    def set_homeoffice_until(
        self, value: datetime | None, *, update: bool = True
    ) -> None:
        """Ende setzen (None = bis zum Ausschalten)."""
        self.homeoffice_until = None if value is None else dt_util.as_utc(value)
        self._homeoffice_window = self.homeoffice_window()
        if update:
            self.request_update()

    @callback
    def set_zone_eco_offset(
        self, subentry_id: str, value: float, *, update: bool = True
    ) -> None:
        """Eco-Absenkung einer Zone setzen (Abweichung von der Basis-Solltemperatur)."""
        self.zones[subentry_id].eco_offset = value
        if update:
            self.request_update()

    @callback
    def save_zone_eco_offset(self, subentry_id: str, value: float) -> None:
        """Wert dauerhaft in der Zoneneinstellung ablegen, ohne Neuladen der Integration."""
        subentry = self.entry.subentries[subentry_id]
        self.skip_reload = True
        if not self.hass.config_entries.async_update_subentry(
            self.entry, subentry, data={**subentry.data, const.CONF_ECO_OFFSET: value}
        ):
            self.skip_reload = False

    @callback
    def set_zone_enabled(
        self, subentry_id: str, value: bool, *, update: bool = True
    ) -> None:
        """Heizung einer einzelnen Zone ein- oder ausschalten."""
        self.zones[subentry_id].enabled = value
        if update:
            self.request_update()

    @callback
    def set_zone_eco(
        self, subentry_id: str, value: bool, *, update: bool = True
    ) -> None:
        """ECO einer Zone setzen."""
        self.zones[subentry_id].eco = value
        if update:
            self.request_update()

    # --- Berechnung ------------------------------------------------------------------------

    def _window_live(self, zone: Zone) -> bool:
        if zone.window_entity is None:
            return False
        state = self.hass.states.get(zone.window_entity)
        return state is not None and state.state == STATE_ON

    def _frost_now(self) -> bool:
        return frost(
            _float_state(self.hass, self._outdoor_entity), self._frost_threshold
        )

    def _persons_home(self) -> int:
        phase = self.vacation_phase()
        if phase == "away":
            return 0
        count = 0
        for person in self._persons:
            state = self.hass.states.get(person)
            if state is not None and state.state == "home":
                count += 1
        if phase == "returning":
            return max(count, 1)  # jemand kommt bald: Raum soll warm sein
        return count

    def _inputs(self, zone: Zone, persons_home: int) -> ZoneInputs:
        base = _float_state(self.hass, self._base_entity)
        schedule = self.hass.states.get(self._schedule_entity)
        inputs = ZoneInputs(
            base_temp=None if base is None else base + self.correction,
            enabled=zone.enabled,
            disabled_min_temp=self.disabled_min_temp,
            comfort_offset=zone.comfort_offset,
            eco_offset=zone.eco_offset,
            eco_relative=zone.eco_relative,
            away_eco_heating=self._away_eco,
            window_open=zone.window_open,
            bed_occupied=self.bed_occupied and zone.follow_bed,
            persons_home=persons_home,
            schedule_on=(schedule is not None and schedule.state == STATE_ON)
            or self.homeoffice_window(),
            winter=self.flags[const.FLAG_WINTER],
            party=self.flags[const.FLAG_PARTY],
            party_temp=self.party_temp,
            comfort_always=self.flags[const.FLAG_COMFORT_ALWAYS],
            eco=self.flags[const.FLAG_ECO] or zone.eco,
            outdoor_temp=_float_state(self.hass, self._outdoor_entity),
            frost_threshold=self._frost_threshold,
            sun_reduction=self._zone_sun_reduction(zone),
        )
        if zone.preheat and self._preheat_due(zone, inputs, schedule):
            inputs = replace(inputs, preheat=True)
        return inputs

    def _preheat_due(
        self, zone: Zone, inputs: ZoneInputs, schedule: State | None
    ) -> bool:
        """Muss die Zone jetzt vorheizen, damit sie zum nächsten Zeitplanstart warm ist?

        Die Vorlaufzeit ergibt sich aus dem Unterschied zwischen Komforttemperatur und
        aktueller Raumtemperatur mal Minuten je Kelvin, höchstens aber der Maximalzeit.
        Einmal gestartet, bleibt das Vorheizen bis zum Zeitplanstart (kein Flackern, wenn
        der Raum schneller warm wird als angenommen).
        """
        if inputs.schedule_on or schedule is None:
            zone.preheat_event = None
            return False
        if inputs.bed_occupied:
            return False
        next_event = _as_datetime(schedule.attributes.get("next_event"))
        if next_event is None:
            zone.preheat_event = None
            return False
        if zone.preheat_event == next_event:
            return True
        comfort = comfort_temperature(inputs)
        current = self._zone_temperature(zone)
        if comfort is None or current is None or current >= comfort:
            return False
        lead = min(self._preheat_max, (comfort - current) * self._preheat_min_per_k)
        if next_event - dt_util.utcnow() > timedelta(minutes=lead):
            return False
        zone.preheat_event = next_event
        return True

    def thermostat_temperature(self, zone: Zone) -> float | None:
        """Mittlere Messung der Thermostate (nur Thermostate mit Messwert)."""
        values = []
        for entity_id in zone.thermostats:
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            value = _float_attr(state.attributes.get("current_temperature"))
            if value is not None:
                values.append(value)
        return sum(values) / len(values) if values else None

    def room_temperature(self, zone: Zone) -> float | None:
        """Messung des Raumfühlers der Zone, None ohne Fühler oder ohne gültigen Wert."""
        return _float_state(self.hass, zone.room_sensor)

    def _zone_temperature(self, zone: Zone) -> float | None:
        """Raumtemperatur: Raumfühler, sonst die Thermostate."""
        room = self.room_temperature(zone)
        return room if room is not None else self.thermostat_temperature(zone)

    @callback
    def request_update(self) -> None:
        """Neuberechnung anfordern. Mehrere Anforderungen werden zusammengefasst."""
        if not self._started:
            return
        self._dirty = True
        if not self._running:
            self._running = True
            self.entry.async_create_background_task(
                self.hass, self._async_run(), f"{const.DOMAIN} update"
            )

    async def _async_run(self) -> None:
        try:
            while self._dirty:
                self._dirty = False
                self._compute()
                for zone in self.zones.values():
                    await self._async_apply(zone)
                self._update_problems()
        except Exception:
            _LOGGER.exception("Fehler bei der Heizungssteuerung")
        finally:
            self._running = False

    def _compute(self) -> None:
        persons_home = self._persons_home()
        for zone in self.zones.values():
            inputs = self._inputs(zone, persons_home)
            zone.decision = decide(inputs)
            zone.sun_reduction = inputs.sun_reduction
            # Abgezogen wird nur bei Komfort (siehe engine.decide), sonst steht 0
            zone.sun_applied = (
                inputs.sun_reduction
                if zone.decision.mode is HvacTarget.HEAT
                and zone.decision.reason
                in (Reason.SCHEDULE_COMFORT, Reason.COMFORT_FORCED)
                else 0.0
            )
            if (
                zone.manual_until is not None
                and zone.decision.reason is not zone.manual_reason
            ):
                self._clear_manual(zone)  # nächster Wechsel beendet die Pause
            zone.comfort_temp = comfort_temperature(inputs)
            zone.eco_temp = eco_temperature(inputs)
        async_dispatcher_send(self.hass, const.signal_update(self.entry.entry_id))

    # --- Befehle an die Thermostate --------------------------------------------------------

    async def _async_apply(self, zone: Zone) -> None:
        """Sendet Modus und Temperatur nur an Thermostate, deren Wert abweicht.

        Ein abgelehnter Befehl wird als Problem der Zone vermerkt; die übrigen Zonen
        werden trotzdem weiter bedient.
        """
        try:
            await self._async_send(zone)
        except HomeAssistantError as error:
            _LOGGER.warning("Zone %s: Befehl abgelehnt: %s", zone.name, error)
            zone.command_failed = True
        else:
            zone.command_failed = False

    async def _async_send(self, zone: Zone) -> None:
        decision = zone.decision
        if decision is None:
            return

        mode_changes = [
            entity_id
            for entity_id in zone.thermostats
            if (state := self.hass.states.get(entity_id)) is not None
            and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            and state.state != decision.mode.value
        ]
        if mode_changes:
            _LOGGER.info(
                "Zone %s: setze Modus %s (%s) für %s",
                zone.name,
                decision.mode.value,
                decision.reason.value,
                mode_changes,
            )
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": mode_changes, "hvac_mode": decision.mode.value},
                blocking=True,
            )

        if decision.mode is not HvacTarget.HEAT or decision.temperature is None:
            return
        if zone.manual_until is not None:
            return  # von Hand verstellt: Temperatur nicht überschreiben
        if mode_changes and const.SETTLE_DELAY > 0:
            await asyncio.sleep(const.SETTLE_DELAY)

        # Je Thermostat auf dessen erlaubten Bereich begrenzen (z. B. tado: 5-25 °C),
        # sonst lehnt climate.set_temperature den Wert ab und der alte Sollwert bleibt.
        changes: dict[float, list[str]] = {}
        for entity_id in zone.thermostats:
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            target = _clamp_to_thermostat(float(decision.temperature), state)
            if _float_attr(state.attributes.get("temperature")) != target:
                changes.setdefault(target, []).append(entity_id)
        for target, entity_ids in changes.items():
            _LOGGER.info(
                "Zone %s: setze Temperatur %s (%s) für %s",
                zone.name,
                target,
                decision.reason.value,
                entity_ids,
            )
            await self.hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": entity_ids, "temperature": target},
                blocking=True,
            )
            zone.sent_at = dt_util.utcnow()
            for entity_id in entity_ids:
                zone.last_sent[entity_id] = target


_PROBLEM_TEXTS: dict[str, dict[str, str]] = {
    "de": {
        const.PROBLEM_UNAVAILABLE: "{zone}: Thermostat seit über {minutes} Minuten nicht erreichbar.",
        const.PROBLEM_COMMAND: "{zone}: Das Thermostat hat einen Befehl abgelehnt.",
        const.PROBLEM_WINDOW: "{zone}: Fenster ist ungewöhnlich lange offen.",
    },
    "en": {
        const.PROBLEM_UNAVAILABLE: "{zone}: thermostat unreachable for over {minutes} minutes.",
        const.PROBLEM_COMMAND: "{zone}: the thermostat rejected a command.",
        const.PROBLEM_WINDOW: "{zone}: window has been open unusually long.",
    },
}


def _problem_message(hass: HomeAssistant, zone: str, problem: str) -> str:
    """Meldungstext in der Sprache von Home Assistant (Deutsch, sonst Englisch)."""
    texts = _PROBLEM_TEXTS["de" if hass.config.language.startswith("de") else "en"]
    return texts[problem].format(zone=zone, minutes=const.UNAVAILABLE_ALERT_MINUTES)


def _clamp_to_thermostat(target: float, state: State) -> float:
    """Zieltemperatur auf min_temp/max_temp des Thermostats begrenzen."""
    low = _float_attr(state.attributes.get("min_temp"))
    high = _float_attr(state.attributes.get("max_temp"))
    if low is not None:
        target = max(target, low)
    if high is not None:
        target = min(target, high)
    return target


def _as_datetime(value: object) -> datetime | None:
    """Zeitpunkt aus einem Attribut (datetime oder ISO-Text), None wenn nicht lesbar."""
    if isinstance(value, datetime):
        return dt_util.as_utc(value)
    if isinstance(value, str):
        parsed = dt_util.parse_datetime(value)
        return None if parsed is None else dt_util.as_utc(parsed)
    return None


def _float_attr(value: object) -> float | None:
    """Attributwert als Zahl, None wenn nicht gesetzt oder keine Zahl."""
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
