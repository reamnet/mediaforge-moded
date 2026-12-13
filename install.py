"""Install MediaForge with its bundled Docker Compose music services."""

import argparse
import getpass
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


MUSIC = Path("docker/music")
UNIT = "mediaforge-music-update"
COMPOSE = ["docker", "compose", "--env-file", ".env.music", "-f", "compose.music.yaml"]


def create_private_file(path, contents):
    # Publish the complete file without overwriting an existing configuration.
    with tempfile.NamedTemporaryFile(mode="w", dir=".", encoding="utf-8") as draft:
        draft.write(contents)
        draft.flush()
        os.link(draft.name, path)


def configure():
    if not Path("config.py").exists():
        token = os.environ.pop("MEDIAFORGE_DISCORD_TOKEN", "").strip()
        if not token:
            if not sys.stdin.isatty():
                sys.exit("Run in a terminal to enter the bot token or set MEDIAFORGE_DISCORD_TOKEN.")
            token = getpass.getpass("Discord bot token (hidden): ").strip()
        if not token or token == "EXAMPLE_TOKEN":
            sys.exit("A Discord bot token is required.")
        config = Path("config.example.py").read_text(encoding="utf-8")
        config = config.replace('"EXAMPLE_TOKEN"', json.dumps(token), 1)
        config = config.replace('db_filename = "database.db"', 'db_filename = "/mediaforge/state/database.db"')
        create_private_file("config.py", config)
    if not Path(".env.music").exists():
        settings = (MUSIC / "env.example").read_text(encoding="utf-8")
        password = secrets.token_hex(24)
        settings = settings.replace("MUSIC_LAVALINK_PASSWORD=", f"MUSIC_LAVALINK_PASSWORD={password}", 1)
        create_private_file(".env.music", settings)


def install_timer():
    # Run updates as the same account that successfully started Compose.
    admin = [] if os.geteuid() == 0 else ["sudo"]
    directory = str(Path.cwd()).replace("%", "%%")
    if "\n" in directory or "\r" in directory:
        sys.exit("Use a checkout path without line breaks to install the systemd timer.")
    service = (MUSIC / f"{UNIT}.service").read_text(encoding="utf-8")
    service = service.replace("WorkingDirectory=/opt/mediaforge", f"User={os.geteuid()}\nWorkingDirectory={directory}")
    with tempfile.TemporaryDirectory() as staging:
        unit = Path(staging) / f"{UNIT}.service"
        unit.write_text(service, encoding="utf-8")
        subprocess.run([*admin, "install", "-m", "644", unit, MUSIC / f"{UNIT}.timer", "/etc/systemd/system/"],
                       check=True)
    subprocess.run([*admin, "systemctl", "daemon-reload"], check=True)
    subprocess.run([*admin, "systemctl", "enable", "--now", f"{UNIT}.timer"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-timer", action="store_true", help="Skip installation of the systemd timer")
    args = parser.parse_args()
    os.chdir(Path(__file__).resolve().parent)
    for program in ("docker", "curl", "flock", "sha256sum", "bash"):
        if not shutil.which(program):
            sys.exit(f"Install {program} and rerun the installer.")
    subprocess.run(["docker", "compose", "version"], check=True)
    subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], check=True)
    configure()
    model = json.loads(subprocess.check_output([*COMPOSE, "config", "--format", "json"]))
    node = model["services"]["mediaforge"]["environment"]["MUSIC_LAVALINK_URL"]
    if subprocess.run([*COMPOSE, "pull", "mediaforge"]).returncode:
        print("Prebuilt image unavailable. Building MediaForge from this checkout.", flush=True)
        subprocess.run([*COMPOSE, "build", "mediaforge"], check=True)
    if node.rstrip("/") != "http://lavalink:2333":
        subprocess.run([*COMPOSE, "up", "-d", "--no-deps", "mediaforge"], check=True)
        print("Started MediaForge with the configured external Lavalink node.")
        return

    subprocess.run(["bash", "docker/music/update.sh"], check=True)
    if args.no_timer:
        return
    if not Path("/run/systemd/system").is_dir():
        print("No systemd detected. Schedule docker/music/update.sh at boot and weekly on this host.")
        return
    print("Installing the boot and weekly music update timer. This step may request sudo access.", flush=True)
    install_timer()
    print("Enabled automatic music updates at boot and every seven days.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"Installation failed. Fix the error and rerun python3 install.py.\n{error}")
