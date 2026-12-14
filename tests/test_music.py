"""Verify music services without a Discord login."""

import asyncio
import os
import unittest
from collections import deque
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from aiohttp import web
from discord.ext import commands
from discord.ext.commands.view import StringView

from test_media_delivery import config  # Load the example configuration.
from cog.status import StatusCog
from commands.music import FilterView, Music, MusicSettings, PlayOptions, TrackView, play_source
from core import database
from core.music import LavalinkVoice, MusicError, MusicService, Player, Track
from main import MyBot


def settings():
    with patch.dict(os.environ, {"MUSIC_LAVALINK_URL": "http://127.0.0.1:2333",
                                 "MUSIC_LAVALINK_PASSWORD": "test-password", "MUSIC_BGUTIL_URL": ""}):
        return MusicSettings.from_config()


def track(name):
    return Track(name, name, "artist", 180_000, "youtube", name, None, 7)


class MusicTests(unittest.IsolatedAsyncioTestCase):
    async def test_compose_readiness_tracks_discord_connection(self):
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "ready"
            shard = SimpleNamespace(is_closed=lambda: False)
            bot = SimpleNamespace(is_ready=lambda: False, shards={0: shard})
            with patch.dict(os.environ, MEDIAFORGE_READY_FILE=str(marker)):
                cog = StatusCog(bot)
            try:
                await cog.update_readiness()
                self.assertFalse(marker.exists())
                bot.is_ready = lambda: True
                await cog.update_readiness()
                self.assertTrue(marker.exists())
                shard.is_closed = lambda: True
                await cog.update_readiness()
                self.assertFalse(marker.exists())
            finally:
                cog.cog_unload()

    async def test_full_startup_with_and_without_compose_music(self):
        for enabled in (True, False):
            environment = {"MUSIC_LAVALINK_URL": "http://lavalink:2333" if enabled else "",
                           "MUSIC_LAVALINK_PASSWORD": "test-password",
                           "MUSIC_BGUTIL_URL": "http://bgutil-provider:4416" if enabled else ""}
            with self.subTest(music=enabled), patch.dict(os.environ, environment), \
                    patch.object(config, "db_filename", ":memory:"), patch.object(config, "ytdlp_auto_update", False):
                async with MyBot(command_prefix="$", help_command=None, case_insensitive=True,
                                 intents=discord.Intents.default()) as bot:
                    await bot.setup_hook()
                    slash = bot.tree.get_commands(type=discord.AppCommandType.chat_input)
                    self.assertLessEqual(len(slash), 100)
                    for command in slash:
                        self.assertLessEqual(len(command.to_dict(bot.tree).get("options", [])), 25)
                    self.assertIsNotNone(bot.tree.get_command("gif"))
                    self.assertIsNotNone(bot.get_command("caption"))
                    for name in ("loop", "volume"):
                        self.assertEqual(bot.get_command(name).cog_name, "Editing")
                        self.assertEqual(bot.tree.get_command(name).binding.qualified_name, "Music" if enabled else "Editing")
                        if enabled:
                            self.assertEqual(bot.tree.get_command("media" + name).binding.qualified_name, "Editing")
                    if enabled:
                        self.assertIsNotNone(bot.tree.get_command("captions").get_command("caption"))
                        for name in ("play", "stop", "shuffle"):
                            self.assertIsInstance(bot.get_command(name).cog, Music)
                            self.assertIsNotNone(bot.tree.get_command(name))
                        self.assertIsNotNone(bot.get_command("shutdown"))
                        self.assertIsNotNone(bot.get_command("random"))
                    else:
                        self.assertIsNotNone(bot.tree.get_command("caption"))
                        self.assertIs(bot.get_command("stop"), bot.get_command("shutdown"))
                        self.assertIs(bot.get_command("shuffle"), bot.get_command("random"))
                self.assertIsNone(database.db)

    async def test_startup_failure_closes_database(self):
        with patch.object(config, "db_filename", ":memory:"), \
                patch.object(MusicSettings, "from_config", side_effect=ValueError("bad configuration")):
            with self.assertRaisesRegex(ValueError, "bad configuration"):
                async with MyBot(command_prefix="$", intents=discord.Intents.default()) as bot:
                    await bot.setup_hook()
            self.assertIsNone(database.db)

    async def test_hybrid_registration_and_legacy_media_names(self):
        async with commands.Bot(command_prefix="$", intents=discord.Intents.default(), help_command=None) as bot:
            await bot.add_cog(Music(bot, settings()))
            commands_expected = ("play", "search", "pause", "skip", "back", "stop", "queue", "shuffle", "clear",
                                 "autoplay", "filter", "nowplaying", "lyrics")
            for name in commands_expected:
                self.assertIsNotNone(bot.get_command(name), name)
                self.assertIsNotNone(bot.tree.get_command(name), name)
            params = bot.tree.get_command("play").parameters
            self.assertEqual([p.name for p in params], ["file", "query", "next"])
            self.assertEqual(params[0].type, discord.AppCommandOptionType.attachment)
            self.assertFalse(any(p.required for p in params))
            self.assertIsNotNone(bot.get_command("music volume"))
            self.assertIsNotNone(bot.tree.get_command("music").get_command("loop"))
            flags = PlayOptions.parse_flags("A song name --next true")
            self.assertEqual(flags, {"query": ["A song name"], "next": ["true"]})

    async def test_play_parses_bare_upload_signed_url_and_search(self):
        url = "https://cdn.discordapp.com/attachments/123/456/song.flac?ex=abcd&is=1234&hm=4567"
        upload = SimpleNamespace(url=url)
        cog = Music(None, settings())
        cog.play.cog = cog
        cog.channel_for = Mock(return_value="voice")
        cog.service.load_attachment = AsyncMock(return_value=track("song.flac"))
        cog.service.load = AsyncMock(return_value=([track("search")], False))
        cog.service.enqueue = AsyncMock(return_value=SimpleNamespace(controller=None))
        for text, files, first in [("", [upload], False), (" --next true", [upload], True),
                                   (f" <{url}>", [], False), (" some song", [], False)]:
            with self.subTest(text=text):
                ctx = SimpleNamespace(view=StringView(text), message=SimpleNamespace(attachments=files),
                                      command=cog.play, interaction=None, author=SimpleNamespace(id=17),
                                      guild=1, channel=2, send=AsyncMock())
                await cog.play._parse_arguments(ctx)
                await cog.play.callback(*ctx.args, **ctx.kwargs)
                self.assertEqual(cog.service.enqueue.await_args.kwargs["first"], first)
        self.assertEqual(cog.service.load_attachment.await_count, 3)
        cog.service.load_attachment.assert_awaited_with(url, 17)
        cog.service.load.assert_awaited_once_with("ytmsearch:some song", 17)

    async def test_one_controller_updates_and_closes_with_session(self):
        cog = Music(None, settings())
        channel = SimpleNamespace(send=AsyncMock())
        player = Player(SimpleNamespace(id=1), None, 80, False, channel, current=track("one"))
        cog.service.players[1] = player
        await cog.announce(player)
        view = player.controller_view
        message = player.controller
        self.assertIsNone(view.timeout)
        player.current = track("two")
        await cog.announce(player)
        channel.send.assert_awaited_once()
        self.assertEqual(message.edit.await_args.kwargs["embed"].description, "two")
        await cog.service.remove(player)
        self.assertTrue(view.is_finished())
        message.delete.assert_awaited_once()
        self.assertIsNone(player.controller)

    async def test_playlist_keeps_title_and_tracks(self):
        service = MusicService(None, settings(), AsyncMock())
        service.ready.set()
        service.request = AsyncMock(return_value={"loadType": "playlist", "data": {
            "info": {"name": "Road trip"}, "tracks": [{"encoded": "id", "info": {"title": "Song"}}]}})
        songs, playlist = await service.load("url", 12)
        self.assertTrue(playlist)
        self.assertEqual(songs[0].playlist_name, "Road trip")
        self.assertEqual(songs[0].requester, 12)

    async def test_search_queue_and_filter_pages(self):
        cog = Music(None, settings())
        songs = [track(f"Song {i}") for i in range(12)]
        player = Player(SimpleNamespace(id=1), None, 80, False, None)
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        for selection, count in ((TrackView(cog, 1, songs, owner_id=1), 5),
                                 (TrackView(cog, 1, songs, player=player), 9)):
            self.assertEqual(len(selection.children[0].options), count)
            await selection.next(interaction)
            self.assertEqual(selection.children[0].options[0].label, f"Song {count}")
        filters = FilterView(cog, player)
        self.assertIn("nightcore", filters.names)
        await filters.switch(interaction)
        self.assertIn("rock", filters.names)
        self.assertNotIn("nightcore", filters.names)

    async def test_play_message_link_reply_and_previous_require_access(self):
        url = "https://media.discordapp.net/attachments/123/456/track.FLAC"
        message = SimpleNamespace(attachments=[SimpleNamespace(url=url)])
        channel = Mock(spec=discord.VoiceChannel, id=123)
        channel.permissions_for.return_value = SimpleNamespace(view_channel=True, read_message_history=True)
        channel.fetch_message = AsyncMock(return_value=message)
        async def history(**kwargs):
            yield SimpleNamespace(attachments=[], content="Command $paly does not exist")
            yield SimpleNamespace(attachments=[SimpleNamespace(url="https://example.com/file.jpg")])
            yield message
            self.fail("Search went past the latest audio file")
        channel.history.side_effect = history
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, get_channel_or_thread=Mock(return_value=channel)),
                              author=SimpleNamespace(id=17), interaction=None, channel=channel,
                              message=SimpleNamespace(reference=None))
        self.assertEqual(await play_source(ctx, None, ""), url)
        channel.history.assert_called_once_with(limit=50, before=ctx.message)
        ctx.interaction = True
        self.assertEqual(await play_source(ctx, None, ""), url)
        ctx.interaction = None
        ctx.message.reference = SimpleNamespace(channel_id=123, message_id=77)
        self.assertEqual(await play_source(ctx, None, ""), url)
        channel.fetch_message.assert_awaited_once_with(77)
        link = "https://discord.com/channels/1/123/99"
        self.assertEqual(await play_source(ctx, None, link), url)
        channel.fetch_message.assert_awaited_with(99)
        channel.fetch_message.reset_mock()
        channel.permissions_for.return_value.read_message_history = False
        for source in (link, "", "https://discord.com/channels/2/123/99"):
            with self.assertRaisesRegex(MusicError, "AUDIO_MESSAGE"):
                await play_source(ctx, None, source)
        channel.fetch_message.assert_not_awaited()

    async def test_play_searches_for_approved_music_links_only(self):
        url = "https://www.youtube.com/watch?v=oHg5SJYRHA0"
        channel = Mock(spec=discord.VoiceChannel, id=123)
        channel.permissions_for.return_value = SimpleNamespace(view_channel=True, read_message_history=True)

        async def history(**kwargs):
            yield SimpleNamespace(attachments=[], content="https://example.org/other")
            yield SimpleNamespace(attachments=[], content=url)

        channel.history.side_effect = history
        ctx = SimpleNamespace(author=SimpleNamespace(id=17), channel=channel, message=SimpleNamespace(reference=None))
        service = MusicService(None, settings(), AsyncMock())
        self.assertEqual(await play_source(ctx, None, "", service=service), url)

    async def test_signed_audio_checks_origin_and_header_before_lavalink(self):
        url = "https://cdn.discordapp.com/attachments/123/456/my%20song.flac?ex=ab&is=12&hm=45"
        service = MusicService(None, settings(), AsyncMock())
        response = SimpleNamespace(status=206, content=SimpleNamespace(readexactly=AsyncMock()))
        manager = AsyncMock()
        manager.__aenter__.return_value = response
        service.public_http = SimpleNamespace(get=Mock(return_value=manager))
        service.load = AsyncMock(return_value=([track("Unknown title")], False))
        for invalid in (url.replace("com/", "com.example.org/"), url.replace("attachments", "other"),
                        url.replace(".flac", ".m3u8"), url.replace("https:", "http:")):
            with self.assertRaises(MusicError):
                await service.load_attachment(invalid, 17)
        service.public_http.get.assert_not_called()
        response.content.readexactly.return_value = b"#EXTM3U\nhttp"
        with self.assertRaisesRegex(MusicError, "AUDIO_UNAVAILABLE"):
            await service.load_attachment(url, 17)
        service.load.assert_not_awaited()
        response.content.readexactly.return_value = b"fLaC" + bytes(8)
        result = await service.load_attachment(url, 17)
        self.assertFalse(service.public_http.get.call_args.kwargs["allow_redirects"])
        service.load.assert_awaited_once_with(url, 17)
        self.assertEqual(result.title, "my song.flac")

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
