"""Diagnostics support for VeSync."""

from typing import Any

from pyvesync import VeSync
from pyvesync.base_devices import VeSyncBaseDevice

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import AnyDeviceEntry

from .common import device_id
from .const import DOMAIN
from .coordinator import VesyncConfigEntry

# Thermostat routines have names chosen by the user
TO_REDACT = {"routines"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: VesyncConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    manager: VeSync = config_entry.runtime_data.manager

    return {
        DOMAIN: {
            "Total Device Count": len(manager.devices),
            "bulb_count": len(manager.devices.bulbs),
            "fan_count": len(manager.devices.fans),
            "humidifers_count": len(manager.devices.humidifiers),
            "air_purifiers": len(manager.devices.air_purifiers),
            "outlets_count": len(manager.devices.outlets),
            "switch_count": len(manager.devices.switches),
            "timezone": manager.time_zone,
        },
        "devices": [_device_as_dict(device) for device in manager.devices],
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, config_entry: VesyncConfigEntry, device: AnyDeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for a device entry."""
    manager: VeSync = config_entry.runtime_data.manager
    vesync_device_id = next(iden[1] for iden in device.identifiers if iden[0] == DOMAIN)

    vesync_device = next(
        dev for dev in manager.devices if device_id(dev) == vesync_device_id
    )

    return _device_as_dict(vesync_device)


def _device_as_dict(device: VeSyncBaseDevice[Any]) -> dict[str, Any]:
    """Return the values of a VeSync device that are safe to share.

    Names, identifiers and raw API responses are left out on purpose.
    """
    response = device.last_response
    return {
        "device_type": device.device_type,
        "product_type": device.product_type,
        "type": device.type,
        "sub_device_no": device.sub_device_no,
        "config_module": device.config_module,
        "connection_type": device.connection_type,
        "device_region": device.device_region,
        "current_firm_version": device.current_firm_version,
        "latest_firm_version": device.latest_firm_version,
        "features": device.features,
        "last_response": {
            "name": response.name,
            "error_type": response.error_type,
            "message": response.message,
            "code": response.code,
        }
        if response
        else None,
        "state": async_redact_data(device.state.to_dict(), TO_REDACT),
    }
