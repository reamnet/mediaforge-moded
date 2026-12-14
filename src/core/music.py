"""Lavalink v4 transport, Discord voice handoff, and per-guild playback."""

import asyncio
import json
import re
import secrets
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from time import monotonic

import aiohttp
import discord
from yarl import URL

from core.clogs import logger
from processing.common import NonBugError
from utils.public_video import PublicResolver, public_http_url


class MusicError(Exception):
    """An actionable music command failure."""

    def __init__(self, key):
        super().__init__(key)
        self.key = key


def discord_audio_url(value):
    # Keep the original query string intact for Discord's signed downloads.
    return len(value) <= 2048 and re.fullmatch(
        r"https://(?:cdn\.discordapp\.com|media\.discordapp\.net)/attachments/[0-9]+/[0-9]+/"
        r"[^/?#\s<>\\]+\.(?:flac|mp3|wav|ogg|oga|opus|m4a|aac|webm|mp4)(?:\?[^#\s<>]*)?",
        value, re.IGNORECASE | re.ASCII,
    ) is not None


def audio_header(data):
    # Lavalink can follow playlist entries. Only pass binary media to its HTTP source.
    return (data.startswith((b"fLaC", b"ID3", b"OggS", b"\x1aE\xdf\xa3"))
            or data[4:8] == b"ftyp"
            or (data.startswith(b"RIFF") and data[8:12] == b"WAVE")
            or (data[0] == 0xff and data[1] & 0xe0 == 0xe0))


@dataclass
class Track:
    encoded: str
    title: str
    artist: str
    length: int
    source: str
    identifier: str
    artwork: str | None
    requester: int | None
    playlist_name: str | None = None

    @classmethod
    def from_payload(cls, payload, requester=None):
        info = payload["info"]
        artwork = info.get("artworkUrl")
        if not isinstance(artwork, str) or not artwork.startswith("https://"):
            artwork = None
        return cls(payload["encoded"], info.get("title") or "Unknown", info.get("author") or "Unknown",
                   info.get("length") or 0, info.get("sourceName", ""), info.get("identifier", ""),
                   artwork, requester)


@dataclass
class Player:
    guild: discord.Guild
    channel: discord.VoiceChannel
    volume: int
    autoplay: bool
    text_channel: object
    voice: object = None
    queue: deque = field(default_factory=deque)
    history: deque = field(default_factory=lambda: deque(maxlen=100))
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    current: Track | None = None
    play_id: str = ""
    repeat: str = "off"
    paused: bool = False
    position: int = 0
    filters: dict = field(default_factory=dict)
    effects: dict = field(default_factory=dict)
    idle_since: float | None = None
    empty_since: float | None = None
    failures: int = 0
    controller: discord.Message | None = None
    controller_view: discord.ui.View | None = None
    controller_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def guild_id(self):
        return self.guild.id


class LavalinkVoice(discord.VoiceProtocol):
    """Let Lavalink handle audio while discord.py owns the Discord Gateway."""

    def __init__(self, client, channel, *, service, player):
        super().__init__(client, channel)
        self.service = service
        self.player = player
        self.state = {}
        self.ready = asyncio.Event()
        self.joined = False
        self.closed = False

    async def connect(self, *, timeout, reconnect, self_deaf=False, self_mute=False):
        try:
            await self.channel.guild.change_voice_state(channel=self.channel, self_deaf=self_deaf,
                                                       self_mute=self_mute)
            async with asyncio.timeout(timeout):
                await self.ready.wait()
                await self.service.update(self.player, voice=dict(self.state), volume=self.player.volume)
                self.joined = True
        except BaseException:
            with suppress(discord.DiscordException):
                await self.disconnect(force=True)
            raise

    async def on_voice_state_update(self, data):
        channel_id = data.get("channel_id")
        if channel_id is None:
            if self.joined and not self.closed:
                self.service.schedule(self.service.disconnected(self.player, self))
            return
        self.state.update(sessionId=data["session_id"], channelId=channel_id)
        channel = self.channel.guild.get_channel(int(channel_id))
        if channel:
            self.channel = self.player.channel = channel
        self.voice_changed()

    async def on_voice_server_update(self, data):
        if data.get("endpoint"):
            self.state.update(token=data["token"], endpoint=data["endpoint"])
            self.voice_changed()

    def voice_changed(self):
        if {"sessionId", "channelId", "token", "endpoint"} <= self.state.keys():
            self.ready.set()
            if self.joined and not self.closed:
                self.service.schedule(self.refresh_voice())

    async def refresh_voice(self):
        async with self.player.lock:
            if not self.closed and self.service.connected:
                await self.service.update(self.player, voice=dict(self.state))

    async def disconnect(self, *, force=False):
        if not self.closed:
            self.closed = True
            try:
                await self.channel.guild.change_voice_state(channel=None)
            finally:
                self.cleanup()


class MusicService:
    public_list = "https://lavalink-list.ajieblogs.eu.org/All"
    sources = ("youtube.com", "youtu.be", "soundcloud.com", "bandcamp.com",
               "twitch.tv", "vimeo.com", "spotify.com")

    def __init__(self, bot, settings, on_track):
        self.bot = bot
        self.settings = settings
        self.on_track = on_track
        self.players = {}
        self.ready = asyncio.Event()
        self.session_id = None
        self.origin = None
        self.password = ""
        self.ws = None
        self.http = None
        self.public_http = None
        self.active_http = None
        self.workers = set()
        self.tasks = []
        self.previous_node = None
        self.public_nodes = []
        self.public_refreshed = float('-inf')

    @property
    def connected(self):
        return self.ready.is_set()

    def schedule(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.workers.add(task)
        task.add_done_callback(self.finished)

    def finished(self, task):
        self.workers.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("A Lavalink music operation failed (%s).", type(task.exception()).__name__)

    async def start(self):
        timeout = aiohttp.ClientTimeout(total=12, connect=8)
        self.http = aiohttp.ClientSession(timeout=timeout, cookie_jar=aiohttp.DummyCookieJar())
        self.public_http = aiohttp.ClientSession(timeout=timeout,
                                                connector=aiohttp.TCPConnector(resolver=PublicResolver()),
                                                cookie_jar=aiohttp.DummyCookieJar())
        self.tasks = [asyncio.create_task(self.listen()), asyncio.create_task(self.maintain())]
        if self.settings.token_provider and self.settings.url:
            self.tasks.append(asyncio.create_task(self.refresh_youtube()))

    async def close(self):
        for player in list(self.players.values()):
            async with player.lock:
                if self.players.get(player.guild_id) is player:
                    with suppress(MusicError, discord.DiscordException):
                        await self.remove(player)
        workers = [*self.tasks, *self.workers]
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        for client in (self.http, self.public_http):
            if client is not None:
                await client.close()

    async def nodes(self):
        if self.settings.url:
            yield self.settings.url, self.settings.password, self.http
        if not self.settings.public_nodes:
            return
        if monotonic() - self.public_refreshed >= 600:
            try:
                async with self.public_http.get(self.public_list, allow_redirects=False) as response:
                    if response.status != 200:
                        return
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(16384):
                        raw.extend(chunk)
                        if len(raw) > 262144:
                            return
                    data = json.loads(raw)
                nodes = []
                if not isinstance(data, list):
                    return
                for entry in data:
                    if not isinstance(entry, dict) or entry.get("version") != "v4" or entry.get("secure") is not True:
                        continue
                    host, port, password = entry.get("host"), entry.get("port"), entry.get("password")
                    if (not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host)
                            or not isinstance(password, str) or not 0 < len(password) <= 512
                            or any(not 32 <= ord(c) < 127 for c in password)):
                        continue
                    host = host.lower().rstrip(".")
                    if self.settings.public_hosts and not any(
                            host.endswith(pattern[1:]) if pattern.startswith("*.") else host == pattern
                            for pattern in self.settings.public_hosts):
                        continue
                    try:
                        port = int(port)
                        if not 1 <= port <= 65535 or host.replace(".", "").isdigit():
                            continue
                        origin = URL.build(scheme="https", host=host, port=port)
                    except (TypeError, ValueError):
                        continue
                    nodes.append((origin, password, self.public_http))
                self.public_nodes = nodes
                self.public_refreshed = monotonic()
            except (aiohttp.ClientError, TimeoutError, ValueError):
                logger.warning("Could not refresh the public Lavalink node list.")
        for node in self.public_nodes[:12]:
            yield node

    def headers(self):
        return {"Authorization": self.password, "User-Id": str(self.bot.user.id),
                "Client-Name": "MediaForge/2.0"}

    async def listen(self):
        await self.bot.wait_until_ready()
        delay = 1
        while not self.bot.is_closed():
            async for origin, password, client in self.nodes():
                self.origin, self.password, self.active_http = origin, password, client
                if self.previous_node != (origin, password):
                    self.session_id = None
                headers = self.headers()
                if self.session_id:
                    headers["Session-Id"] = self.session_id
                socket_url = origin.with_scheme("wss" if origin.scheme == "https" else "ws") / "v4" / "websocket"
                try:
                    async with client.ws_connect(socket_url, headers=headers, heartbeat=20,
                                                 max_msg_size=2 * 1024**2) as ws:
                        self.ws = ws
                        first = await ws.receive_json(timeout=12)
                        if first.get("op") != "ready" or not first.get("sessionId"):
                            continue
                        self.session_id = first["sessionId"]
                        self.previous_node = (origin, password)
                        await self.request("PATCH", f"v4/sessions/{self.session_id}",
                                           payload={"resuming": True, "timeout": 60})
                        self.ready.set()
                        if not first.get("resumed"):
                            for player in list(self.players.values()):
                                self.schedule(self.restore(player))
                        delay = 1
                        async for packet in ws:
                            if packet.type == aiohttp.WSMsgType.TEXT:
                                self.receive(packet.json())
                except (aiohttp.ClientError, TimeoutError, MusicError, NonBugError, ValueError):
                    logger.warning("Lavalink connection unavailable; retrying.")
                finally:
                    self.ready.clear()
                    self.ws = None
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def request(self, method, route, *, payload=None, params=None):
        try:
            async with self.active_http.request(method, self.origin.joinpath(*route.split("/")),
                                                headers=self.headers(), json=payload, params=params,
                                                allow_redirects=False) as response:
                if response.status == 204 or method == "DELETE" and response.status == 404:
                    return None
                if response.status != 200:
                    raise MusicError("LAVALINK_UNAVAILABLE")
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > 8 * 1024**2:
                        raise MusicError("LAVALINK_UNAVAILABLE")
                return json.loads(body)
        except (aiohttp.ClientError, TimeoutError, ValueError, UnicodeError):
            raise MusicError("LAVALINK_UNAVAILABLE") from None

    async def wait_ready(self):
        try:
            async with asyncio.timeout(8):
                await self.ready.wait()
        except TimeoutError:
            raise MusicError("LAVALINK_UNAVAILABLE") from None

    def update(self, player, **payload):
        if not self.connected:
            raise MusicError("LAVALINK_UNAVAILABLE")
        return self.request("PATCH", f"v4/sessions/{self.session_id}/players/{player.guild_id}", payload=payload)

    async def restore(self, player):
        async with player.lock:
            if self.players.get(player.guild_id) is not player or not player.voice:
                return
            await self.update(player, voice=dict(player.voice.state), volume=player.volume, paused=player.paused,
                              filters=player.filters)
            if player.current:
                await self.update(player, track={"encoded": player.current.encoded, "userData": {"playId": player.play_id}},
                                  position=player.position)

    @classmethod
    def source_allowed(cls, host):
        return any(host == domain or host.endswith("." + domain) for domain in cls.sources)

    def identifier(self, query):
        query = query.strip().removeprefix("<").removesuffix(">")
        if not query or len(query) > 500:
            raise MusicError("QUERY_NOT_ALLOWED")
        if "://" in query:
            try:
                url = public_http_url(query)
            except NonBugError:
                raise MusicError("QUERY_NOT_ALLOWED") from None
            host = url.host.lower().rstrip(".")
            if not self.source_allowed(host) or (
                    (host == "spotify.com" or host.endswith(".spotify.com")) and not self.settings.spotify):
                raise MusicError("QUERY_NOT_ALLOWED")
            return str(url)
        return f"{self.settings.search_platform}:{query}"

    async def load_attachment(self, url, requester):
        if not discord_audio_url(url):
            raise MusicError("AUDIO_REQUIRED")
        if self.settings.public_nodes:
            raise MusicError("AUDIO_PRIVATE_NODE")
        try:
            async with self.public_http.get(URL(url, encoded=True), allow_redirects=False,
                                            headers={"Range": "bytes=0-11", "Accept-Encoding": "identity"}) as response:
                if response.status not in {200, 206} or not audio_header(await response.content.readexactly(12)):
                    raise MusicError("AUDIO_UNAVAILABLE")
        except (aiohttp.ClientError, asyncio.IncompleteReadError, TimeoutError, NonBugError, ValueError):
            raise MusicError("AUDIO_UNAVAILABLE") from None
        tracks, playlist = await self.load(url, requester)
        if playlist or len(tracks) != 1:
            raise MusicError("AUDIO_UNAVAILABLE")
        track = tracks[0]
        if track.title in {"Unknown", "Unknown title", url}:
            track.title = URL(url).name
        return track

    async def load(self, identifier, requester=None):
        await self.wait_ready()
        result = await self.request("GET", "v4/loadtracks", params={"identifier": identifier})
        kind, data = result.get("loadType"), result.get("data")
        if kind == "track":
            raw = [data]
        elif kind == "search":
            raw = data
        elif kind == "playlist":
            raw = data["tracks"]
        else:
            return [], False
        tracks = [Track.from_payload(track, requester) for track in raw[:self.settings.queue_limit]]
        if tracks and kind == "playlist":
            tracks[0].playlist_name = (data.get("info") or {}).get("name")
        return tracks, kind == "playlist"

    async def enqueue(self, guild, channel, text_channel, tracks, *, first=False):
        created = False
        player = self.players.get(guild.id)
        if player is None:
            player = Player(guild, channel, self.settings.volume, self.settings.autoplay, text_channel)
            self.players[guild.id] = player
            created = True
        async with player.lock:
            if self.players.get(guild.id) is not player:
                raise MusicError("LAVALINK_UNAVAILABLE")
            if player.channel.id != channel.id:
                raise MusicError("ERROR_SAME_VOICE_CHANNEL")
            queued_before = player.queue.copy()
            try:
                if len(player.queue) + len(tracks) > self.settings.queue_limit:
                    raise MusicError("QUEUE_LIMIT")
                if player.voice is None:
                    def voice_factory(client, voice_channel):
                        return LavalinkVoice(client, voice_channel, service=self, player=player)
                    try:
                        player.voice = await channel.connect(cls=voice_factory, timeout=15, self_deaf=True)
                    except (TimeoutError, discord.DiscordException):
                        raise MusicError("LAVALINK_UNAVAILABLE") from None
                if first:
                    player.queue.extendleft(reversed(tracks))
                else:
                    player.queue.extend(tracks)
                if player.current is None:
                    await self.play_pending(player)
            except (Exception, asyncio.CancelledError):
                player.queue = queued_before
                if created:
                    await self.remove(player)
                raise
        return player

    async def play_track(self, player, track):
        play_id = secrets.token_hex(8)
        await self.update(player, track={"encoded": track.encoded, "userData": {"playId": play_id}},
                          paused=False, position=0)
        player.current, player.play_id = track, play_id
        player.paused, player.position, player.idle_since = False, 0, None

    async def play_pending(self, player):
        if player.queue:
            await self.play_track(player, player.queue[0])
            player.queue.popleft()
        else:
            await self.update(player, track={"encoded": None})
            player.current, player.position, player.paused = None, 0, False
            player.idle_since = monotonic()

    async def change_track(self, player, action, target=None):
        current = player.current
        if action == "back":
            if not player.history:
                raise MusicError("NO_PREVIOUS_SONG")
            await self.play_track(player, player.history[-1])
            player.history.pop()
            if current:
                player.queue.appendleft(current)
            return
        if action == "jump":
            index = next((i for i, track in enumerate(player.queue) if track is target), None)
            if index is None:
                raise MusicError("QUEUE_JUMP_INVALID")
            await self.play_track(player, target)
            for _ in range(index + 1):
                player.queue.popleft()
        else:
            await self.play_pending(player)
        if current:
            player.history.append(current)

    def receive(self, packet):
        player = self.players.get(int(packet.get("guildId", 0)))
        if player is None:
            return
        if packet.get("op") == "playerUpdate":
            player.position = packet.get("state", {}).get("position", 0)
        elif packet.get("op") == "event":
            event = packet.get("type")
            if event == "TrackStartEvent":
                self.schedule(self.track_started(player, packet))
            elif event in {"TrackEndEvent", "TrackStuckEvent"}:
                self.schedule(self.track_ended(player, packet))
            elif event == "WebSocketClosedEvent" and packet.get("code") in {4014, 4022}:
                self.schedule(self.disconnected(player, player.voice))

    async def track_started(self, player, packet):
        async with player.lock:
            event_id = ((packet.get("track") or {}).get("userData") or {}).get("playId")
            if self.players.get(player.guild_id) is not player or event_id != player.play_id:
                return
        await self.on_track(player)

    async def recommendations(self, track, player):
        known = {(item.source, item.identifier) for item in (*player.history, *player.queue, track)}
        limit = min(self.settings.autoplay_count, self.settings.queue_limit)

        def unique(results):
            related = []
            for item in results:
                key = (item.source, item.identifier)
                if key not in known:
                    known.add(key)
                    related.append(item)
                if len(related) >= limit:
                    break
            return related
        if track.source == "youtube" and re.fullmatch(r"[\w-]{11}", track.identifier):
            radio = f"https://www.youtube.com/watch?v={track.identifier}&list=RD{track.identifier}"
            results, _ = await self.load(radio)
            related = unique(results)
            if related:
                return related
        results, _ = await self.load(f"{self.settings.search_platform}:{track.artist} music")
        return unique(results)

    async def track_ended(self, player, packet):
        if packet.get("reason") in {"replaced", "stopped", "cleanup"}:
            return
        async with player.lock:
            track = player.current
            event_track = packet.get("track") or {}
            if (self.players.get(player.guild_id) is not player or track is None
                    or (event_track.get("userData") or {}).get("playId") != player.play_id):
                return
            failed = packet.get("type") == "TrackStuckEvent" or packet.get("reason") in {"loadFailed", "loadfailed"}
            player.failures = player.failures + 1 if failed else 0
            if player.failures >= 3:
                player.queue.clear()
                player.autoplay = False
            if player.repeat == "track" and not failed:
                await self.play_track(player, track)
                return
            player.history.append(track)
            if player.repeat == "queue" and not failed:
                player.queue.append(track)
            if not player.queue and player.autoplay:
                with suppress(MusicError):
                    player.queue.extend(await self.recommendations(track, player))
            await self.play_pending(player)
        if not player.current:
            await self.on_track(player, failed=failed)

    async def disconnected(self, player, voice):
        async with player.lock:
            if self.players.get(player.guild_id) is player and player.voice is voice:
                await self.remove(player, gateway=False)

    async def remove(self, player, *, gateway=True):
        self.players.pop(player.guild_id, None)
        if player.controller or player.controller_lock.locked():
            await self.on_track(player)
        try:
            if self.connected:
                with suppress(MusicError):
                    await self.request("DELETE", f"v4/sessions/{self.session_id}/players/{player.guild_id}")
        finally:
            if player.voice is not None:
                if gateway:
                    await player.voice.disconnect(force=True)
                else:
                    player.voice.closed = True
                    player.voice.cleanup()

    async def refresh_youtube(self):
        next_refresh = 0
        refreshed_session = None
        while True:
            if self.connected and self.origin == self.settings.url and (
                    monotonic() >= next_refresh or refreshed_session != self.session_id):
                try:
                    async with self.http.post(self.settings.token_provider / "get_pot", json={},
                                              allow_redirects=False) as response:
                        if response.status != 200:
                            raise MusicError("LAVALINK_UNAVAILABLE")
                        data = await response.json()
                    payload = {"poToken": data["poToken"], "visitorData": data["contentBinding"]}
                    if not all(isinstance(value, str) and value for value in payload.values()):
                        raise ValueError("Invalid token provider response.")
                    async with self.http.post(self.settings.url / "youtube", json=payload,
                                              headers={"Authorization": self.settings.password},
                                              allow_redirects=False) as response:
                        if not 200 <= response.status < 300:
                            raise MusicError("LAVALINK_UNAVAILABLE")
                    refreshed_session = self.session_id
                    next_refresh = monotonic() + 1800
                except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, MusicError):
                    logger.warning("Could not refresh the YouTube music token. Retrying in 30 seconds.")
            await asyncio.sleep(30)

    async def maintain(self):
        while True:
            await asyncio.sleep(5)
            now = monotonic()
            for player in list(self.players.values()):
                humans = any(
                    member_id != self.bot.user.id and (
                        (member := player.guild.get_member(member_id)) is None or not member.bot)
                    for member_id in player.channel.voice_states
                )
                player.empty_since = None if humans else (player.empty_since or now)
                empty = player.empty_since is not None and now - player.empty_since >= self.settings.empty_timeout
                idle = player.idle_since is not None and now - player.idle_since >= self.settings.idle_timeout
                if empty or idle:
                    async with player.lock:
                        if self.players.get(player.guild_id) is player and (empty or player.current is None):
                            with suppress(discord.DiscordException):
                                await self.remove(player)
