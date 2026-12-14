# ![MediaForge](media/external/banner.png)

### A Discord bot for editing and creating videos, images, GIFs, and more!

## Quick install with music and automatic updates

On a Linux host with systemd, install [Docker Engine with Compose v2](https://docs.docker.com/engine/install/), Git, Python 3.9+, and curl. Use an account that can run Docker and sudo. Enable **Message Content Intent** for your bot in the [Discord Developer Portal](https://discord.com/developers/applications).

```sh
git clone https://github.com/reamnet/mediaforge-moded.git
cd mediaforge-moded
python3 install.py
```

Enter your bot token at the hidden prompt. The installer creates private `config.py` and `.env.music` files, generates the Lavalink password, starts MediaForge and the bundled music services, and enables the boot and weekly music update timer. It may ask for sudo to install the timer. The first run can take longer if Docker needs to build MediaForge locally.

Run `python3 install.py` again in an existing checkout to reuse its settings. New installs keep the database and yt-dlp versions in the Compose state volume. If you already use a database, keep your existing path and mount or migrate it before switching. Set `media_host_url` in `config.py` and [configure a reverse proxy](#oversized-downloads-behind-a-reverse-proxy) to share large files.

Check the logs for `Logged in as`, then run `$sync` as the bot owner to register slash commands. The MediaForge container reports `healthy` once the bot is ready and all Discord shards are connected. If it stays `unhealthy`, check the logs for login or startup errors.

```sh
docker compose --env-file .env.music --env-file .music-versions.env -f compose.music.yaml logs -f mediaforge
```

### Update an existing Compose installation

Run these commands in your existing checkout. They rebuild MediaForge and recreate Lavalink to reload its audio settings. Active playback stops during the update. Configuration and named volumes stay in place. Run `$sync` once the bot is online.

```sh
git pull --ff-only
docker compose --env-file .env.music --env-file .music-versions.env -f compose.music.yaml up -d --build --force-recreate lavalink mediaforge
```

Parallel GIFs and Discord audio support work with your existing `config.py`. To match all three standalone defaults, check these settings in that file before restarting. The last setting keeps an extra copy of small MP4 downloads on your configured media host, where anyone with the link can access them. Set it to `False` to skip those copies.

```python
video_legacy_prefixes = True
file_upload_limit = 20_000_000
download_keep_attachments = True
```

**Update schedule** — yt-dlp checks at bot startup and every 24 hours. Bundled Lavalink, the YouTube and LavaSrc plugins, and the token provider check at host boot and every seven days. See [music updates](#boot-and-weekly-dependency-updates) for other hosts and opt-outs.

## general technical info about the bot

- inspired by [esmBot](https://github.com/esmBot/esmBot)
- uses discord.py 2
- uses libvips for captioning
- uses FFmpeg for media processing

## Standalone Docker installation without bundled music

### to install

as of writing, a working docker copy of MediaForge takes up ~3.46GB. if this is a concern and you are using some of the
apt libraries MediaForge does, see [to self-host natively](#to-self-host-natively)

All you need to install yourself is [Docker Desktop](https://docs.docker.com/get-docker/)

once that's installed, run these commands in your terminal of choice.

```shell
git clone https://github.com/reamnet/mediaforge-moded.git
cd mediaforge-moded
docker build -t mediaforge-moded .
docker run -it --cap-add SYS_NICE --name mediaforge mediaforge-moded
```

on linux, you may need to run docker with `sudo`

on linux, add `--device /dev/dri:/dev/dri` to the `docker run` command to enable hardware acceleration for ffmpeg.
you'll need the appropriate drivers installed on the host OS for this to work.

if the installation succeeded, you should be prompted with some options. you'll need to select "Edit Config". this will
open a text editor within your terminal. the 1 required config setting to change for proper functionality is the
[discord token](https://github.com/reactiflux/discord-irc/wiki/creating-a-discord-bot-&-getting-a-token). be sure not to
add or remove quotes. press `CTRL+S` to save and `CTRL+X` to exit. Enable the Message Content intent in the Discord developer portal for prefix commands.

if you don't want to use the built-in text editor, you can [get the example config from GitHub](config.example.py), hold
down `CTRL+K` to clear the file and then use `CTRL+V` to paste in your config.

### to run

run in your favorite terminal:

```shell
docker start -ia mediaforge
```

by default, MediaForge will await user input for 10 seconds before attempting to run the bot automatically.

### to stop

killing the terminal window/`CTRL+C` won't kill the bot, because docker runs in the background.

to stop the bot, run

```shell
docker stop mediaforge
```

if the bot refuses to stop for some reason, you can run

```shell
docker kill mediaforge
```

to forcibly kill it.

### to limit resource consumption

since docker is very containerized, you can easily limit the amount of resources it's allowed to consume.

the main command to do this is [`docker update`](https://docs.docker.com/engine/reference/commandline/update/#usage),
though most of these arguments can be passed verbatim to `docker run` during setup.

the most useful options are `--memory` and `--cpus`.

for example, this is (as of writing) what the official MediaForge bot uses:

```shell
docker update --memory 9000M --memory-swap -1 --cpus "3.9" mediaforge
```

- `--memory 9000M`: this limits it to 9gb (9000mb) of physical memory
- `--memory-swap -1`: this allows it to use as much swap memory as it wants (swap memory is temporarily storing memory
  on disk)
- `--cpus "3.9"`: the host server has 4 cores, so this allows it to use "3.9"/4 (97.5%) of the PC's CPU time.

### Automode

this is designed to work with hosting providers where terminal control is not possible. There are 3 arguments to this
mode that can be set as
docker [build arguments](https://docs.docker.com/engine/reference/commandline/build/#build-arg)
or [environment variables](https://docs.docker.com/engine/reference/commandline/run/#env)
.
`AUTOMODE`: set to "ON" to enable automode
`AUTOUPDATE`: set to "ON" to update code from `reamnet/mediaforge-moded`'s `master` branch and refresh packages on each run
`CONFIG`: base64 encoded version of your config file.

#### to encode base 64

##### on linux:

- `base64 config.py` prints the output to terminal
- `base64 config.py > config.txt` writes the output to `config.txt`

##### with python:

```python
import base64

with open("config.py", "rb") as f:
    out = base64.b64encode(f.read())
print(out)  # write to terminal
# write to file
with open("config.txt", "wb+") as f:
    f.write(out)
```

## to self-host natively

MediaForge is a complex application and manually installing all dependencies is a headache. for almost all use
cases, [the Docker quick install](#quick-install-with-music-and-automatic-updates) is much better.

### summary

ensure your OS is one of the [supported OSes](#supported-oses), then install the [python libraries](#python-libraries)
and the [non-python libraries](#non-python-libraries), set up the [config](#config), and [run](#to-run)

### supported OSes

built and tested on windows 11 and debian bookworm (inside docker). these 2 OSes (and their successors) will
continue to be officially supported.

MediaForge only has official support for x86_64, but ARM64 seems to work fine

will _probably_ work on macos and other linux/unix distros if the below libraries are available but theyre untested and
unsupported. just replace `apt-get` with your system's preferred package manager ([`brew`](https://brew.sh/) for macos)

on Windows, color emojis won't work. no idea why, just is a windows pango bug.

### python libraries

- MediaForge depends on Python ≥3.11. `uv` will install it automatically.
- This project uses [`uv`](https://github.com/astral-sh/uv), which will automatically install python and dependencies on
  run.
    - install `uv` with [these instructions](https://docs.astral.sh/uv/getting-started/installation/) (varies per
      system)
    - part of [`pyvips`](https://pypi.org/project/pyvips/) is built from source on installation.
        - on Windows this will require the MSVC compiler, which is an optional component
          of [Visual Studio](https://visualstudio.microsoft.com/downloads/)
        - on Linux this will require [`gcc`](https://packages.ubuntu.com/bionic/gcc), installable
          by `sudo apt-get install gcc`

### non-python libraries

the bot uses many external CLI programs for media processing.

- FFmpeg - not included but [easily installable on windows and linux](https://ffmpeg.org/download.html)
    - **If installing on linux, ensure that ffmpeg version >= 5**
- libvips - installable on linux with `sudo apt-get install libvips-dev`
  . [windows instructions here](https://www.libvips.org/install.html#installing-the-windows-binary)
- ImageMagick - **not included** but [downloadable here](https://imagemagick.org/script/download.php)
- TTS
    - on linux, this uses [`mimic`](https://github.com/MycroftAI/mimic1). a pre-compiled binary is included.
        - the male and female voices are downloaded from mimic's repo on bot start if they are not detected. if you want
          to re-download for some reason, delete the 2 files ending in `.flitefox` in `tts/`
    - on windows, [`powershell`](https://aka.ms/powershell) is used to
      access [Windows's native TTS](https://docs.microsoft.com/en-us/uwp/api/windows.media.speechsynthesis.speechsynthesizer)
      . Both are included in modern versions of Windows, but ensure powershell is in the system path.
- deno - [deno](https://deno.com/)
    - if you're curious, it's used for the retro TTS and yt-dlp's bgpot plugin

### config

- create a copy of [`config.example.py`](config.example.py) and name it `config.py`.
- insert/change the appropriate config settings such as your discord api token. be sure not to add or remove quotes.
- Set `bot_token` for your own Discord application. Enable Message Content under Privileged Gateway Intents if you use prefix commands. The bot's `about` command provides the invite for the running instance.

### python

- developed and tested on python 3.11. use that or a later compatible version

### to run

- once you've set up all of the libraries, just run the program with `uv run python src/main.py` make sure it can read
  and write to the
  directory it lives in and also access/execute all the aforementioned libraries
- terminate the bot by running the `shutdown` command, this will _probably_ close better than a termination

## Oversized downloads behind a reverse proxy

Set `media_host_url` in `config.py` and restart MediaForge. The bot starts an internal HTTP listener and posts a download link for oversized results. GIFs use the configured cutoff and fall back to hosting if Discord rejects the upload. Other formats also check Discord's advertised limit before uploading. The example configuration uses 20 MB (20,000,000 bytes). Existing configurations keep their current limit. Files within the limit are attached as usual. With hosting disabled, the bot still tries to shrink oversized media to fit Discord.

```python
file_upload_limit = 20_000_000
media_host_url = "https://media.example.com"
media_host_bind = "127.0.0.1"
media_host_port = 8090
media_host_directory = "hosted-media"
media_host_log_directory = "hosted-media-logs"
```

Point your domain at the reverse proxy, terminate TLS there, and forward `/media/` unchanged to `http://127.0.0.1:8090`. For example, place this location inside the Nginx HTTPS server block for `media.example.com`:

```nginx
location /media/ {
    access_log off;
    proxy_cache off;
    proxy_pass http://127.0.0.1:8090;
}
```

For Docker with a proxy on the same host, use `media_host_bind = "0.0.0.0"` in your config. Publish the port on host loopback and mount separate persistent volumes for downloads and audit logs.

```sh
docker run -it --cap-add SYS_NICE --name mediaforge \
  -p 127.0.0.1:8090:8090 \
  --mount type=bind,src="$PWD/config.py",dst=/mediaforge/config.py,readonly \
  --mount type=volume,src=mediaforge-downloads,dst=/mediaforge/hosted-media \
  --mount type=volume,src=mediaforge-download-logs,dst=/mediaforge/hosted-media-logs \
  mediaforge-moded
```

Create `config.py` from the example and set your token before running that command. If the proxy runs in another container on the same Docker network, point it at `http://mediaforge:8090` and omit the host port mapping. Keep both writable storage directories separate from each other and the bot's temporary directory. Keep both volumes across container replacements.

Anyone with a link can download the file until you manually remove it, even outside the original Discord channel. If upgrading, remove the obsolete `media_host_ttl_seconds` setting. Files still on disk keep their existing URLs. Keep proxy caching disabled. As in the standalone GIF bot, public GIF responses allow clients to cache the animation for up to an hour. `way_too_big_size` caps result size and `max_file_size` caps incoming downloads.

Each new hosted file adds one JSON line to `hosted-media-logs/uploads.jsonl` by default. The entry records the UTC upload time, filename, size, media ID, Discord user, server, channel, and command. Server fields are empty for DMs. The bot keeps the audit log indefinitely and does not serve it over HTTP. Older files have no backfilled audit entries.

To verify the proxy, temporarily lower `file_upload_limit`, run a media command that produces a result above that limit, and download the file through the link in Discord. An ordinary result below the configured limit should still appear as an attachment.

Run the local delivery tests with `uv run --locked python -m unittest discover -s tests`. They use the example config and a local HTTP listener.

## Consolidating the standalone Discord bots

Configure the merged features in the same MediaForge `config.py`. Docker's **Edit Config** menu, a mounted `config.py`, and Automode's `CONFIG` variable still use that file. Run MediaForge with one Discord application and its `bot_token`. Use the bot owner's `$sync` command after updating to register the new slash options and message action. Both `!gif` and `$gif` work by default. New installs enable `!gifstatus`, `?get` and the other standalone prefixes. Set `video_legacy_prefixes = False` to disable these extra commands.

| Feature | MediaForge commands |
| --- | --- |
| GIF from a video attachment, reply, or link | `!gif`, `$gif`, `/gif`, `/togif`, `$gifurl`, or **Apps → Convert to GIF** on a video message. |
| GIF help and channel diagnostics | `$gif help`, `/gifhelp`, `/gifstatus`. |
| Download a video or audio | `?get`, `?download`, `?vid`, `?dl`, `/videodl`, `$download`, `$get`, or their aliases. |
| Inspect a source without downloading it | `/videoinfo` or `$videoinfo`. When legacy prefixes are enabled, `?info`, `?i` and `?details` also work. |
| Uptime and storage usage | `?stats`, `?status`, `/stats`, `$status`, and `$ping` for gateway latency. |
| Remove hosted downloader videos | `?cleanup yes`, `/cleanup confirmation:yes` or `$cleanup yes`. Restricted to IDs in `media_host_admin_ids`. |

Media commands use the files you supply first. Reply to a message to select its media. Without a target, commands such as `$trim`, `$reverse`, and `$caption` scan up to 50 earlier messages in the current channel for compatible media. Commands with multiple inputs look for each missing file type. You and the bot need **Read Message History** for lookup.

Send `!gif` or `$gif` with a video attachment, paste a link after the command, or reply to a video or link. With no source or reply, the bot checks up to 50 earlier messages in the same channel, newest first. It skips chat, command errors, and incompatible attachments, including when the last video was a bot result such as `$trim`. It downloads direct video files and uses yt-dlp for supported video pages and streams in the same command.

Quality defaults to `medium` for both prefixes and the right-click action. Choose `low`, `medium`, `high`, or `original`. For example, use `!gif high` after a video or `$gif https://example.com/clip.mp4 original start=4 duration=3` for a three-second clip. Existing frame and FPS limits apply. With `media_host_url` configured, MediaForge uploads GIFs up to `file_upload_limit` (20 MB by default) directly to Discord. It hosts the original result if it exceeds that cutoff or Discord refuses the attachment due to size or permissions.

The GIF reply shows the source filename or video title when available and a direct link under `/media/` for hosted files. The server sends the complete GIF inline at the chosen quality. Discord decides whether to animate the link and may show only a link for very large files. Grant the bot **Embed Links** and **Attach Files** in the channel. Spoiler links stay hidden.

### Parallel GIF conversion

All GIF encoding uses the parallel converter adapted from [Discord-Video2Gif-Bot v1.4.1](https://github.com/reamnet/Discord-Video2Gif-Bot/tree/5a27910) with its [imported MIT notice](src/processing/ffmpeg/LICENSE.video2gif). FFmpeg prepares a shared palette and counts frames, then up to six processes encode sections. MediaForge joins the compressed frames and preserves their delays. It uses fewer processes for short clips and retries with one encoder if the sections cannot be joined safely.

The defaults apply to existing installs. In `config.py`, `gif_workers = 6` controls sections per GIF and `ffmpeg_threads = 6` sets the thread budget split between those workers. Both accept 1–16. Each worker gets at least 12 frames when splitting a clip. Set `gif_workers = 1` for single-process encoding. `gif_max_source_pixels` defaults to 8,847,360 (4096 × 2160). Allow temporary disk space for the sections and final GIF at the same time.

Parallel GIF encoding runs on the CPU. FFmpeg also tries hardware decoding automatically when a supported device is available. For VA-API in Docker on Linux, check for `/dev/dri/renderD128` on the host and uncomment the `devices` lines in `compose.music.yaml` before recreating MediaForge. CPU-only hosts need no changes.

Use `?help`, `?commands` or `?cmds` for [Discord Download Bot](https://github.com/reamnet/Discord-Download-bot/tree/4945bd7) commands. Downloads and metadata lookup take an explicit URL or use the invoking message, its same-channel reply, or the latest video in the previous 50 messages. Message lookup requires Read Message History. Video downloads are normalized to H.264/AAC MP4 and can use a hosted video player with a poster, a download link, and Discord preview metadata. All new player, media, and poster routes live under `/media/`. The existing Nginx location handles them. For a Discord embed, the configured HTTPS origin must be accessible to Discord and the bot needs Embed Links.

### Video limits, archival, and updates

- `video_workers` caps simultaneous GIF conversions, metadata lookups, and downloads. `video_job_timeout` bounds the queued video job, including downloading and conversion. `video_allowed_guild_ids` can restrict video commands to specific servers.
- The example config defaults to 2,048 MB (2,048,000,000 bytes) per input and per result, matching the standalone Download Bot. Existing deployments can update their own `config.py` to `max_file_size = 2_048_000_000`, `way_too_big_size = 2_048_000_000`, and `max_temp_file_size = "2048M"`, then restart the bot. The Discord attachment threshold is independent, so enable hosted downloads for large results. Allow disk space for concurrent jobs and FFmpeg intermediate files, and adjust `video_job_timeout` for slower transfers. For an internet-facing bot, restrict downloader egress to keep extractors and CDN requests away from private services.
- Optional SSD/HDD storage keeps newer media in `media_host_directory`. Set `media_host_archive_directory` to an existing separate archive mount and size the hot tier with `media_host_hot_bytes` and `media_host_hot_days`. Files move to the archive without link changes or automatic deletion. Keep the hot directory for playback metadata and posters, and keep the audit directory separate. In Docker, bind-mount the real archive disk into the container and use its in-container path. Prefer one bot instance per set of mounts.
- With hosting enabled, new installations also keep MP4s sent as Discord attachments, matching the standalone downloader. Set `download_keep_attachments = False` to store only oversized or rejected downloads. Existing settings are preserved. Cleanup applies to hosted videos registered by the downloader, skips active transfers, and retains audit records. Older hosted links from before the watch-page feature remain available.
- yt-dlp checks for stable releases at startup and daily by default for downloads and GIFs. The updater verifies a separate Python environment before switching new jobs to it. It keeps the previous working version on failure. Install `uv` and allow outbound HTTPS to PyPI and its package files. The private directory defaults to `state/yt-dlp` even if an older config sets `ytdlp_update_directory = None`. Compose persists it automatically. For standalone Docker, mount a volume at `/mediaforge/state`. Keep custom update paths outside public media and temporary directories. Set `ytdlp_auto_update = False` to use only the bundled version.

### Keep old links online during the cutover

Keep the legacy DNS names, TLS certificates, and paths. Point each old virtual host at its legacy storage service. Route new MediaForge links using the separate MediaForge origin configured above.

- **Old GIFs.** Mount the existing GIF directory read-only as `/srv/legacy/gifs` in Nginx. In the old GIF domain's HTTPS server block, use the location below. It maps `/gifs/example.gif` to `/srv/legacy/gifs/example.gif`. Disable the standalone bot's cleanup before retiring it.

```nginx
location /gifs/ {
    alias /srv/legacy/gifs/;
    autoindex off;
}
```

- **Old downloads.** Keep Discord Download Bot running in its documented `--web-only` mode and proxy the old domain to it. Retain the original hot, archive, and state mounts and the old `EXTERNAL_BASE_URL`. Forward `/watch/`, `/videos/`, and `/thumbnails/` unchanged so browser playback, previews, and direct links resolve. Static Nginx can also serve these URLs if you first export the watch pages and preserve the matching videos and posters across both storage tiers. [Discord Download Bot deployment guide](https://github.com/reamnet/Discord-Download-bot#development)

For the existing Download Bot Compose project, create a `compose.web-only.yaml` override and start it with `docker compose -f compose.yaml -f compose.web-only.yaml up -d`. It keeps the existing mounts and HTTP port without logging into Discord.

```yaml
services:
  bot:
    command: ["python", "-m", "videobot", "--web-only"]
```

Keep both Compose arguments for future restarts. Before retiring either original Discord application, open existing GIF and watch-page links through their public domains, test video seeking, and try a fresh attachment, right-click GIF, direct URL, and hosted video in Discord with the MediaForge account.

## Discord music with Lavalink

MediaForge includes BeatDock-style music playback on the same Discord bot account. Set it up with the bundled Lavalink node or enter the address of an external node in your existing `config.py`. Give the bot **Connect** and **Speak** in voice channels and **Send Messages** and **Embed Links** in the command channel. Enable **Message Content Intent** for prefix commands. After deployment, use the bot owner's `$sync` to register the new slash commands.

| Slash | Regular command | Behavior |
| --- | --- | --- |
| `/play` | `$play` with an audio file or `$play song or URL` | Play a file, track or playlist. Use `next:True` or append `--next true` to move it to the front. |
| `/search` | `$search song or URL` | Browse results and select a track. |
| `/pause`, `/skip`, `/back`, `/stop` | `$pause`, `$skip`, `$back`, `$stop` | Pause or resume, change tracks, or stop and disconnect. |
| `/queue`, `/shuffle`, `/clear` | `$queue`, `$shuffle`, `$clear` | Browse the queue, jump to a track, shuffle, or clear. |
| `/autoplay` | `$autoplay` | Queue related music when the current queue ends. |
| `/loop`, `/music loop` | `$music loop`, `$playloop` | Cycle between off, track, and queue repeat. |
| `/volume`, `/music volume` | `$music volume 60`, `$playvolume 60` | Set music volume from 1 to 100. |
| `/filter`, `/nowplaying`, `/lyrics` | `$filter`, `$nowplaying`, `$lyrics` | Audio effects and EQ presets, track controls, and LRCLIB lyrics. |
| `/invite`, `/music about` | `$invite`, `$music about` | Invite with voice permissions and check Lavalink status. |

Join a voice channel and attach a FLAC, MP3, WAV, Ogg or other supported audio file to `$play`, or use the `file` option in `/play`. You can also reply to the upload, use `$play` or `/play` without a source to find the latest supported audio attachment or music link in the last 50 messages, or paste a Discord attachment link or a message link from the same server. Both you and the bot need access to the message history. If a temporary file link expires, use the message link to get a fresh one.

The bundled private Lavalink node enables its HTTP source for Discord audio. If upgrading, recreate Lavalink to reload `docker/music/application.yml`, then run `$sync` to register the new slash option. For external nodes, enable the HTTP source only on a trusted private node. Attachment playback is disabled when public node discovery is enabled.

Music playback supports YouTube and YouTube Music, SoundCloud, Bandcamp, Twitch, Vimeo, and optional Spotify via the Lavalink plugins. Role restrictions, idle disconnects, autoplay, default volume, and playback response language are configurable in `config.example.py`. Search, queue, filter, and track messages offer Discord controls with the same voice-channel and role checks as commands.

### Bundled Docker node

With music enabled, Discord's 100-command limit requires grouping the caption slash commands under `/captions`, for example `/captions meme`. Prefix commands such as `$meme` and `$caption` still work. `$stop` and `$shuffle` control playback. Use `/mediavolume` and `/medialoop` for media editing. The original `$volume` and `$loop` prefix commands keep their media functions. Use `$shutdown` for owner shutdown and `$random` to shuffle video frames.

Run `python3 install.py` from the checkout as described in the [quick install](#quick-install-with-music-and-automatic-updates). For unattended setup, supply `MEDIAFORGE_DISCORD_TOKEN` through your secret manager when creating a new config. Existing configuration files take precedence. The installer uses the private Compose network for Lavalink and its YouTube token provider. It publishes the media HTTP port on loopback.

If you already mount media elsewhere, set `MEDIAFORGE_DOWNLOAD_VOLUME` and `MEDIAFORGE_LOG_VOLUME` to the existing Docker volume names or adapt the mounts before switching. Enable Spotify by setting `SPOTIFY_ENABLED=true` and providing your Spotify app ID and secret in `.env.music`. The node resolves Spotify metadata through its playback providers.

### Boot and weekly dependency updates

The quick installer enables `mediaforge-music-update.timer` on systemd hosts. It runs the updater from your checkout as the installing account. Keep the checkout in place. Check the schedule with `systemctl list-timers mediaforge-music-update.timer`. For an immediate check, run `./docker/music/update.sh`.

The updater verifies plugin SHA-256 checksums, pins Docker image digests, and restores the previous versions if the new Lavalink API fails its health check. Updates can interrupt playback while the bot reconnects. Use both `--env-file .env.music --env-file .music-versions.env` with manual Compose operations to retain the selected versions.

Use `python3 install.py --no-timer` to skip timer installation. Disable an existing timer with `sudo systemctl disable --now mediaforge-music-update.timer`. On hosts without systemd, schedule `docker/music/update.sh` at boot and weekly with your host scheduler. The updater requires Bash, Docker Compose, curl, Python 3.9+, `sha256sum`, and `flock`.

### External or public node

With your existing MediaForge deployment, set `music_lavalink_url` to the external Lavalink 4 origin, for example `https://lavalink.example.com`, and set `music_lavalink_password`. The equivalent variables are `MUSIC_LAVALINK_URL` and `MUSIC_LAVALINK_PASSWORD`. Use a recent Lavalink 4 build with Discord voice support and install the plugins for the sources you want. The operator of the external node controls its updates. To use an external node with the supplied Compose file, set both values in `.env.music` and add `MUSIC_BGUTIL_URL=` unless you run a separate provider. Then start MediaForge with `up -d --no-deps mediaforge`. Leave the bundled dependency timer disabled for that deployment.

Set `music_public_nodes = True` to opt into automatic discovery of public TLS Lavalink nodes. Optionally use `music_public_node_hosts` to limit discovery to trusted hosts. Public operators receive the search terms and Discord voice connection details needed for playback.

Music commands and translations follow [BeatDock 2.11.1](https://github.com/albertgmz/BeatDock/tree/091a6eb). MediaForge runs them in the shared Python bot, uses the existing role and voice-channel checks, and keeps public nodes opt-in. The bundled node uses automatically updated stable plugins. Search shows five results per page, the queue shows nine tracks, and one player message updates throughout each session.

## Optional outbound integrations

Leave `heartbeaturl` and `bot_list_data` unset or `None` to keep heartbeat and bot-list reporting disabled. Set `heartbeaturl` only to your own monitor. Use your own bot-list tokens if you opt into posting server counts. When migrating an existing `config.py`, review these values and replace any old `tips` or custom Discord emoji IDs with the current example values or your own.

Rebuild containers created from an older image so automatic updates use the new GitHub source. [reamnet/mediaforge-moded](https://github.com/reamnet/mediaforge-moded)

## legal stuff

[terms of service](media/external/terms_of_service.md)

[privacy policy](media/external/privacy_policy.md)
