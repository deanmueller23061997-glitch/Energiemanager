import pytest
from unittest.mock import patch

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def ohne_frontend():
    # Frontend/HTTP sind im Testsystem nicht vorhanden; Kartenauslieferung separat geprüft
    with patch("custom_components.energiemanager.async_setup", return_value=True), \
         patch("homeassistant.loader.Integration.dependencies", new=[]):
        yield
