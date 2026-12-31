"""Repairs for the AirLino integration."""

from typing import Any

from airlino_api import AirlinoApiConnectionError, AirlinoApiError
import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant

from .coordinator import AirlinoDataUpdateCoordinator, async_get_group_lock


class MasterNotFoundRepairFlow(RepairsFlow):
    """Unlink a receiver whose multiroom master cannot be found."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow."""
        self._entry_id = entry_id

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Start the flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask for confirmation, then unlink the receiver."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        coordinator = getattr(entry, "runtime_data", None)
        if entry is None or not isinstance(coordinator, AirlinoDataUpdateCoordinator):
            return self.async_abort(reason="device_not_loaded")

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                async with async_get_group_lock(self.hass):
                    await coordinator.api.async_receiver_unlink()
            except (AirlinoApiConnectionError, AirlinoApiError):
                errors["base"] = "cannot_connect"
            else:
                await coordinator.async_request_refresh()
                return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "name": coordinator.device_info.get("devicename") or entry.title
            },
            errors=errors,
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the flow to fix an AirLino repair issue."""
    assert data is not None
    return MasterNotFoundRepairFlow(str(data["entry_id"]))
