"""The notice that the controls changed, once, for an entry made before."""

import json
from pathlib import Path

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.bonaire_myclimate import repairs
from custom_components.bonaire_myclimate.const import (
    DOMAIN,
    ISSUE_CONTROLS,
    NAME,
    UPGRADING_URL,
)
from tests.integration.common import set_up
from tests.sim.unit import SimulatedUnit

# The repairs REST API, the same at every supported Home Assistant.
FIX_URL = "/api/repairs/issues/fix"


def notice(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_CONTROLS)


async def add(hass: HomeAssistant, minor_version: int = 1) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, version=1, minor_version=minor_version, data={}
    )
    entry.add_to_hass(hass)
    await set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def test_told_once(
    hass: HomeAssistant,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    entry = await add(hass)
    assert entry.minor_version == 2

    raised = notice(hass)
    assert raised is not None
    assert raised.severity is ir.IssueSeverity.WARNING
    assert raised.is_persistent
    assert raised.is_fixable

    # Once dismissed, a reload does not raise it again.
    ir.async_delete_issue(hass, DOMAIN, ISSUE_CONTROLS)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert notice(hass) is None


async def test_new_entry_not_told(
    hass: HomeAssistant,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    await add(hass, minor_version=2)

    assert notice(hass) is None


async def test_dismissed_by_confirming(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    await add(hass)
    assert notice(hass) is not None
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    client = await hass_client()

    response = await client.post(
        FIX_URL, json={"handler": DOMAIN, "issue_id": ISSUE_CONTROLS}
    )
    assert response.status == 200
    flow = await response.json()
    assert flow["step_id"] == "confirm"
    assert flow["description_placeholders"] == {"readme": UPGRADING_URL}

    response = await client.post(f"{FIX_URL}/{flow['flow_id']}")
    assert response.status == 200
    assert notice(hass) is None


async def test_deleting_the_entry_deletes_the_notice(
    hass: HomeAssistant,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    entry = await add(hass)
    assert notice(hass) is not None

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert notice(hass) is None


def test_text_links_to_the_readme() -> None:
    component = Path(repairs.__file__).parent
    strings = json.loads((component / "strings.json").read_text(encoding="utf-8"))
    issue = strings["issues"][ISSUE_CONTROLS]
    # hassfest: a fixable issue has a fix_flow, never a description.
    assert "description" not in issue
    text = issue["fix_flow"]["step"]["confirm"]["description"]
    assert "({readme})" in text
