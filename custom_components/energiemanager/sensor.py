"""Sensoren: Status (mit allen Daten für die Karte), Überschuss, Preismodus."""
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfPower

from .entity import EnergieEntity

KARTE = ("pv_w", "netz_w", "akku_w", "haus_w", "soc", "preis_ct", "preismodus", "status_text", "ton",
         "automatik", "probelauf", "hat_akku", "hat_preis", "geraete", "wallbox_a")


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    async_add_entities([Status(c), Ueberschuss(c), Preismodus(c)])


class Status(EnergieEntity, SensorEntity):
    def __init__(self, c):
        super().__init__(c, "status")

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("status")

    @property
    def extra_state_attributes(self):
        d = self.coordinator.data or {}
        return {k: d.get(k) for k in KARTE}


class Ueberschuss(EnergieEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT

    def __init__(self, c):
        super().__init__(c, "ueberschuss")

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("ueberschuss_w")


class Preismodus(EnergieEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["negativ", "guenstig", "normal", "teuer"]

    def __init__(self, c):
        super().__init__(c, "preismodus")

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("preismodus")
