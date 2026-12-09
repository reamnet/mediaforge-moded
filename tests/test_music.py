"""Verify music services without a Discord login."""

import asyncio
import os
import unittest
from collections import deque
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from aiohttp import web
from discord.ext import commands

from test_media_delivery import config  # Load the example configuration.
from commands.music import Music, MusicSettings, PlayOptions
from core.music import LavalinkVoice, MusicError, MusicService, Player, Track


def settings():
    with patch.dict(os.environ, {"MUSIC_LAVALINK_URL": "http://127.0.0.1:2333",
                                 "MUSIC_LAVALINK_PASSWORD": "test-password", "MUSIC_BGUTIL_URL": ""}):
        return MusicSettings.from_config()


def track(name):
    return Track(name, name, "artist", 180_000, "youtube", name, None, 7)


class MusicTests(unittest.IsolatedAsyncioTestCase):
    async def test_hybrid_registration_and_legacy_media_names(self):
        async with commands.Bot(command_prefix="$", intents=discord.Intents.default(), help_command=None) as bot:
            await bot.add_cog(Music(bot, settings()))
            commands_expected = ("play", "search", "pause", "skip", "back", "stop", "queue", "shuffle", "clear",
                                 "autoplay", "filter", "nowplaying", "lyrics")
            for name in commands_expected:
                self.assertIsNotNone(bot.get_command(name), name)
                self.assertIsNotNone(bot.tree.get_command(name), name)
            self.assertEqual([p.name for p in bot.tree.get_command("play").parameters], ["query", "next"])
            self.assertIsNotNone(bot.get_command("music volume"))
            self.assertIsNotNone(bot.tree.get_command("music").get_command("loop"))
            flags = PlayOptions.parse_flags("A song name --next true")
            self.assertEqual(flags, {"query": ["A song name"], "next": ["true"]})

    async def test_external_settings_can_be_read_from_existing_config(self):
        with patch.dict(os.environ, clear=True), patch.object(config, "music_lavalink_url",
                                                               "https://music.example.com"), patch.object(
                config, "music_lavalink_password", "test-password"):
            external = MusicSettings.from_config()
        self.assertEqual(str(external.url), "https://music.example.com")
        self.assertFalse(external.public_nodes)

    async def test_discord_voice_handshake_includes_channel_id(self):
        guild = SimpleNamespace(id=41, change_voice_state=AsyncMock(), get_channel=lambda _: None)
        channel = SimpleNamespace(guild=guild, id=42, _get_voice_client_key=lambda: (41, "guild_id"))
        player = Player(guild, channel, 80, False, None)
        service = SimpleNamespace(update=AsyncMock())
        state = SimpleNamespace(_remove_voice_client=lambda _: None)
        voice = LavalinkVoice(SimpleNamespace(_connection=state), channel, service=service, player=player)
        connection = asyncio.create_task(voice.connect(timeout=1, reconnect=True, self_deaf=True))
        await voice.on_voice_server_update({"token": "voice-token", "endpoint": "voice.invalid"})
        await voice.on_voice_state_update({"session_id": "voice-session", "channel_id": "42"})
        await connection
        service.update.assert_awaited_once_with(player, voice={"token": "voice-token", "endpoint": "voice.invalid",
                                                               "sessionId": "voice-session", "channelId": "42"},
                                                volume=80)

    async def test_queue_repeat_skip_back_and_stale_events(self):
        a, b, c = [track(name) for name in ("alpha", "beta", "gamma")]
        guild = SimpleNamespace(id=42)
        service = MusicService(None, settings(), AsyncMock())
        service.update = AsyncMock()
        player = Player(guild, None, 80, False, None, queue=deque((a, b, c)))
        service.players[guild.id] = player
        await service.play_pending(player)
        self.assertIs(player.current, a)
        old_id = player.play_id
        await service.change_track(player, "skip")
        self.assertIs(player.current, b)
        await service.track_ended(player, {"reason": "finished", "track": {"userData": {"playId": old_id}}})
        self.assertIs(player.current, b)
        await service.change_track(player, "back")
        self.assertIs(player.current, a)
        self.assertEqual(list(player.queue), [b, c])
        player.repeat = "queue"
        await service.track_ended(player, {"reason": "finished", "track": {"userData": {"playId": player.play_id}}})
        self.assertIs(player.current, b)
        self.assertEqual(list(player.queue), [c, a])

    async def test_lavalink_v4_websocket_and_loading(self):
        requests = []
        async def websocket(request):
            self.assertEqual(request.headers["Authorization"], "test-password")
            self.assertEqual(request.headers["User-Id"], "7")
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            await socket.send_json({"op": "ready", "sessionId": "session", "resumed": False})
            async for _ in socket:
                pass
            return socket

        async def update(request):
            requests.append(await request.json())
            return web.json_response({"resuming": True})

        async def load(request):
            self.assertEqual(request.query["identifier"], "ytmsearch:my query")
            return web.json_response({"loadType": "search", "data": [{"encoded": "encoded", "info": {
                "title": "Test title", "author": "Test author", "identifier": "track-id", "sourceName": "youtube",
            }}]})

        app = web.Application()
        app.router.add_get("/v4/websocket", websocket)
        app.router.add_patch("/v4/sessions/session", update)
        app.router.add_get("/v4/loadtracks", load)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = settings().url.with_port(runner.addresses[0][1])
        bot = SimpleNamespace(user=SimpleNamespace(id=7), is_closed=lambda: False, wait_until_ready=AsyncMock())
        service = MusicService(bot, replace(settings(), url=url), AsyncMock())
        await service.start()
        self.addAsyncCleanup(service.close)
        tracks, playlist = await service.load(service.identifier("my query"), 7)
        self.assertEqual(requests, [{"resuming": True, "timeout": 60}])
        self.assertFalse(playlist)
        self.assertEqual((tracks[0].title, tracks[0].requester), ("Test title", 7))
        with self.assertRaises(MusicError):
            service.identifier("https://example.com/unsupported")
