#!/usr/bin/env bash
# Run from a systemd timer or manually. Requires Docker Compose, curl and Python 3.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
if [[ ! -f .env.music ]]; then
    echo "Create .env.music from docker/music/env.example before running the updater." >&2
    exit 1
fi
exec 9>.music-update.lock
flock -n 9 || exit 0

release_version() {
    curl -fsSL --retry 2 --max-time 25 "https://api.github.com/repos/$1/releases/latest" |
        python3 -c 'import json, re, sys; tag = json.load(sys.stdin)["tag_name"]; version = tag.removeprefix("v"); sys.exit("Unexpected stable release tag") if not re.fullmatch(r"[0-9]+(\.[0-9]+){2}", version) else print(version)'
}

youtube=$(release_version lavalink-devs/youtube-source)
lavasrc=$(release_version topi314/LavaSrc)
lavalink=$(release_version lavalink-devs/Lavalink)
if [[ $lavalink != 4.* ]]; then
    echo "Expected a supported Lavalink 4 stable release." >&2
    exit 1
fi
plugins="./.music-plugins/youtube-$youtube-lavasrc-$lavasrc"
mkdir -p .music-plugins
if [[ ! -d "$plugins" ]]; then
    staging=$(mktemp -d .music-plugins/.download.XXXXXXXX)
    trap 'rm -rf "$staging"' EXIT
    download_plugin() {
        local artifact="$1" version="$2" repository_path="$3" url expected file
        file="$artifact-$version.jar"
        url="https://maven.lavalink.dev/releases/$repository_path/$version/$file"
        expected=$(curl -fsSL --retry 2 --max-time 25 "$url.sha256")
        expected=$(printf '%s' "$expected" | awk '{print $1}')
        if [[ ! $expected =~ ^[[:xdigit:]]{64}$ ]]; then
            echo "No valid SHA-256 checksum for $file." >&2
            return 1
        fi
        curl -fsSL --retry 2 --max-time 120 "$url" -o "$staging/$file"
        printf '%s  %s\n' "$expected" "$staging/$file" | sha256sum --check --status
        chmod 644 "$staging/$file"
    }
    download_plugin youtube-plugin "$youtube" dev/lavalink/youtube/youtube-plugin
    download_plugin lavasrc-plugin "$lavasrc" com/github/topi314/lavasrc/lavasrc-plugin
    chmod 755 "$staging"
    mv "$staging" "$plugins"
    trap - EXIT
fi
# The official image runs Lavalink as UID 322.
chmod 644 docker/music/application.yml

lavalink_image="ghcr.io/lavalink-devs/lavalink:$lavalink"
bgutil_image="brainicism/bgutil-ytdlp-pot-provider:latest"

docker pull "$lavalink_image"
docker pull "$bgutil_image"
lavalink_digest=$(docker image inspect --format '{{index .RepoDigests 0}}' "$lavalink_image")
bgutil_digest=$(docker image inspect --format '{{index .RepoDigests 0}}' "$bgutil_image")

versions=.music-versions.env
draft=$(mktemp .music-versions.XXXXXXXX)
trap 'rm -f "$draft"' EXIT
{
    printf 'MUSIC_PLUGIN_DIRECTORY=%s\n' "$plugins"
    printf 'MUSIC_YOUTUBE_PLUGIN_VERSION=%s\n' "$youtube"
    printf 'MUSIC_LAVASRC_VERSION=%s\n' "$lavasrc"
    printf 'MUSIC_LAVALINK_IMAGE=%s\n' "$lavalink_digest"
    printf 'MUSIC_BGUTIL_IMAGE=%s\n' "$bgutil_digest"
} > "$draft"

compose=(docker compose --env-file .env.music -f compose.music.yaml)
if "${compose[@]}" --env-file "$draft" up -d --wait --wait-timeout 240 lavalink bgutil-provider; then
    mv "$draft" "$versions"
else
    echo "Music update did not become healthy. Restoring the previous deployment." >&2
    if [[ -f "$versions" ]]; then
        "${compose[@]}" --env-file "$versions" up -d lavalink bgutil-provider
    else
        "${compose[@]}" stop lavalink bgutil-provider
    fi
    exit 1
fi
"${compose[@]}" --env-file "$versions" up -d --no-deps mediaforge
