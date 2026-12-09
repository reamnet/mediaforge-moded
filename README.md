# ![MediaForge](media/external/banner.png)

### A Discord bot for editing and creating videos, images, GIFs, and more!

## general technical info about the bot

- inspired by [esmBot](https://github.com/esmBot/esmBot)
- uses discord.py 2
- uses libvips for captioning
- uses FFmpeg for media processing

## self-host with docker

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
cases, [the docker distribution](#self-host-with-docker) is much better.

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

Set `media_host_url` in `config.py` and restart MediaForge. The bot starts an internal HTTP listener and posts a download link when the processed file exceeds the smaller of `file_upload_limit` and Discord's available attachment limit. The example configuration uses 20 MiB. Existing configurations keep their current limit. Files within the limit are attached as usual. With hosting disabled, the bot still tries to shrink oversized media to fit Discord.

```python
file_upload_limit = 20 * 1024**2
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

Anyone with a link can download the file until you manually remove it, even outside the original Discord channel. If upgrading, remove the obsolete `media_host_ttl_seconds` setting. Files still on disk keep their existing URLs. Keep proxy caching disabled. `way_too_big_size` caps result size and `max_file_size` caps incoming downloads.

Each new hosted file adds one JSON line to `hosted-media-logs/uploads.jsonl` by default. The entry records the UTC upload time, filename, size, media ID, Discord user, server, channel, and command. Server fields are empty for DMs. The bot keeps the audit log indefinitely and does not serve it over HTTP. Older files have no backfilled audit entries.

To verify the proxy, temporarily lower `file_upload_limit`, run a media command that produces a result above that limit, and download the file through the link in Discord. An ordinary result below the configured limit should still appear as an attachment.

Run the local delivery tests with `uv run --locked python -m unittest discover -s tests`. They use the example config and a local HTTP listener.

## Consolidating the standalone Discord bots

- Use `/togif` with a video attachment and optional `quality` (`low`, `medium`, `high`, or `original`), `start`, and `duration`. Times are in seconds. Prefix examples include `$gif high 12 6` when attached to or replying to a video. Omitting all options keeps the existing conversion. Explicit presets bypass the usual resolution resize, while MediaForge's existing input frame and FPS limits still apply before conversion.
- Use `/videodl`, `$download`, or `$get` with a video URL. Without a URL, the command uses media from the invoking message, the same-channel reply, or the immediately preceding message if there is no reply. Looking up other messages requires Read Message History. Video output is prepared as H.264/AAC MP4 for playback. The existing audio option is still available.
- New oversized results use MediaForge's existing `/media/` route and permanent private upload audit. MediaForge's configured input and result caps still apply. Use the bot owner's `$sync` command after updating to register the new slash options. Prefix examples assume the default `$` prefix.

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

Before stopping either old bot, open an existing GIF link and an existing watch-page link through their public domains. Test browser seeking and the direct video link as well. This first phase covers the shared command and delivery workflows. The standalone context menu, metadata lookup, watch-page generation for new uploads, archive tiering, and runtime updater are outside this phase.

## Optional outbound integrations

Leave `heartbeaturl` and `bot_list_data` unset or `None` to keep heartbeat and bot-list reporting disabled. Set `heartbeaturl` only to your own monitor. Use your own bot-list tokens if you opt into posting server counts. When migrating an existing `config.py`, review these values and replace any old `tips` or custom Discord emoji IDs with the current example values or your own.

Rebuild containers created from an older image so automatic updates use the new GitHub source. [reamnet/mediaforge-moded](https://github.com/reamnet/mediaforge-moded)

## legal stuff

[terms of service](media/external/terms_of_service.md)

[privacy policy](media/external/privacy_policy.md)
