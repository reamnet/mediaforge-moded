import json
from pathlib import Path

from config import temp_vipscodec
from processing.common import NonBugError
from processing.ffmpeg.ffprobe import va_codecs, get_acodec, get_vcodec
from processing.ffmpeg.parallel_gif import GifSettings, convert
from processing.mediatype import VIDEO, AUDIO, IMAGE, GIF
from processing.run_command import run_command
from utils.tempfiles import reserve_tempfile


async def videotogif(video):
    if (await get_vcodec(video))["codec_name"] == "gif":
        return video
    return await video_clip_to_gif(video, "standard", 0, None, loop=await video.gif_loop_count())


async def video_reencode(
        video):  # reencodes mp4 as libx264 since the png format used cant be played by like literally anything
    assert (mt := await video.mediatype()) in [VIDEO, GIF], f"file {video} with type {mt} passed to reencode()"
    # only reencode if need to ;)
    vcodec, acodec = await va_codecs(video)
    vcode = ["copy"] if vcodec == "h264" else ["libx264", "-pix_fmt", "yuv420p", "-vf",
                                               "scale=ceil(iw/2)*2:ceil(ih/2)*2,"
                                               # turns transparency into blackness
                                               "premultiply=inplace=1"]
    acode = ["copy"] if acodec == "aac" else ["aac", "-q:a", "2"]
    outname = reserve_tempfile("mp4")
    await run_command("ffmpeg", "-hide_banner", "-i", video, "-c:v", *vcode, "-c:a", *acode,
                      "-max_muxing_queue_size", "9999", "-movflags", "+faststart", outname)

    return outname


async def audio_reencode(audio):
    acodec = await get_acodec(audio)
    acode = ["copy"] if acodec == "aac" else ["aac", "-q:a", "2"]
    outname = reserve_tempfile("m4a")
    await run_command("ffmpeg", "-hide_banner", "-i", audio, "-c:a", *acode, outname)
    return outname


async def allreencode(file):
    if file.lock_codec:
        return file
    mt = await file.mediatype()
    if mt == IMAGE:
        return await mediatopng(file)
    elif mt == VIDEO:
        return await video_reencode(file)
    elif mt == AUDIO:
        return await audio_reencode(file)
    elif mt == GIF:
        return await videotogif(file)
    else:
        raise Exception(f"{file} of type {mt} cannot be re-encoded")


async def forcereencode(file):
    # this function always forces a reencode, allreencode doesnt reencode if codec is already good
    mt = await file.mediatype()
    if mt == IMAGE:
        outname = reserve_tempfile("png")
        await run_command("ffmpeg", "-hide_banner", "-i", file, "-frames:v", "1", "-c:v",
                          "png", "-pix_fmt", "rgba",
                          outname)

        return outname
    elif mt == VIDEO:
        outname = reserve_tempfile("mp4")
        await run_command("ffmpeg", "-hide_banner", "-i", file, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-vf",
                          "scale=ceil(iw/2)*2:ceil(ih/2)*2,"
                          # turns transparency into blackness
                          "premultiply=inplace=1", "-c:a", "aac", "-q:a", "2",
                          "-max_muxing_queue_size", "9999", "-movflags", "+faststart", outname)

        return outname
    elif mt == AUDIO:
        outname = reserve_tempfile("m4a")
        await run_command("ffmpeg", "-hide_banner", "-i", file, "-c:a", "aac", "-q:a", "2", outname)
        return outname
    elif mt == GIF:
        return await videotogif(file)
    else:
        raise Exception(f"{file} of type {mt} cannot be re-encoded")


async def giftomp4(gif):
    """
    converts gif to mp4
    :param gif: gif
    :return: mp4
    """
    outname = reserve_tempfile("mp4")
    await run_command("ffmpeg", "-hide_banner", "-i", gif, "-movflags", "faststart", "-pix_fmt", "yuv420p",
                      "-sws_flags", "spline+accurate_rnd+full_chroma_int+full_chroma_inp", "-vf",
                      "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-fps_mode", "vfr", outname)

    return outname


async def toaudio(media):
    """
    converts video to only audio
    :param media: video or audio ig
    :return: aac
    """
    name = reserve_tempfile("m4a")
    await run_command("ffmpeg", "-hide_banner", "-i", media, "-c:a", "aac", "-vn", name)

    return name


async def mediatoimage(media, imagetype):
    outname = reserve_tempfile(imagetype)
    await run_command("ffmpeg", "-hide_banner", "-i", media, "-frames:v", "1", "-c:v",
                      "copy" if (await get_vcodec(media))["codec_name"] == imagetype else imagetype, "-pix_fmt", "rgba",
                      outname)

    return outname


async def mediatopng(media):
    """
    converts media to png
    :param media: media
    :return: png
    """
    return await mediatoimage(media, "png")


async def mediatotempimage(media):
    return await mediatoimage(media, temp_vipscodec)


# this shit brokey, discord fucks apngs
async def toapng(video):
    outname = reserve_tempfile("animatedpng")
    outname.lock_codec = True
    await run_command("ffmpeg", "-i", video, "-f", "apng", "-plays", "0",
                      # "-filter_complex", "split[v],palettegen,[v]paletteuse",
                      # "-fps_mode", "vfr",
                      outname)

    return outname
    # ffmpeg method, removes dependence on apngasm but bigger and worse quality
    # outname = reserve_tempfile("png")
    # await run_command("ffmpeg", "-i", video, "-f", "apng", "-plays", "0", outname)


async def discord_mp4(video):
    """Prepare an MP4 for Discord and browser playback."""
    streams = json.loads(await run_command("ffprobe", "-v", "error", "-show_streams", "-of", "json", video))["streams"]
    picture = next((s for s in streams if s.get("codec_type") == "video"
                    and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not picture or not picture.get("width") or not picture.get("height"):
        raise NonBugError("The downloaded file has no playable video. Try an audio download instead.")
    output = reserve_tempfile("mp4")
    compatible = (picture.get("codec_name") == "h264" and picture.get("pix_fmt") == "yuv420p"
                  and picture["width"] % 2 == picture["height"] % 2 == 0)
    video_args = ["-c:v", "copy"] if compatible else [
        "-c:v", "libx264", "-preset", "fast", "-crf", "23", "-threads:v", "2",
        "-pix_fmt", "yuv420p", "-vf", "scale=ceil(iw/2)*2:ceil(ih/2)*2"
    ]
    if audio is None:
        audio_args = ["-an"]
    elif (audio.get("codec_name") == "aac" and audio.get("profile") in {None, "LC"}
          and audio.get("channels") in {1, 2}):
        audio_args = ["-c:a", "copy"]
    else:
        audio_args = ["-c:a", "aac", "-b:a", "160k", "-ac", "2", "-ar", "48000"]
    await run_command("ffmpeg", "-v", "error", "-nostdin", "-i", video,
                      "-map", f"0:{picture['index']}", "-map", "0:a:0?", "-sn", "-dn",
                      "-map_metadata", "-1", "-map_chapters", "-1", *video_args,
                      "-tag:v", "avc1", *audio_args, "-movflags", "+faststart", output)
    return output


async def video_clip_to_gif(video, quality, start, duration, *, loop=0):
    """Encode a GIF in the current MediaForge temp file session."""
    output = reserve_tempfile("gif")
    await convert(Path(video), Path(output), quality, start, duration, GifSettings.from_config(loop))
    output.lock_codec = True
    output.glc = loop
    return output
