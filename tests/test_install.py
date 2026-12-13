import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import install
from test_media_delivery import config
from processing.ytdlp import VideoDownloader


class InstallerTests(unittest.TestCase):
    def test_private_settings_are_reused(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder, chdir(folder), \
                patch.object(install, "MUSIC", root / "docker/music"), \
                patch.dict(os.environ, MEDIAFORGE_DISCORD_TOKEN="test-token"):
            Path("config.example.py").write_bytes((root / "config.example.py").read_bytes())
            install.configure()
            files = [Path("config.py"), Path(".env.music")]
            before = [path.read_text() for path in files]
            self.assertIn('bot_token = "test-token"', before[0])
            self.assertIn("/mediaforge/state/database.db", before[0])
            self.assertRegex(before[1], r"(?m)^MUSIC_LAVALINK_PASSWORD=[a-f0-9]{48}$")
            if os.name == "posix":
                for path in files:
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            install.configure()
            self.assertEqual(before, [path.read_text() for path in files])

    @unittest.skipUnless(os.name == "posix", "systemd is only supported on Linux")
    def test_timer_uses_actual_checkout_and_installing_account(self):
        commands = []

        def record(args, *, check):
            self.assertTrue(check)
            if "install" in args:
                service = args[-3].read_text()
                self.assertIn(f"WorkingDirectory={Path.cwd()}", service)
                self.assertIn(f"User={os.geteuid()}", service)
                self.assertIn("ExecStart=/bin/bash docker/music/update.sh", service)
                timer = args[-2].read_text()
                self.assertIn("OnBootSec=1min", timer)
                self.assertIn("OnUnitActiveSec=7d", timer)
            commands.append(args)

        with patch("install.subprocess.run", side_effect=record):
            install.install_timer()
        self.assertIn("install", commands[0])
        self.assertEqual(commands[-1][-4:], ["systemctl", "enable", "--now", "mediaforge-music-update.timer"])


class DownloaderUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_and_legacy_configs_enable_updates(self):
        self.assertEqual(VideoDownloader().directory, Path("state/yt-dlp").resolve())
        with patch("processing.ytdlp.config", SimpleNamespace(ytdlp_update_directory=None)):
            self.assertEqual(VideoDownloader().directory, Path("state/yt-dlp").resolve())
        with patch.object(config, "ytdlp_auto_update", False):
            self.assertIsNone(VideoDownloader().directory)

    async def test_failed_startup_check_retries_daily(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(config, "ytdlp_update_directory", directory):
            downloader = VideoDownloader()
            downloader.refresh = AsyncMock(side_effect=OSError)
            with patch("processing.ytdlp.asyncio.sleep", side_effect=InterruptedError) as sleep, \
                    self.assertLogs("core.clogs", level="WARNING"), self.assertRaises(InterruptedError):
                await downloader.maintain()
            downloader.refresh.assert_awaited_once_with(Path(directory).resolve() / "active.txt")
            sleep.assert_awaited_once_with(86400)
