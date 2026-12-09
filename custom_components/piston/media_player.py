"""The device as a media player: power, apps as sources, transport keys and volume."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass, MediaPlayerEntity, MediaPlayerEntityFeature, MediaPlayerState, MediaType,
)

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .artwork import ArtworkFetcher
from .const import CONF_MAC, OPT_TURN_OFF
from .entity import DeckyEntity
from .wol import send_magic_packet

# Not limited on purpose: the device runs commands one at a time and a newer launch replaces a queued older
# one (last command wins); serializing the calls here would make the second wait for the first instead.
PARALLEL_UPDATES = 0

STEAM_SOURCE = "Steam"
FEATURES = (
    MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF | MediaPlayerEntityFeature.SELECT_SOURCE | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE | MediaPlayerEntityFeature.PREVIOUS_TRACK | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.VOLUME_MUTE | MediaPlayerEntityFeature.VOLUME_STEP
)
SYSTEM_VOLUME_STEP = 5
CONTENT_TYPES = {"video": MediaType.VIDEO, "app": MediaType.APP}  # this player is for video; the Steam fallback is an app


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([DeckyMediaPlayer(entry.runtime_data)])


class DeckyMediaPlayer(DeckyEntity, MediaPlayerEntity):
    _attr_name = None  # the device's own name
    _attr_device_class = MediaPlayerDeviceClass.TV

    def __init__(self, coordinator):
        super().__init__(coordinator, "media_player")
        self._assumed_muted = False  # over CEC, mute is a toggle with no readable state
        self._artwork = ArtworkFetcher(coordinator.async_command, lambda: self._media.get("art") or None)

    @property
    def available(self) -> bool:
        # Off (asleep or shut down) is a state, not unavailability: Home Assistant refuses service calls to an unavailable
        # entity, and turn_on (Wake on LAN) has to keep working. Only a real problem makes it unavailable.
        return self.coordinator.problem is None

    # --- state ----------------------------------------------------------------

    @property
    def _apps_group(self) -> dict:
        return self.coordinator.groups.get("apps", {})

    @property
    def _media(self) -> dict:
        """What is playing (the `media` group), empty when nothing is. Live state: never restored."""
        return self.coordinator.groups.get("media") or {}

    @property
    def _audio(self) -> dict:
        return self.coordinator.groups.get("audio", {})

    @property
    def state(self):
        power = self.coordinator.power
        if power in ("off", "standby"):
            # Home Assistant 2026.12 removed the media player's standby state: a device that sleeps and can be woken is off
            return MediaPlayerState.OFF
        playback = self._apps_group.get("playback")
        if not self._apps_group.get("running"):
            # No Steam app, but a player of its own (desktop mode): its playback status is the state
            if self._media and playback in ("playing", "paused"):
                return MediaPlayerState.PAUSED if playback == "paused" else MediaPlayerState.PLAYING
            return MediaPlayerState.IDLE
        # The app's own playback status when it reports one (MPRIS), otherwise assume it is playing
        return MediaPlayerState.PAUSED if playback == "paused" else MediaPlayerState.PLAYING

    @property
    def supported_features(self):
        features = FEATURES
        if self._audio.get("mode") == "system":
            features |= MediaPlayerEntityFeature.VOLUME_SET
        if self.media_duration is not None:  # a live stream or a game has no length to seek in
            features |= MediaPlayerEntityFeature.SEEK
        return features

    @property
    def _sources(self) -> dict:
        """Source name -> appid. Duplicate names get their appid appended so every source is selectable."""
        apps = self._apps_group.get("apps", [])
        names = [a["name"] for a in apps]
        return {(a["name"] if names.count(a["name"]) == 1 and a["name"] != STEAM_SOURCE else f"{a['name']} ({a['appid']})"):
                a["appid"] for a in apps}

    @property
    def source_list(self) -> list:
        return [STEAM_SOURCE, *self._sources]

    @property
    def source(self):
        if "apps" in self.coordinator.restored:
            return None  # only the list of apps is known from the last run, not what is running now
        group = self._apps_group
        if group.get("screen") == "desktop":
            return None
        if not group.get("running"):
            return STEAM_SOURCE
        for name, appid in self._sources.items():
            if appid == group.get("appid"):
                return name
        return None  # something launched outside the offered list

    @property
    def media_title(self):
        return self._media.get("title") or self._apps_group.get("name") or None

    @property
    def media_artist(self):
        return self._media.get("artist") or None

    @property
    def media_album_name(self):
        return self._media.get("album") or None

    @property
    def media_content_type(self):
        return CONTENT_TYPES.get(self._media.get("kind"))

    @property
    def media_duration(self):
        duration = self._media.get("duration")
        return round(duration) if isinstance(duration, (int, float)) else None

    @property
    def media_position(self):
        position = self._media.get("position")
        return round(position) if isinstance(position, (int, float)) and self.media_duration is not None else None

    @property
    def media_position_updated_at(self):
        """When the position was read, by the device's clock (both clocks are normally synchronized)."""
        at = self._media.get("position_at")
        if self.media_position is None or not isinstance(at, (int, float)):
            return None
        return datetime.fromtimestamp(at, tz=timezone.utc)

    @property
    def app_name(self):
        return self._apps_group.get("name") or None

    @property
    def media_image_hash(self):
        """Names the current image (its content hash); Home Assistant asks for the bytes only when this changes."""
        return self._media.get("art") or None

    async def async_get_media_image(self):
        """(bytes, content type) fetched from the device in chunks, or (None, None)."""
        return await self._artwork.get()

    @property
    def volume_level(self):
        if self._audio.get("mode") == "system" and "volume" in self._audio:
            return self._audio["volume"] / 100
        return None

    @property
    def is_volume_muted(self):
        if self._audio.get("mode") == "system":
            return self._audio.get("muted")
        return self._assumed_muted

    @property
    def extra_state_attributes(self) -> dict:
        return {"steam_screen": self._apps_group.get("screen"), "audio_mode": self._audio.get("mode"),
                "playback": self._apps_group.get("playback"), "media_source": self._media.get("source")}

    # --- commands -------------------------------------------------------------

    async def async_turn_on(self) -> None:
        """Wake the device with a magic packet (works from standby and, if the hardware allows, from off)."""
        if self.coordinator.power == "on" and self.coordinator.online:
            return  # already awake
        device = self.coordinator.groups.get("device", {})
        mac = device.get("mac") or self.coordinator.entry.data.get(CONF_MAC)
        if not mac:
            raise ServiceValidationError("The device's MAC address is not known yet. Turn it on once by hand while connected.")
        try:
            await send_magic_packet(mac, device.get("broadcast") or "255.255.255.255")
        except (OSError, ValueError) as e:
            raise HomeAssistantError(f"Could not send the wake packet: {e}") from None

    async def async_turn_off(self) -> None:
        action = "shutdown" if self.coordinator.options[OPT_TURN_OFF] == "shutdown" else "suspend"
        await self._command("power", {"action": action})

    async def async_select_source(self, source: str) -> None:
        if source == STEAM_SOURCE:
            await self._command("quit")
            return
        appid = self._sources.get(source)
        if appid is None:
            raise ServiceValidationError(f"Unknown source {source}")
        await self._command("launch", {"appid": appid})

    async def async_media_play(self) -> None:
        await self._command("media_key", {"key": "play"})

    async def async_media_pause(self) -> None:
        await self._command("media_key", {"key": "pause"})

    async def async_media_play_pause(self) -> None:
        await self._command("media_key", {"key": "play_pause"})

    async def async_media_next_track(self) -> None:
        await self._command("media_key", {"key": "next"})

    async def async_media_previous_track(self) -> None:
        await self._command("media_key", {"key": "previous"})

    async def async_media_seek(self, position: float) -> None:
        """Home Assistant gives an absolute position in seconds; the device moves its player there."""
        await self._command("media_seek", {"position": float(position)})

    async def async_volume_up(self) -> None:
        await self._step(+1)

    async def async_volume_down(self) -> None:
        await self._step(-1)

    async def _step(self, direction: int) -> None:
        if self._audio.get("mode") == "system":
            level = round((self.volume_level or 0) * 100) + direction * SYSTEM_VOLUME_STEP
            await self._command("audio", {"action": "set_volume", "value": max(0, min(100, level))})
        else:
            await self._command("audio", {"action": "volume_up" if direction > 0 else "volume_down"})

    async def async_set_volume_level(self, volume: float) -> None:
        await self._command("audio", {"action": "set_volume", "value": round(volume * 100)})

    async def async_mute_volume(self, mute: bool) -> None:
        if self._audio.get("mode") == "system":
            await self._command("audio", {"action": "set_mute", "value": mute})
            return
        if mute != self._assumed_muted:  # CEC only toggles
            await self._command("audio", {"action": "mute"})
            self._assumed_muted = mute
            self.async_write_ha_state()
