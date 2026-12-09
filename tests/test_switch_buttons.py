import unittest
from unittest import mock

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.piston.button import BUTTONS, DeckyPowerButton, DeckyWakeButton
from custom_components.piston.client import AuthFailed, VersionSkew
from custom_components.piston.switch import DesktopModeSwitch
from .entityutil import connect, make_coordinator


class SwitchTests(unittest.IsolatedAsyncioTestCase):
    def sw(self, session="game"):
        coord = make_coordinator()
        connect(coord, device={"session": session})
        return DesktopModeSwitch(coord), coord

    async def test_state_follows_the_reported_session(self):
        sw, coord = self.sw("game")
        self.assertEqual((sw.is_on, sw.available), (False, True))
        coord.on_state("device", {"session": "desktop"})
        self.assertEqual((sw.is_on, sw.available), (True, True))

    async def test_turn_on_and_off_send_the_session_commands(self):
        sw, coord = self.sw("game")
        await sw.async_turn_on()
        coord.on_state("device", {"session": "desktop"})
        await sw.async_turn_off()
        self.assertEqual(coord.client.calls, [("power", {"action": "desktop"}), ("power", {"action": "game"})])

    async def test_unavailable_when_offline_or_session_unknown(self):
        sw, coord = self.sw("unknown")
        self.assertFalse(sw.available)
        coord.on_state("device", {"session": "game"})
        coord.on_connection(False)
        self.assertFalse(sw.available)

    async def test_offline_command_is_a_user_error(self):
        sw, coord = self.sw()
        coord.client.connected = False
        with self.assertRaises(HomeAssistantError):
            await sw.async_turn_off()


class ButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_buttons_send_the_right_actions_and_follow_the_connection(self):
        coord = make_coordinator()
        connect(coord)
        buttons = [DeckyPowerButton(coord, key, action) for key, action in BUTTONS]
        for b in buttons:
            await b.async_press()
        self.assertEqual([c[1]["action"] for c in coord.client.calls], ["restart", "restart_steam"])
        self.assertEqual([b.unique_id for b in buttons], ["dev123abc456_restart_device", "dev123abc456_restart_steam"])
        coord.on_connection(False)
        self.assertFalse(any(b.available for b in buttons))

    async def test_pressing_while_offline_is_a_user_error(self):
        coord = make_coordinator()
        connect(coord)
        coord.client.connected = False
        with self.assertRaises(HomeAssistantError):
            await DeckyPowerButton(coord, "restart_steam", "restart_steam").async_press()


class WakeButtonTests(unittest.IsolatedAsyncioTestCase):
    MAC = "aa:bb:cc:dd:ee:ff"

    async def test_available_whenever_a_mac_is_known_whatever_the_connection_says(self):
        coord = make_coordinator(data={"mac": self.MAC})
        button = DeckyWakeButton(coord)
        self.assertTrue(button.available)                       # never connected, power unknown
        coord.on_problem(AuthFailed("rejected"))
        self.assertTrue(button.available)                       # the media player is unavailable now
        coord.on_problem(VersionSkew("old"))
        self.assertTrue(button.available)
        coord.problem = None
        connect(coord)
        coord.on_event("going_to_sleep", {})
        self.assertTrue(button.available)

    async def test_the_mac_from_the_device_group_is_enough(self):
        coord = make_coordinator()
        button = DeckyWakeButton(coord)
        self.assertFalse(button.available)                      # no MAC anywhere: nothing it could do
        coord.on_state("device", {"mac": self.MAC})
        self.assertTrue(button.available)

    async def test_press_sends_the_magic_packet_through_the_shared_helper(self):
        coord = make_coordinator(data={"mac": self.MAC})
        coord.on_problem(AuthFailed("rejected"))
        with mock.patch("custom_components.piston.wol.send_magic_packet", mock.AsyncMock()) as send:
            await DeckyWakeButton(coord).async_press()
        send.assert_awaited_once_with(self.MAC, "255.255.255.255")

    async def test_press_without_a_mac_is_a_user_error(self):
        with self.assertRaises(ServiceValidationError):
            await DeckyWakeButton(make_coordinator()).async_press()

    async def test_key_translation_icon_and_unique_id(self):
        button = DeckyWakeButton(make_coordinator())
        self.assertEqual((button._attr_translation_key, button._attr_icon, button._attr_unique_id),
                         ("wake", "mdi:power", "dev123abc456_wake"))
        self.assertIsNone(getattr(button, "_attr_device_class", None))  # no restart class, unlike the restart buttons

    async def test_setup_adds_it_with_the_restart_buttons(self):
        from custom_components.piston import button as platform
        coord = make_coordinator()
        coord.entry.runtime_data = coord
        added = []
        await platform.async_setup_entry(None, coord.entry, added.extend)
        self.assertEqual([type(b).__name__ for b in added], ["DeckyPowerButton"] * len(BUTTONS) + ["DeckyWakeButton"])
