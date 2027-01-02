"""The test plugin's helpers, from the plugin this Home Assistant has.

Home Assistant publishes its own from 2026.11; older releases have only
pytest-homeassistant-custom-component. Their fixtures have the same names.
"""

try:
    from pytest_homeassistant.common import MockConfigEntry
    from pytest_homeassistant.typing import ClientSessionGenerator
except ModuleNotFoundError:
    # compat(2026.11): delete this module, import from pytest_homeassistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

__all__ = ["ClientSessionGenerator", "MockConfigEntry"]
