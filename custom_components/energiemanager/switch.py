"""Schalter „Automatik“: aus = Energiemanager beobachtet nur, schaltet nichts."""
from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.restore_state import RestoreEntity

from .entity import EnergieEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Automatik(entry.runtime_data)])


class Automatik(EnergieEntity, SwitchEntity, RestoreEntity):
    def __init__(self, c):
        super().__init__(c, "automatik")

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if (alt := await self.async_get_last_state()) is not None:
            self.coordinator.automatik = alt.state != "off"

    @property
    def is_on(self):
        return self.coordinator.automatik

    async def async_turn_on(self, **kwargs):
        await self._setze(True)

    async def async_turn_off(self, **kwargs):
        await self._setze(False)

    async def _setze(self, wert):
        self.coordinator.automatik = wert
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()
