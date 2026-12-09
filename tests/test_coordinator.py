import asyncio
import unittest
from unittest import mock

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.issue_registry import IssueRegistry

import custom_components.piston as integration
from custom_components.piston import client as c, config_flow as cf
from custom_components.piston.binary_sensor import ConnectivitySensor
from custom_components.piston.coordinator import DeckyCoordinator
from piston_device.pairing import PairingManager
from piston_device.server import ProtocolServer
from .stdlib_transport import StdTransport

SECRET = b"s" * 32


def entry(**extra):
    return ConfigEntry(data={"device_id": "dev123abc456", "secret": SECRET.hex(), "host": "127.0.0.1", "port": 1,
                             "name": "Box", **extra}, options=extra.pop("options", {}), unique_id="dev123abc456",
                       entry_id="e1")


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = HomeAssistant()
        self.coord = DeckyCoordinator(self.hass, entry(), off_timeout=0.1)
        self.addCleanup(self.coord.shutdown)
        self.notified = 0
        self.coord.async_add_listener(lambda: setattr(self, "notified", self.notified + 1))

    async def test_never_seen_device_is_unknown_then_off_after_the_timeout(self):
        self.assertEqual((self.coord.power, self.coord.connected), ("unknown", False))
        sensor = ConnectivitySensor(self.coord)
        self.assertFalse(sensor.is_on)
        self.assertTrue(sensor.available)  # connectivity stays available so it can say "off"
        self.assertIsNotNone(self.coord._off_handle)
        await asyncio.sleep(0.25)
        self.assertEqual(self.coord.power, "off")

    async def test_a_connection_before_the_timeout_is_on_and_stops_the_timer(self):
        self.coord.on_connection(True)
        self.assertEqual(self.coord.power, "on")
        self.assertIsNone(self.coord._off_handle)
        await asyncio.sleep(0.25)
        self.assertEqual(self.coord.power, "on")

    async def test_a_group_the_integration_has_no_entities_for_is_kept_and_harmless(self):
        # The protocol grows by adding groups (sendspin): an older integration must carry on when one arrives
        self.coord.on_connection(True)
        self.coord.on_state("device", {"device_id": "d1", "name": "Box"})
        before = self.notified
        self.coord.on_state("sendspin", {"enabled": True, "status": "waiting"})
        self.assertEqual(self.coord.groups["sendspin"]["status"], "waiting")
        self.assertEqual(self.coord.groups["device"]["name"], "Box")
        self.assertEqual((self.coord.power, self.notified), ("on", before + 1))

    async def test_the_sendspin_group_is_exposed_and_dropped_with_the_other_live_state(self):
        self.assertIsNone(self.coord.sendspin)                        # an older plugin, or nothing yet
        self.coord.on_connection(True)
        group = {"enabled": True, "status": "connected", "name": "Box", "port": 8928, "server_name": "Music Assistant"}
        self.coord.on_state("sendspin", group)
        self.assertEqual(self.coord.sendspin, group)
        self.coord.on_event("going_to_sleep", {"reason": "suspend"})  # live state: gone as soon as the device may be asleep
        self.assertIsNone(self.coord.sendspin)

    async def test_the_sendspin_group_is_never_restored(self):
        self.coord.restore({"sendspin": {"enabled": True, "status": "streaming", "name": "Box"}, "audio": {"mode": "cec"}}, None)
        self.assertIsNone(self.coord.sendspin)
        self.assertIn("audio", self.coord.groups)

    async def test_set_sendspin_runs_the_device_command(self):
        self.coord.client = mock.Mock(command=mock.AsyncMock(return_value={}))
        await self.coord.async_set_sendspin(False)
        await self.coord.async_set_sendspin(True)
        self.assertEqual(self.coord.client.command.await_args_list,
                         [mock.call("sendspin_enable", {"enabled": False}), mock.call("sendspin_enable", {"enabled": True})])

    async def test_set_sendspin_while_offline_raises_device_offline(self):
        self.coord.client = None
        with self.assertRaises(c.DeviceOffline):
            await self.coord.async_set_sendspin(True)

    async def test_connect_disconnect_marks_entities_and_connectivity(self):
        sensor = ConnectivitySensor(self.coord)
        self.coord.on_connection(True)
        self.assertEqual((self.coord.power, sensor.is_on), ("on", True))
        self.coord.on_connection(False)
        self.assertFalse(sensor.is_on)

    # --- power model: shutdown announcement, silent loss, logging, last_connected ----------

    LOGGER = "custom_components.piston.coordinator"

    async def test_a_shutdown_announcement_is_off_at_once_without_waiting_for_the_timeout(self):
        self.coord.on_connection(True)
        self.coord.on_event("shutting_down", {"reason": "shutdown"})
        self.assertEqual((self.coord.power, self.coord.sleeping), ("off", False))
        self.assertIsNone(self.coord._off_handle)
        self.coord.on_connection(False)                    # the connection then drops: still off, no timer to start
        self.assertEqual(self.coord.power, "off")
        self.assertIsNone(self.coord._off_handle)

    async def test_a_shutdown_while_asleep_is_off(self):
        self.coord.on_connection(True)
        self.coord.on_event("going_to_sleep", {})
        self.coord.on_event("shutting_down", {"reason": "restart"})
        self.assertEqual((self.coord.power, self.coord.sleeping), ("off", False))

    async def test_a_connection_after_a_shutdown_is_on_again(self):
        self.coord.on_event("shutting_down", {"reason": "shutdown"})
        self.coord.on_connection(True)
        self.assertEqual(self.coord.power, "on")

    async def test_standby_after_a_sleep_announcement_does_not_start_the_off_timer(self):
        self.coord.on_connection(True)
        self.coord.on_event("going_to_sleep", {})
        self.coord.on_connection(False)
        self.assertEqual(self.coord.power, "standby")
        self.assertIsNone(self.coord._off_handle)

    async def test_a_silent_drop_becomes_off_after_the_timeout(self):
        self.coord.on_connection(True)
        self.coord.on_connection(False)
        self.assertEqual(self.coord.power, "unknown")      # awake, asleep or off: not known until the timeout
        self.assertIsNotNone(self.coord._off_handle)
        await asyncio.sleep(0.25)
        self.assertEqual(self.coord.power, "off")

    async def test_unavailable_and_back_online_are_each_logged_once(self):
        with self.assertLogs(self.LOGGER, "INFO") as logs:
            self.coord.on_connection(True)
            self.coord.on_event("going_to_sleep", {})      # unavailable (standby)
            self.coord.on_connection(False)
            self.coord.on_event("shutting_down", {})       # standby -> off: not logged again
            await asyncio.sleep(0.25)
            self.coord.on_connection(True)                 # back online
            self.coord.on_connection(True)
        messages = [m.split(":", 2)[-1] for m in logs.output]
        self.assertEqual(sum("unavailable" in m for m in messages), 1)
        self.assertEqual(sum("back online" in m for m in messages), 1)

    async def test_a_silent_drop_is_logged_once_through_unknown_and_off(self):
        with self.assertLogs(self.LOGGER, "INFO") as logs:
            self.coord.on_connection(True)
            self.coord.on_connection(False)                # unknown: unavailable
            await asyncio.sleep(0.25)                      # unknown -> off: not logged again
        self.assertEqual(self.coord.power, "off")
        self.assertEqual(sum("unavailable" in m for m in logs.output), 1)
        self.assertIn("unavailable (unknown)", logs.output[-1])

    async def test_after_shutdown_a_late_connection_loss_starts_no_timer(self):
        self.coord.on_connection(True)
        self.coord.shutdown()
        self.coord.on_connection(False)                    # what stopping the client reports while unloading
        self.assertIsNone(self.coord._off_handle)

    async def test_a_second_outage_is_logged_again(self):
        with self.assertLogs(self.LOGGER, "INFO") as logs:
            for _ in range(2):
                self.coord.on_connection(True)
                self.coord.on_event("going_to_sleep", {})
        self.assertEqual(sum("unavailable" in m for m in logs.output), 2)
        self.assertEqual(sum("back online" in m for m in logs.output), 1)

    async def test_last_connected_is_the_last_moment_there_was_a_connection(self):
        from datetime import datetime, timezone
        clock = [datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)]
        coord = DeckyCoordinator(self.hass, entry(), off_timeout=0.1, now=lambda: clock[0])
        self.addCleanup(coord.shutdown)
        self.assertIsNone(coord.last_connected)
        coord.on_connection(True)
        self.assertEqual(coord.last_connected, clock[0])
        clock[0] = datetime(2026, 11, 6, 8, 0, tzinfo=timezone.utc)      # three days connected, then it drops
        coord.on_connection(False)
        self.assertEqual(coord.last_connected, clock[0])                  # not the start of the connection

    async def test_sleep_announcement_gives_standby_immediately(self):
        self.coord.on_connection(True)
        self.coord.on_event("going_to_sleep", {})
        self.coord.on_connection(False)
        self.assertEqual(self.coord.power, "standby")
        await asyncio.sleep(0.2)
        self.assertEqual(self.coord.power, "standby")  # the timeout does not turn standby into off

    async def test_standby_shows_at_once_even_if_the_connection_survives_the_suspend(self):
        self.coord.on_connection(True)
        self.coord.on_event("going_to_sleep", {})
        self.assertEqual((self.coord.power, self.coord.connected), ("standby", True))
        self.coord.on_event("resumed", {})
        self.assertEqual((self.coord.power, self.coord.sleeping), ("on", False))

    async def test_entities_and_connectivity_go_unavailable_while_the_device_sleeps(self):
        from custom_components.piston.button import DeckyPowerButton
        self.coord.on_connection(True)
        sensor, button = ConnectivitySensor(self.coord), DeckyPowerButton(self.coord, "restart_steam", "restart_steam")
        self.assertEqual((sensor.is_on, button.available), (True, True))
        self.coord.on_event("going_to_sleep", {})
        self.assertEqual((sensor.is_on, button.available, self.coord.online), (False, False, False))
        self.coord.on_event("resumed", {})
        self.assertEqual((sensor.is_on, button.available), (True, True))

    async def test_silent_drop_is_unknown_until_the_timeout_then_off(self):
        self.coord.on_connection(True)
        self.coord.on_connection(False)
        self.assertEqual(self.coord.power, "unknown")
        await asyncio.sleep(0.25)
        self.assertEqual(self.coord.power, "off")

    async def test_reconnect_cancels_the_timeout_and_clears_sleep(self):
        self.coord.on_connection(True)
        self.coord.on_event("going_to_sleep", {})
        self.coord.on_connection(False)
        self.coord.on_connection(True)
        self.assertEqual((self.coord.power, self.coord.sleeping), ("on", False))

    # --- the power level group (status hardening) ---------------------------------------------------

    def asleep_with_client(self):
        self.coord.client = mock.Mock()
        self.coord.on_connection(True)
        self.coord.on_event("going_to_sleep", {"reason": "suspend"})
        return self.coord.client

    async def test_a_power_frame_heals_a_lost_resumed_edge(self):
        from custom_components.piston.media_player import DeckyMediaPlayer
        self.asleep_with_client()
        player = DeckyMediaPlayer(self.coord)
        self.assertEqual(str(player.state), "standby")
        self.coord.on_state("power", {"state": "awake"})            # the `resumed` event never arrived
        self.assertEqual((self.coord.power, self.coord.sleeping, self.coord.online), ("on", False, True))
        self.assertEqual(str(player.state), "idle")
        self.assertTrue(self.coord.has_power_group)

    async def test_a_power_frame_saying_sleep_gives_standby_and_drops_live_state(self):
        self.coord.on_connection(True)
        self.coord.on_state("media", {"title": "Ep"})
        self.coord.on_state("power", {"state": "going_to_sleep"})   # the going_to_sleep event never arrived
        self.assertEqual((self.coord.power, self.coord.sleeping), ("standby", True))
        self.assertNotIn("media", self.coord.groups)
        self.assertEqual(self.coord.groups["power"], {"state": "going_to_sleep"})

    async def test_a_reconnect_whose_snapshot_says_going_to_sleep_is_on_then_standby(self):
        self.coord.on_connection(True)
        self.assertEqual(self.coord.power, "on")
        self.coord.on_state("power", {"state": "going_to_sleep"})
        self.assertEqual(self.coord.power, "standby")
        self.assertIsNone(self.coord._off_handle)

    async def test_a_malformed_power_frame_is_dropped_and_leaves_power_unchanged(self):
        self.asleep_with_client()
        for bad in ({"state": "hibernating"}, {}, {"state": None}):
            self.coord.on_state("power", bad)
        self.assertEqual((self.coord.power, self.coord.has_power_group), ("standby", False))
        self.assertNotIn("power", self.coord.groups)

    async def test_a_power_frame_that_agrees_changes_nothing_and_extra_keys_are_dropped(self):
        self.coord.on_connection(True)
        with self.assertNoLogs(self.LOGGER, "INFO"):
            self.coord.on_state("power", {"state": "awake", "extra": 1})
        self.assertEqual((self.coord.power, self.coord.groups["power"]), ("on", {"state": "awake"}))

    async def test_a_live_frame_while_standby_requests_a_resync(self):
        client = self.asleep_with_client()
        self.coord.on_state("sensors", {"cpu_load": 3})             # an older plugin: no power group
        client.request_resync.assert_called_once_with()
        self.assertEqual(self.coord.power, "standby")              # the resync's reply settles it, not this frame

    async def test_no_resync_while_on_or_when_not_connected(self):
        self.coord.client = mock.Mock()
        self.coord.on_connection(True)
        self.coord.on_state("sensors", {"cpu_load": 3})
        self.coord.on_event("going_to_sleep", {})
        self.coord.on_connection(False)
        self.coord.on_state("sensors", {"cpu_load": 4})
        self.coord.client.request_resync.assert_not_called()

    async def test_the_power_group_is_live_state_reset_with_the_connection_and_never_restored(self):
        self.coord.on_connection(True)
        self.coord.on_state("power", {"state": "awake"})
        self.coord.on_connection(False)
        self.assertEqual((self.coord.has_power_group, "power" in self.coord.groups), (False, False))
        self.coord.restore({"power": {"state": "awake"}}, None)
        self.assertNotIn("power", self.coord.groups)

    async def test_edge_events_still_work_after_a_power_frame(self):
        self.coord.on_connection(True)
        self.coord.on_state("power", {"state": "awake"})
        self.coord.on_event("going_to_sleep", {})
        self.assertEqual(self.coord.power, "standby")
        self.coord.on_event("resumed", {})
        self.assertEqual(self.coord.power, "on")

    # --- periodic reconciliation --------------------------------------------------------------------

    def reconciling(self):
        coord = DeckyCoordinator(self.hass, entry(), off_timeout=0.1, reconcile_seconds=0.05)
        self.addCleanup(coord.shutdown)
        coord.client = mock.Mock()
        return coord

    async def test_the_reconcile_interval_is_five_minutes(self):
        from custom_components.piston import coordinator as module
        self.assertEqual(module.RECONCILE_SECONDS, 300)
        self.assertEqual(self.coord._reconcile_seconds, 300)

    async def test_a_connection_requests_a_resync_every_interval(self):
        coord = self.reconciling()
        coord.on_connection(True)
        await asyncio.sleep(0.13)
        self.assertEqual(coord.client.request_resync.call_count, 2)
        self.assertEqual(coord.resyncs_requested, 2)

    async def test_no_periodic_resync_without_a_normal_connection(self):
        coord = self.reconciling()
        coord.on_hello({"plugin_version": "0.1.0"}, "old")          # the update lane: never reported as connected
        await asyncio.sleep(0.08)
        coord.on_connection(True)
        coord.on_connection(False)                                  # the timer stops with the connection
        await asyncio.sleep(0.08)
        coord.client.request_resync.assert_not_called()
        self.assertIsNone(coord._reconcile_handle)

    async def test_shutdown_stops_the_reconcile_timer(self):
        coord = self.reconciling()
        coord.on_connection(True)
        coord.shutdown()
        self.assertIsNone(coord._reconcile_handle)
        await asyncio.sleep(0.08)
        coord.client.request_resync.assert_not_called()

    # --- correction detection (a resync's answer) ---------------------------------------------------

    def watched(self):
        from custom_components.piston.reconcile import ResyncWatch
        self.watch_now = [0.0]
        self.coord._resync_watch = ResyncWatch(clock=lambda: self.watch_now[0])
        self.coord.client = mock.Mock()
        self.coord.on_connection(True)
        self.coord.on_state("power", {"state": "awake"})
        self.coord.on_state("apps", {"apps": [], "running": False})

    async def test_a_resync_that_corrects_power_warns_once_and_records_it(self):
        self.watched()
        self.coord.on_event("going_to_sleep", {})                   # drops the power group with the live state
        self.coord.on_state("sensors", {"cpu_load": 1})             # contradicts standby: the client asks for a resync
        self.coord.on_resync()
        with self.assertLogs(self.LOGGER, "WARNING") as logs:
            self.coord.on_state("power", {"state": "awake"})        # the answer
            self.coord.on_state("power", {"state": "awake"})
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Reconciled Box: Home Assistant had standby, the device says on", logs.output[0])
        r = self.coord.reconciliation
        self.assertEqual(r.power_corrections, 1)
        self.assertEqual({k: r.last_correction[k] for k in ("kind", "had", "now")}, {"kind": "power", "had": "standby", "now": "on"})
        self.assertIsNotNone(r.last_correction["at"])
        self.assertEqual(self.coord.power, "on")

    async def test_a_resync_that_agrees_counts_nothing(self):
        self.watched()
        self.coord.on_resync()
        with self.assertNoLogs(self.LOGGER, "WARNING"):
            self.coord.on_state("power", {"state": "awake"})
            self.coord.on_state("apps", {"apps": [], "running": False})
        self.assertEqual((self.coord.reconciliation.power_corrections, self.coord.reconciliation.group_corrections), (0, {}))

    async def test_a_resync_that_changes_a_group_counts_it_without_a_warning(self):
        self.watched()
        self.coord.on_resync()
        with self.assertNoLogs(self.LOGGER, "WARNING"):
            self.coord.on_state("apps", {"apps": [], "running": True, "appid": "1"})
            self.coord.on_state("apps", {"apps": [], "running": False})   # an ordinary push afterwards
        self.assertEqual(self.coord.reconciliation.group_corrections, {"apps": 1})
        self.assertIsNone(self.coord.reconciliation.last_correction)

    async def test_a_push_after_the_window_is_not_counted(self):
        self.watched()
        self.coord.on_resync()
        self.watch_now[0] += 11
        self.coord.on_state("apps", {"apps": [], "running": True, "appid": "1"})
        self.coord.on_state("power", {"state": "going_to_sleep"})
        self.assertEqual((self.coord.reconciliation.power_corrections, self.coord.reconciliation.group_corrections), (0, {}))

    async def test_an_older_plugin_never_counts_a_power_correction(self):
        self.coord.client = mock.Mock()
        self.coord.on_connection(True)
        self.coord.on_event("going_to_sleep", {})
        self.coord.on_resync()
        self.coord.on_event("resumed", {})                          # edges only, no power group
        self.assertEqual(self.coord.reconciliation.power_corrections, 0)

    async def test_marks_do_not_survive_a_reconnect(self):
        self.watched()
        self.coord.on_event("going_to_sleep", {})
        self.coord.on_resync()
        self.coord.on_connection(False)
        self.coord.on_connection(True)
        self.coord.on_state("power", {"state": "going_to_sleep"})   # the new connection's snapshot, not an answer
        self.assertEqual(self.coord.reconciliation.power_corrections, 0)

    async def test_state_updates_notify_and_store_groups(self):
        before = self.notified
        self.coord.on_state("sensors", {"cpu_load": 1})
        self.assertEqual(self.coord.groups["sensors"], {"cpu_load": 1})
        self.assertEqual(self.notified, before + 1)

    async def test_the_media_group_is_live_state_and_is_dropped_when_the_device_goes_away(self):
        playing = {"title": "Ep", "kind": "video", "source": "mpris"}
        for end in (lambda: self.coord.on_connection(False), lambda: self.coord.on_event("going_to_sleep", {}),
                    lambda: self.coord.on_event("shutting_down", {"reason": "shutdown"})):
            self.coord.on_connection(True)
            before = self.notified
            self.coord.on_state("media", playing)
            self.assertEqual(self.coord.groups["media"], playing)
            self.assertEqual(self.notified, before + 1)
            end()
            self.assertNotIn("media", self.coord.groups)

    async def test_mac_is_persisted_once_when_it_changes(self):
        saved = []
        coord = DeckyCoordinator(self.hass, entry(), persist_mac=saved.append)
        self.addCleanup(coord.shutdown)
        coord.on_state("device", {"mac": "aa:bb:cc:dd:ee:ff"})
        self.assertEqual(saved, ["aa:bb:cc:dd:ee:ff"])
        coord.entry.data["mac"] = "aa:bb:cc:dd:ee:ff"
        coord.on_state("device", {"mac": "aa:bb:cc:dd:ee:ff"})
        self.assertEqual(len(saved), 1)

    async def test_event_listeners(self):
        got = []
        remove = self.coord.async_add_event_listener("toast_click", got.append)
        self.coord.on_event("toast_click", {"id": "a"})
        remove()
        self.coord.on_event("toast_click", {"id": "b"})
        self.assertEqual(got, [{"id": "a"}])

    async def test_problem_is_recorded_and_cleared_on_connect(self):
        self.coord.on_problem(c.VersionSkew("old"))
        self.assertEqual(self.coord.problem, "version_skew_old")
        self.coord.on_problem(c.AuthFailed("x"))
        self.assertEqual(self.coord.problem, "auth_failed")
        self.coord.on_connection(True)
        self.assertIsNone(self.coord.problem)

    async def test_entity_device_info_and_listener_registration(self):
        sensor = ConnectivitySensor(self.coord)
        self.assertEqual(sensor.unique_id, "dev123abc456_connectivity")
        self.assertEqual(sensor.device_info["identifiers"], {("piston", "dev123abc456")})
        self.assertNotIn("connections", sensor.device_info)
        self.coord.on_state("device", {"mac": "aa:bb"})
        self.assertEqual(ConnectivitySensor(self.coord).device_info["connections"], {("mac", "aa:bb")})
        await sensor.async_added_to_hass()
        self.coord.on_state("x", {})
        self.assertEqual(sensor.writes, 1)
        await sensor.async_will_remove_from_hass()
        self.coord.on_state("x", {})
        self.assertEqual(sensor.writes, 1)

    async def test_commands_without_a_client_fail_fast(self):
        with self.assertRaises(c.DeviceOffline):
            await self.coord.async_command("echo")


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        Store.reset()
        self.box = {"secret": SECRET}
        self.mgr = PairingManager(lambda: self.box["secret"], lambda s: self.box.update(secret=s))
        self.received = []

        async def interval(data):
            self.received.append(data)
            return {}

        async def unpair(data):
            self.mgr.unpair()
            return {}

        self.server = ProtocolServer(device_id=lambda: "dev123abc456", secret=lambda: self.box["secret"], pairing=self.mgr,
                                     commands={"set_sensor_interval": interval, "unpair": unpair},
                                     snapshot=lambda: {"device": {"mac": "aa:bb:cc:dd:ee:ff"}}, host="127.0.0.1", port=0)
        await self.server.start()
        self.addAsyncCleanup(self.server.stop)
        self.hass = HomeAssistant()
        self.entry = ConfigEntry(data={"device_id": "dev123abc456", "secret": SECRET.hex(), "host": "127.0.0.1",
                                       "port": self.server.port, "name": "Box"}, options={"sensor_interval": 60},
                                 unique_id="dev123abc456", entry_id="e1")
        self.hass.config_entries.entries.append(self.entry)
        patcher = mock.patch.object(cf, "make_transport", lambda hass: StdTransport())
        patcher.start()
        self.addCleanup(patcher.stop)
        IssueRegistry.created.clear()
        IssueRegistry.deleted.clear()

    async def wait_for(self, predicate):
        for _ in range(200):
            if predicate():
                return
            await asyncio.sleep(0.02)
        self.fail("timed out")

    async def test_setup_connects_applies_options_and_stores_the_mac(self):
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        coord = self.entry.runtime_data
        await self.wait_for(lambda: self.received and self.entry.data.get("mac"))
        self.assertEqual(self.received, [{"seconds": 60}])
        self.assertEqual((coord.power, coord.connected), ("on", True))
        self.assertEqual(self.entry.data["mac"], "aa:bb:cc:dd:ee:ff")
        from custom_components.piston.const import PLATFORMS
        self.assertEqual(self.hass.config_entries.forwarded, [PLATFORMS])
        # a good connection clears any old version-skew repair issue
        self.assertEqual(sorted(IssueRegistry.deleted), ["version_skew_new_dev123abc456", "version_skew_old_dev123abc456"])

    async def test_changed_options_are_applied_to_the_connected_device(self):
        await integration.async_setup_entry(self.hass, self.entry)
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        await self.wait_for(lambda: self.received)
        self.entry.options = {"sensor_interval": 300}
        await integration._options_updated(self.hass, self.entry)
        self.assertEqual(self.received[-1], {"seconds": 300})

    async def test_wrong_secret_starts_reauth(self):
        self.box["secret"] = b"z" * 32
        await integration.async_setup_entry(self.hass, self.entry)
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        await self.wait_for(lambda: self.entry.reauth_started)
        self.assertEqual(self.entry.runtime_data.problem, "auth_failed")

    async def test_unload_stops_the_client(self):
        await integration.async_setup_entry(self.hass, self.entry)
        await self.wait_for(lambda: self.entry.runtime_data.connected)
        self.assertTrue(await integration.async_unload_entry(self.hass, self.entry))
        self.assertFalse(self.entry.runtime_data.client.connected)

    async def test_stable_state_is_stored_after_the_delay_and_not_for_every_reading(self):
        await integration.async_setup_entry(self.hass, self.entry)
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        coord = self.entry.runtime_data
        await self.wait_for(lambda: coord.connected and coord.groups.get("device"))
        coord.on_state("sensors", {"cpu_load": 1})
        delays = len(Store.delays)
        for load in range(2, 12):
            coord.on_state("sensors", {"cpu_load": load})        # readings change, the sensor keys do not
        self.assertEqual(len(Store.delays), delays)
        await coord.store._store.fire_delay()
        key, data = Store.writes[-1]
        self.assertEqual(key, "piston.e1")
        self.assertEqual(data["groups"]["sensors"], {"keys": ["cpu_load"]})
        self.assertEqual(data["groups"]["device"]["mac"], "aa:bb:cc:dd:ee:ff")

    async def test_unload_saves_at_once_while_the_connection_state_is_known(self):
        await integration.async_setup_entry(self.hass, self.entry)
        await self.wait_for(lambda: self.entry.runtime_data.connected)
        before = len(Store.writes)
        await integration.async_unload_entry(self.hass, self.entry)
        self.assertEqual(len(Store.writes), before + 1)
        self.assertIsNotNone(Store.writes[-1][1]["last_connected"])      # connected at that moment: now

    async def test_stopping_home_assistant_saves(self):
        await integration.async_setup_entry(self.hass, self.entry)
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        await self.wait_for(lambda: self.entry.runtime_data.connected)
        before = len(Store.writes)
        await self.hass.bus.fire("homeassistant_stop")
        self.assertEqual(len(Store.writes), before + 1)

    async def test_removing_the_entry_deletes_its_stored_state(self):
        Store.files["piston.e1"] = {"version": 1, "data": {"groups": {}}}
        await integration.async_remove_entry(self.hass, self.entry)
        self.assertNotIn("piston.e1", Store.files)

    async def test_removing_the_entry_also_removes_the_unreachable_issue(self):
        await integration.async_remove_entry(self.hass, self.entry)
        self.assertIn("device_unreachable_dev123abc456", IssueRegistry.deleted)

    async def test_setup_starts_the_unreachable_monitor(self):
        await integration.async_setup_entry(self.hass, self.entry)
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        self.assertIsNotNone(self.entry.runtime_data.unreachable)

    async def test_removing_the_entry_resets_the_device(self):
        await integration.async_remove_entry(self.hass, self.entry)
        self.assertEqual(self.box["secret"], b"")

    async def test_removing_an_unreachable_device_does_not_raise(self):
        self.entry.data["port"] = 1
        await integration.async_remove_entry(self.hass, self.entry)
        self.assertEqual(self.box["secret"], SECRET)


class VersionSkewIssueTests(SetupTests):
    async def test_version_skew_raises_a_repair_issue(self):
        original = integration.DeckyClient

        def skewed(*args, **kw):
            return original(*args, own=(9, 9), **kw)

        with mock.patch.object(integration, "DeckyClient", skewed):
            await integration.async_setup_entry(self.hass, self.entry)
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        await self.wait_for(lambda: IssueRegistry.created)
        issue_id, kw = IssueRegistry.created[0]
        self.assertEqual((issue_id, kw["translation_key"]), ("version_skew_old_dev123abc456", "version_skew_old"))
        self.assertEqual(self.entry.runtime_data.problem, "version_skew_old")


class UpdateIssueTests(SetupTests):
    """Repairs for the plugin update (see __init__.sync_update_issues)."""

    async def start(self):
        await integration.async_setup_entry(self.hass, self.entry)
        self.addAsyncCleanup(integration.async_unload_entry, self.hass, self.entry)
        await self.wait_for(lambda: self.entry.runtime_data.connected)
        coord = self.entry.runtime_data
        coord.target_version, coord.plugin_version = "0.4.1", "0.4.0"
        IssueRegistry.created.clear()
        IssueRegistry.deleted.clear()
        return coord

    def created(self):
        return {i: kw for i, kw in IssueRegistry.created}

    async def test_a_failed_update_raises_an_issue_and_arriving_at_the_target_clears_it(self):
        coord = await self.start()
        coord.on_update_status({"type": "update_status", "state": "failed", "version": "0.4.1", "reason": "hash"})
        issue = self.created()["plugin_update_failed_dev123abc456"]
        self.assertEqual(issue["translation_key"], "plugin_update_failed")
        self.assertEqual(issue["translation_placeholders"]["version"], "0.4.1")
        self.assertIn("checksum", issue["translation_placeholders"]["reason"])
        coord.on_update_status({"type": "update_status", "state": "failed", "version": "0.4.1", "reason": "hash"})
        self.assertEqual(len(IssueRegistry.created), 1)                      # not raised again for the same failure
        coord.on_hello({"type": "hello", "plugin_version": "0.4.1"}, None)
        self.assertIn("plugin_update_failed_dev123abc456", IssueRegistry.deleted)

    async def test_the_approval_notice_exists_while_the_dialog_waits_and_goes_away_afterwards(self):
        coord = await self.start()
        coord.on_update_status({"type": "update_status", "state": "waiting_for_ui", "version": "0.4.1"})
        issue = self.created()["plugin_update_confirm_dev123abc456"]
        self.assertEqual((issue["translation_key"], issue["translation_placeholders"]), ("plugin_update_confirm", {"name": "Box"}))
        self.assertFalse(issue["is_fixable"])
        coord.on_update_status({"type": "update_status", "state": "waiting_for_confirmation", "version": "0.4.1"})
        self.assertEqual(len(IssueRegistry.created), 1)                       # still the same notice
        coord.on_update_status({"type": "update_status", "state": "failed", "version": "0.4.1", "reason": "not_confirmed"})
        self.assertIn("plugin_update_confirm_dev123abc456", IssueRegistry.deleted)
        failed = self.created()["plugin_update_failed_dev123abc456"]
        self.assertIn("not approved", failed["translation_placeholders"]["reason"])

    async def test_the_approval_notice_goes_away_when_the_new_version_arrives(self):
        coord = await self.start()
        coord.on_update_status({"type": "update_status", "state": "waiting_for_confirmation", "version": "0.4.1"})
        self.assertIn("plugin_update_confirm_dev123abc456", self.created())
        coord.on_hello({"type": "hello", "plugin_version": "0.4.1"}, None)
        self.assertIn("plugin_update_confirm_dev123abc456", IssueRegistry.deleted)

    async def test_a_failure_for_an_older_target_is_not_shown(self):
        coord = await self.start()
        coord.on_update_status({"type": "update_status", "state": "failed", "version": "0.4.0", "reason": "hash"})
        self.assertEqual(self.created(), {})

    async def test_a_lane_connection_with_auto_off_raises_the_manual_issue_and_with_auto_on_none(self):
        coord = await self.start()
        coord.skewed = "old"
        coord.set_auto_update(True)
        self.assertEqual(self.created(), {})
        coord.set_auto_update(False)
        self.assertIn("version_skew_updatable_dev123abc456", self.created())
        coord.on_update_status({"type": "update_status", "state": "downloading", "version": "0.4.1"})
        self.assertIn("version_skew_updatable_dev123abc456", IssueRegistry.deleted)       # an install was started by hand

    async def test_an_updatable_skew_does_not_raise_the_old_issue_but_a_plain_one_does(self):
        coord = await self.start()
        coord.client._on_problem(integration.VersionSkew("old", updatable=True))
        self.assertNotIn("version_skew_old_dev123abc456", self.created())
        coord.client._on_problem(integration.VersionSkew("old"))
        self.assertIn("version_skew_old_dev123abc456", self.created())

    async def test_removing_the_entry_removes_the_update_issues(self):
        await integration.async_remove_entry(self.hass, self.entry)
        for kind in ("plugin_update_failed", "version_skew_updatable", "plugin_update_confirm"):
            self.assertIn(f"{kind}_dev123abc456", IssueRegistry.deleted)
