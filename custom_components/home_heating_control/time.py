"""Zeitfenster für den Homeoffice-Modus (von / bis)."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from . import HeatingConfigEntry
from .controller import HeatingController
from .entity import HeatingEntity, global_device


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HeatingConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Beginn und Ende des Homeoffice-Fensters anlegen."""
    async_add_entities(
        [
            HomeofficeTime(entry.runtime_data, "start"),
            HomeofficeTime(entry.runtime_data, "end"),
        ]
    )


class HomeofficeTime(HeatingEntity, TimeEntity, RestoreEntity):
    """Beginn oder Ende des Homeoffice-Zeitfensters. Startwert kommt aus den Einstellungen."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, controller: HeatingController, kind: str) -> None:
        super().__init__(controller)
        self._kind = kind
        self._attr_translation_key = f"homeoffice_{kind}"
        self._attr_unique_id = f"{controller.entry.entry_id}_homeoffice_{kind}"
        self._attr_device_info = global_device(controller)

    @property
    def native_value(self) -> time:
        """Aktueller Wert aus dem Controller."""
        c = self.controller
        return c.homeoffice_start if self._kind == "start" else c.homeoffice_end

    async def async_added_to_hass(self) -> None:
        """Letzten Wert wiederherstellen, sonst bleibt der Wert aus den Einstellungen."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is None:
            return
        parsed = dt_util.parse_time(last.state)
        if parsed is None:
            return
        if self._kind == "start":
            self.controller.set_homeoffice_window(
                start=parsed, update=False, validate=False
            )
        else:
            self.controller.set_homeoffice_window(
                end=parsed, update=False, validate=False
            )

    async def async_set_value(self, value: time) -> None:
        """Neuen Wert übernehmen (Ende muss nach dem Beginn liegen)."""
        if self._kind == "start":
            self.controller.set_homeoffice_window(start=value)
        else:
            self.controller.set_homeoffice_window(end=value)
        self.async_write_ha_state()
