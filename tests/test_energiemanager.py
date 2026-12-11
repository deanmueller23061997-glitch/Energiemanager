"""Ende-zu-Ende in einem echten Home Assistant: Erkennung, Assistent, Steuerung, Ändern."""
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from custom_components.energiemanager.const import DOMAIN


def registriere(hass):
    reg = er.async_get(hass)
    E = [("sensor", "fronius", "1234-power_grid_import", "fronius_netzbezug"),
         ("sensor", "fronius", "1234-power_grid_export", "fronius_einspeisung"),
         ("sensor", "fronius", "1234-power_photovoltaics", "fronius_pv"),
         ("sensor", "fronius", "1234-state_of_charge", "fronius_soc"),
         ("sensor", "fronius", "1234-power_battery_charge", "fronius_laden"),
         ("sensor", "fronius", "1234-power_battery_discharge", "fronius_entladen"),
         ("select", "goecharger_api2", "goecharger_api2.goe_1_frc", "goe_1_frc"),
         ("number", "goecharger_api2", "goecharger_api2.goe_1_amp", "goe_1_amp"),
         ("binary_sensor", "goecharger_api2", "goecharger_api2.goe_1_car", "goe_1_car"),
         ("sensor", "forecast_solar", "abc-energy_production_today_remaining", "rest_heute"),
         ("sensor", "keba", "k1_charging_power", "keba_leistung")]
    for dom, plat, uid, oid in E:
        reg.async_get_or_create(dom, plat, uid, suggested_object_id=oid)
    pe = reg.async_get_or_create("sensor", "nordpool", "de_current_price", suggested_object_id="boersenpreis",
                                 unit_of_measurement="EUR/kWh")
    return reg


async def test_assistent_erkennung_und_eintrag(hass):
    registriere(hass)
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert r["step_id"] == "user"
    gef = r["description_placeholders"]["gefunden"]
    assert "Fronius" in gef and "go-e" in gef and "Forecast.Solar" in gef and "Nord Pool" in gef, gef
    assert "KEBA" in r["description_placeholders"]["hinweise"]

    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"vorschlaege": True})
    assert r["step_id"] == "netz" and "✓" in r["description_placeholders"]["erkannt"]
    # vorgeschlagene Werte stehen im Formular
    vorbelegt = {str(k): k.description["suggested_value"] for k in r["data_schema"].schema
                 if k.description and "suggested_value" in k.description}
    assert vorbelegt["sensor_netz_bezug"] == "sensor.fronius_netzbezug"

    # Leere Eingabe ohne Netzsensor -> Fehler
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"netz_umkehren": False})
    assert r["errors"] == {"base": "netz_fehlt"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {
        "sensor_netz_bezug": "sensor.fronius_netzbezug", "sensor_netz_einspeisung": "sensor.fronius_einspeisung",
        "sensor_pv": "sensor.fronius_pv", "netz_umkehren": False})
    assert r["step_id"] == "akku"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {
        "sensor_soc": "sensor.fronius_soc", "akku_min_soc": 20, "akku_umkehren": False,
        "sensor_akku_laden": "sensor.fronius_laden", "sensor_akku_entladen": "sensor.fronius_entladen"})
    assert r["errors"] == {"base": "akku_kwh_fehlt"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {
        "sensor_soc": "sensor.fronius_soc", "akku_kwh": 10, "akku_min_soc": 20, "akku_umkehren": False,
        "sensor_akku_laden": "sensor.fronius_laden", "sensor_akku_entladen": "sensor.fronius_entladen"})
    assert r["step_id"] == "sonne"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {
        "sensor_prognose_rest": "sensor.rest_heute", "sensor_preis": "sensor.boersenpreis",
        "preis_in_euro": True, "dynamischer_tarif": False})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {
        "wp_schalter": "switch.sg_ready", "wp_leistung_w": 1500})
    assert r["step_id"] == "wallbox"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {
        "wb_schalter": "select.goe_1_frc", "wb_strom": "number.goe_1_amp", "wb_auto": "binary_sensor.goe_1_car",
        "wb_option_an": "2", "wb_option_aus": "1", "wb_phasen": "3", "wb_min_a": 6, "wb_max_a": 16, "wb_netzladen_a": 0})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"geraet_leistung_w": 500})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"probelauf": False})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    d = r["data"]
    assert d["sensor_netz_bezug"] == "sensor.fronius_netzbezug" and d["wb_phasen"] == 3
    assert "geraet_schalter" not in d

    # zweite Einrichtung nicht möglich
    r2 = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert r2["type"] is FlowResultType.ABORT


DATEN = {"sensor_netz_bezug": "sensor.bezug", "sensor_netz_einspeisung": "sensor.einsp", "sensor_pv": "sensor.pv",
         "sensor_soc": "sensor.soc", "akku_kwh": 10, "akku_min_soc": 20,
         "sensor_akku_laden": "sensor.laden", "sensor_akku_entladen": "sensor.entladen",
         "sensor_preis": "sensor.preis", "preis_in_euro": True, "dynamischer_tarif": False,
         "wp_schalter": "switch.sg_ready", "wp_leistung_w": 1500,
         "wb_schalter": "select.goe_frc", "wb_option_an": "2", "wb_option_aus": "1", "wb_strom": "number.goe_amp",
         "wb_phasen": 3, "wb_min_a": 6, "wb_max_a": 16, "wb_netzladen_a": 0, "probelauf": False}


def zustand(hass, einsp=7000, preis=0.07):
    for e, v in {"sensor.bezug": 0, "sensor.einsp": einsp, "sensor.pv": 8000, "sensor.soc": 100,
                 "sensor.laden": 0, "sensor.entladen": 0, "sensor.preis": preis,
                 "switch.sg_ready": "off", "select.goe_frc": "1", "number.goe_amp": 6}.items():
        hass.states.async_set(e, str(v))


async def test_steuerung_schaltet_und_status(hass):
    zustand(hass)
    an = async_mock_service(hass, "homeassistant", "turn_on")
    sel = async_mock_service(hass, "select", "select_option")
    num = async_mock_service(hass, "number", "set_value")
    entry = MockConfigEntry(domain=DOMAIN, data=DATEN)
    entry.add_to_hass(hass)
    # ohne Wartezeit testen
    from custom_components.energiemanager import logik
    logik.STANDARD["ein_s"] = 0
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    st = hass.states.get("sensor.energiemanager_status")
    assert st is not None, [s.entity_id for s in hass.states.async_all()]
    assert st.state == "Das Haus läuft mit Sonnenstrom", st.state
    assert st.attributes["preis_ct"] == 7.0 and st.attributes["haus_w"] == 1000
    assert an and an[0].data["entity_id"] == "switch.sg_ready"
    assert sel and sel[0].data["option"] == "2"
    assert num and num[0].data["value"] == 7  # (7000 - 1500) / 690 = 7 A
    assert hass.states.get("switch.energiemanager_automatik").state == "on"
    namen = [g["name"] for g in st.attributes["geraete"]]
    assert namen == ["Wärmepumpe", "Auto", "Akku 100 %"], namen

    # negativer Preis -> Status
    zustand(hass, einsp=300, preis=-0.02)
    await entry.runtime_data.async_refresh()
    assert hass.states.get("sensor.energiemanager_preismodus").state == "negativ"

    # Automatik aus -> keine weiteren Schaltbefehle
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.energiemanager_automatik"}, blocking=True)
    vorher = len(an) + len(sel) + len(num)
    zustand(hass, einsp=9000)
    await entry.runtime_data.async_refresh()
    assert len(an) + len(sel) + len(num) == vorher
    assert hass.states.get("sensor.energiemanager_status").state == "Automatik ist aus"

    # Netzmessung fällt aus -> pausiert
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.energiemanager_automatik"}, blocking=True)
    hass.states.async_set("sensor.einsp", "unavailable")
    await entry.runtime_data.async_refresh()
    assert hass.states.get("sensor.energiemanager_status").state.startswith("Messung fehlt")
    logik.STANDARD["ein_s"] = 300


async def test_aendern_ueber_optionen(hass):
    zustand(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=DATEN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    r = await hass.config_entries.options.async_init(entry.entry_id)
    assert r["type"] is FlowResultType.MENU and "wallbox" in r["menu_options"]
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "wallbox"})
    assert r["step_id"] == "wallbox"
    # Wallbox entfernen (Felder leeren)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {
        "wb_phasen": "3", "wb_min_a": 6, "wb_max_a": 16, "wb_netzladen_a": 0})
    assert r["type"] is FlowResultType.MENU
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "speichern"})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert "wb_schalter" not in entry.options and entry.options["wp_schalter"] == "switch.sg_ready"
    namen = [g["name"] for g in hass.states.get("sensor.energiemanager_status").attributes["geraete"]]
    assert "Auto" not in namen, namen
