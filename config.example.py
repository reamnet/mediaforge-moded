# COPY THIS FILE INTO A FILE CALLED config.py AND CHANGE THE VALUES AS NEEDED.
# discord API bot token https://discord.com/developers/applications
bot_token = "EXAMPLE_TOKEN"
# Optional BotBlock tokens for your own bot listings. see https://pypi.org/project/discordlists.py/
bot_list_data = None
# bot_list_data = {
#         "examplebotlist.com": {
#             "token": "exampletoken"
#         },
# }
# number of commands that can be processed at once. set to None to automatically use OS cpu core count.
# set to -1 to remove limit.
workers = None
# manually specify tempdir rather than using OS's default
override_temp_dir = None
# NOTICE is recommended, INFO prints more information about what bot is doing, WARNING only prints errors.
log_level = "NOTICE"
# amount of seconds cooldown per user commands have. set to 0 to disable cooldown
cooldown = 3
# minimum height/width that media will be sized up to if below
min_size = 100
# maximum height/width that media will be downsized to if above
max_size = 2000
# maximum size, in bytes, to download. see https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Content-Length
max_file_size = 2_048_000_000  # 2,048 MB
video_workers = 2  # combined GIF, metadata, and downloader jobs
ffmpeg_threads = 6  # CPU thread budget per GIF conversion (1-16)
gif_workers = 6  # parallel sections per GIF (1-16), capped by ffmpeg_threads and clip length
gif_max_source_pixels = 8_847_360  # 4096 x 2160
video_job_timeout = 300  # overall video job time limit, in seconds
video_allowed_guild_ids = []  # empty permits any guild or DM
video_legacy_prefixes = True  # enable additional ! and ? commands. !gif and $gif always work
ytdlp_auto_update = True  # check for stable releases at startup and every 24 hours
ytdlp_update_directory = "state/yt-dlp"  # private, persistent directory for verified versions
bot_host_name = None  # defaults to the runtime hostname
# maximum file size, in bytes, that a file can be. if resulting file is bigger than this, mediaforge instantly gives
# up and does not try to upload nor resize the file.
way_too_big_size = 2_048_000_000  # 2,048 MB
# the text to use for different messages, can be custom emojis or just any text
emojis = {
    "x": "❌",
    "warning": "⚠️",
    "question": "❓",
    "exclamation_question": "⁉️",
    "2exclamation": "‼️",
    "working": "⏳",
    "clock": "🕒",
    "one": "1️⃣",
    "two": "2️⃣",
    "three": "3️⃣",
    "resize": "↔️",
    "check": "✅",
}
# up to 25 tips that can show when using $help tips. type \n for a newline
tips = {
    "Media Searching": "MediaForge automatically searches for any media in a channel. Reply to a message with the "
                       "command to search that message first.",
    "File Formats": "MediaForge supports static image formats like PNG, animated image formats like GIF, and video "
                    "formats like MP4.",
    "Self-Hosting": "MediaForge is completely open source and anyone can host a clone "
                    "themself!\nhttps://github.com/reamnet/mediaforge-moded"
}
# Maximum Discord attachment size in bytes. Discord may impose a lower limit.
file_upload_limit = 20_000_000  # 20 decimal MB, like the standalone bots
# Set to the public HTTPS origin of your reverse proxy to enable oversized downloads.
media_host_url = None  # e.g. "https://media.example.com"
media_host_bind = "127.0.0.1"  # use "0.0.0.0" inside Docker
media_host_port = 8090
media_host_directory = "hosted-media"  # separate from override_temp_dir
media_host_log_directory = "hosted-media-logs"  # private and separate from the media and temp directories
media_host_archive_directory = None  # optional writable mount on the archive disk
media_host_hot_bytes = 10 * 1024**3
media_host_hot_days = 30  # age to move to archive. 0 disables age-based archival.
media_host_admin_ids = []  # Discord user IDs authorized to run cleanup
download_keep_attachments = True  # if hosting is enabled, also keep MP4s that already fit in Discord
# configured emoji size upload limit, in bytes
emoji_upload_limit = 256 * 1024 #  256 KiB, seems to be the default emoji limit?
# configured sticker size upload limit, in bytes
sticker_upload_limit = 512 * 1024  # 512 KiB, sticker limit
# this applies to every command. if any string arguments contain any of these words, the command will instantly
# fail. this is intended to block hateful language like slurs. not case sensitive.
# its in the config so i dont have to upload slurs to github...
blocked_words = []
# filename of the sqlite3 database. currently only used for storing server-specific prefixes.
db_filename = "database.db"
# default prefix for commands
default_command_prefix = "$"
# Optional heartbeat URL for an uptime monitor you control.
heartbeaturl = None
# how often (in seconds) to request the heartbeat url
heartbeatfrequency = 60
# number of shards
# set to None or remove and "the library will use the Bot Gateway endpoint call to figure out how many shards to use."
shard_count = None
# maximum number of frames an input video can have, will be trimmed if it's too long
max_frames = 1024
# maximum temp file size from FFmpeg. reduce if ffmpeg eats into your disk/memory too much, increase if youre able
max_temp_file_size = "2048M"
# cap FPS for sanity
max_fps = 100
# intermediate codecs that files are saved to between ffmpeg calls, i wouldn't touch these but depending on cpu/ssd
# speed, you might get better results with different ones
temp_vcodec = "utvideo"
temp_vpixfmt = "rgba"
temp_acodec = "pcm_s16le"
temp_vipscodec = "tiff"

# Discord music uses the same bot token. Set a Lavalink origin and password for native/external use.
# compose.music.yaml provides the internal node and supplies both values automatically.
music_lavalink_url = None  # "https://lavalink.example.com" or "http://127.0.0.1:2333"
music_lavalink_password = None
music_public_nodes = False  # opt in to using public TLS nodes when the configured node is unavailable
music_public_node_hosts = []  # optional allowed hostnames or *.example.com patterns
music_pot_provider_url = None  # optional bgutil provider origin for your Lavalink node
music_spotify_enabled = False  # enable Spotify on Lavalink as well
music_language = "en"  # en, es, it, tr, pt-BR
music_allowed_role_ids = []  # optional Discord role IDs permitted to control music
music_default_volume = 80
music_autoplay_default = False
music_autoplay_count = 25
music_search_platform = "ytmsearch"
music_queue_limit = 500
music_idle_seconds = 30
music_empty_channel_seconds = 60
