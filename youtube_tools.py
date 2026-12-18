import json
import math
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import parse_qs, urlsplit

import yt_dlp

import captions
import clip_media
from transcription import transcribe, whisper_runtime

def video_id(url):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError()
    path = parts.path.strip("/").split("/")
    if parts.netloc == "youtu.be" and len(path) == 1:
        value = path[0]
    elif parts.netloc in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if path == ["watch"]:
            value = parse_qs(parts.query).get("v", [""])[0]
        elif len(path) == 2 and path[0] in ("shorts", "live", "embed"):
            value = path[1]
        else:
            raise ValueError()
    else:
        raise ValueError()
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
        raise ValueError()
    return value


def probe(path):
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams",
                                   "-show_format", "-of", "json", str(path)], timeout=60)
    info = json.loads(raw)
    tracks = info["streams"]
    video = next((s for s in tracks if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in tracks if s["codec_type"] == "audio"), None)
    duration = float(info["format"].get("duration", 0))
    if not video or not audio or duration <= 0:
        raise ValueError("The import needs playable video and audio tracks and a positive duration.")
    return video, audio, duration


def format_options(dl, formats):
    """Use the download selector for both the size estimate and the actual transfer."""
    choices = []
    context = {"formats": formats, "has_merged_format": any(
        f.get("vcodec") != "none" and f.get("acodec") != "none" for f in formats),
        "incomplete_formats": False}
    heights = {f["height"] for f in formats if isinstance(f.get("height"), int)
               and 0 < f["height"] <= 1080 and f.get("vcodec") != "none"}
    for height in sorted(heights, reverse=True):
        selection = next(iter(dl.build_format_selector(height_selector(height))(context)), None)
        if selection:
            tracks = selection.get("requested_formats") or [selection]
            sizes = [track.get("filesize") or track.get("filesize_approx") for track in tracks]
            choices.append(dict(height=height, bytes=sum(sizes) if all(sizes) else None))
    return choices


def height_selector(height):
    return f"bv[height={height}]+ba/b[height={height}]"


class MediaLogger:
    # yt-dlp diagnostics can contain signed media URLs. Report sanitized failures via job state.
    def debug(self, message):
        pass

    warning = error = debug


def recording_options():
    return dict(logger=MediaLogger(), no_warnings=True, noplaylist=True, quiet=True, noprogress=True, socket_timeout=25, retries=2,
                extractor_retries=1, fragment_retries=2, js_runtimes={"node": {}},
                compat_opts={"no-certifi"}, format_sort=["lang", "res", "vcodec:h264", "acodec:aac"])


def media_info(dl, key):
    info = dl.extract_info("https://www.youtube.com/watch?v=" + key, download=False)
    if info.get("live_status") in ("is_live", "is_upcoming") or not 0 < info.get("duration", 0) < math.inf:
        raise ValueError("Choose a finished recording with a known duration.")
    return info

def inspect(url):
    with yt_dlp.YoutubeDL(recording_options()) as dl:
        info = media_info(dl, video_id(url))
        formats = info.get("formats", [])
        languages = sorted({f["language"] for f in formats if f.get("language")
                            and f.get("acodec") not in (None, "none")})
        return {"title": info["title"], "duration": info["duration"],
                "language": info.get("language"), "languages": languages or sorted(captions.tracks(info)),
                "resolutions": format_options(dl, formats)}


def get_transcript(url, folder, work, language=None):
    """Use a directory dedicated to this source and requested language."""
    source = video_id(url)
    folder, work = Path(folder), Path(work)
    folder.mkdir(parents=True, exist_ok=True)
    cached = folder / "transcript.json"
    identity = folder / "source.json"
    request = {"source": source, "language": language}
    if not identity.exists():
        with identity.open("x", encoding="utf8") as file:
            json.dump(request, file)
    if json.loads(identity.read_text(encoding="utf8")) != request:
        raise ValueError("Use a separate directory for each source and language.")
    if cached.is_file():
        return json.loads(cached.read_text(encoding="utf8"))

    audio_path = folder / "speech-source"
    if not audio_path.is_file():
        with yt_dlp.YoutubeDL(recording_options()) as dl:
            info = media_info(dl, source)
            available = {f["language"] for f in info["formats"]
                         if f.get("language") and f.get("acodec") not in (None, "none")}
            available = available or set(captions.tracks(info))
            language = language or info.get("language")
            if language is None and len(available) > 1:
                raise ValueError("Choose a language from: " + ", ".join(sorted(available)))
            language = language or next(iter(available), "und")
            bundle = captions.retrieve(dl, info, language)
        if bundle is not None:
            temp = folder / "transcript.tmp"
            temp.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf8")
            temp.replace(cached)
            return bundle
        whisper_runtime(work)
        formats = [f for f in info["formats"] if f.get("vcodec") == "none"
                   and f.get("acodec") not in (None, "none")]
        if language != "und" and any(f.get("language") for f in formats):
            formats = [f for f in formats if f.get("language") == language]
        if not formats:
            raise ValueError("No audio-only track is available for the selected language.")
        # Prefer a segmented stream when offered; it also works on sources with unavailable direct URLs.
        track = next((f for f in reversed(formats) if f["protocol"].startswith("m3u8")), formats[-1])
        with tempfile.TemporaryDirectory(dir=folder) as staging:
            opts = dict(**recording_options(), format=track["format_id"],
                        outtmpl=str(Path(staging)/"audio.%(ext)s"))
            with yt_dlp.YoutubeDL(opts) as dl:
                dl.process_info(dict(track, id=source, title=info["title"],
                                     extractor=info.get("extractor", "youtube")))
            files = list(Path(staging).glob("audio.*"))
            if len(files) != 1 or files[0].suffix == ".part" or not files[0].stat().st_size:
                raise ValueError("Incomplete audio download.")
            files[0].replace(audio_path)
    transcribe(folder, work, lambda *_args, **_fields: None, audio_path)
    audio_path.unlink(missing_ok=True)
    return json.loads(cached.read_text(encoding="utf8"))


def export_clip(url, start, end, height, destination, language=None):
    """Fetch and validate the requested interval before publishing an MP4."""
    if not 0 <= start < end < math.inf:
        raise ValueError("Supply a positive, finite clip interval.")
    destination = Path(destination)
    if destination.suffix.lower() != ".mp4":
        raise ValueError("Choose an .mp4 destination.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        staging = Path(directory)
        output = staging / "clip.mp4"
        with yt_dlp.YoutubeDL(recording_options()) as dl:
            info = media_info(dl, video_id(url))
            if end > info["duration"]:
                raise ValueError("Clip ends after the source recording.")
            formats = info["formats"]
            if language and language != "und":
                formats = [f for f in formats if not f.get("language") or f["language"] == language]
            choices = format_options(dl, formats)
            if height not in [choice["height"] for choice in choices]:
                raise ValueError("Resolution unavailable. Choose a refreshed resolution.")
            ctx = {"formats": formats, "has_merged_format": any(f.get("vcodec") != "none" and
                   f.get("acodec") != "none" for f in formats), "incomplete_formats": False}
            selector = (f"bv[height={height}][protocol^=m3u8]+ba[protocol^=m3u8]/"
                        f"b[height={height}][protocol^=m3u8]/" + height_selector(height))
            selected = next(iter(dl.build_format_selector(selector)(ctx)))
            tracks = selected.get("requested_formats") or [selected]
            received = clip_media.render(dl, tracks, start, end, staging, output)
        video, audio, duration = probe(output)
        if (video["height"] != height or video["codec_name"] != "h264" or audio["codec_name"] != "aac"
                or abs(duration-(end-start)) > .12):
            raise ValueError("Export failed its resolution, codec or duration check.")
        output.replace(destination)
    return {"path": destination, "source_bytes": received, "duration": duration}
