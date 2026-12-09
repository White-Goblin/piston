"""Restart buttons, and the Wake button (Wake on LAN that stays usable when the media player is not)."""
from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity

from .entity import DeckyEntity
from .wol import async_wake, known_mac

# The device runs commands one at a time anyway; one call at a time is the natural limit for restarts.
PARALLEL_UPDATES = 1

BUTTONS = (
    ("restart_device", "restart"),
    ("restart_steam", "restart_steam"),
)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities([*(DeckyPowerButton(coordinator, key, action) for key, action in BUTTONS), DeckyWakeButton(coordinator)])


class DeckyPowerButton(DeckyEntity, ButtonEntity):
    _attr_device_class = ButtonDeviceClass.RESTART

    def __init__(self, coordinator, key: str, action: str):
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._action = action

    async def async_press(self) -> None:
        await self._command("power", {"action": self._action})


class DeckyWakeButton(DeckyEntity, ButtonEntity):
    """Sends the magic packet. Available whenever a MAC is known, even while the device is off or asleep, the pairing
    failed or the versions differ: Home Assistant refuses to call an unavailable entity, and in those cases the media
    player (and its turn_on) is unavailable or may be wrong about the device being awake."""

    _attr_translation_key = "wake"
    _attr_icon = "mdi:power"

    def __init__(self, coordinator):
        super().__init__(coordinator, "wake")

    @property
    def available(self) -> bool:
        return known_mac(self.coordinator) is not None

    async def async_press(self) -> None:
        await async_wake(self.coordinator)
