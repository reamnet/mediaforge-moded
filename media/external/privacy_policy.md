# MediaForge Privacy Policy

See the [Terms of Service](terms_of_service.md).

## Text and Commands

Through [discord.py](https://github.com/Rapptz/discord.py), MediaForge internally scans every message in the channels it
has access to. It ignores all commands
except the ones containing the server's command prefix. All attempted command invocations, via classic chat commands or
new slash commands, are logged to the console for debugging and monitoring purposes. The logged data includes the
command, command arguments, the user, channel, and server. This data may be occasionally saved to be analyzed for
debugging but is never publicly released nor permanently stored.

## Media

When requested by a command, MediaForge searches the channel for media, downloads it to temporary storage, and
cleans up those temporary files after processing.

If the operator enables hosted downloads, oversized results are copied to a separate directory on the host.
Anyone with a download link can retrieve the result until the operator removes it. The bot keeps a private
audit log with the upload time, filename, and Discord user, server, channel, and command. Hosted files and
their audit entries are retained indefinitely unless the operator removes them. Hosted downloads are disabled
by default.

## Self-hosted instances

MediaForge stores server prefixes and bans in SQLite. Operators control log retention and can optionally send
heartbeats to an uptime monitor or server counts to bot listings they configured. Contact the operator of the
instance you use for questions about its data handling. The source is available on GitHub. [MediaForge fork](https://github.com/reamnet/mediaforge-moded)

## Remember the Human

I am only human, and although I will try my best to uphold these practices, the chance of a mistake, hack, or other
attack is non-zero, and I am not liable for any damages caused.
