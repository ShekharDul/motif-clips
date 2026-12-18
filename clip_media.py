"""Acquire only the source interval required for an MP4 export."""
import math
import re
import shutil
import subprocess
from urllib.parse import urljoin

from yt_dlp.networking import Request


def get_segment(dl, url, headers, dest):
    with dl.urlopen(Request(url, headers=headers)) as response, dest.open("wb") as output:
        shutil.copyfileobj(response, output)
    return dest.stat().st_size


def hls_window(dl, track, start, end, directory):
    """Materialize only intersecting VOD segments, plus one for decoder preroll."""
    headers = track.get("http_headers", {})
    with dl.urlopen(Request(track["url"], headers=headers)) as response:
        base = response.url
        manifest = response.read()
    lines = manifest.decode("utf-8-sig").splitlines()
    if ("#EXT-X-ENDLIST" not in lines or "#EXT-X-DISCONTINUITY" in lines or
            any(line.startswith(("#EXT-X-KEY:", "#EXT-X-BYTERANGE:", "#EXT-X-STREAM-INF:")) for line in lines)):
        raise ValueError("This source does not expose a supported seekable VOD playlist.")
    segments = []
    clock = 0.0
    length = init = None
    for line in lines:
        if line.startswith("#EXT-X-MAP:"):
            match = re.search(r'URI="([^"]+)"', line)
            if not match or "BYTERANGE=" in line:
                raise ValueError("Unsupported initialization segment.")
            init = urljoin(base, match[1])
        elif line.startswith("#EXTINF:"):
            length = float(line[8:].split(",")[0])
            if not math.isfinite(length) or length <= 0:
                raise ValueError("Invalid source segment duration.")
        elif line and not line.startswith("#") and length is not None:
            segments.append((clock, length, urljoin(base, line), init))
            clock += length
            length = None
            if clock >= end:
                break
    first = next((i for i, (pos, size, *_) in enumerate(segments) if pos + size > start), None)
    if first is None or clock + .05 < end:
        raise ValueError("The requested interval is outside the source playlist.")
    window = segments[max(0, first-1):]
    directory.mkdir()
    out = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{math.ceil(max(s[1] for s in window))}"]
    received = len(manifest)
    previous = None
    for i, (_, duration, url, init) in enumerate(window):
        if init and init != previous:
            name = f"init{i}.mp4"
            received += get_segment(dl, init, headers, directory / name)
            out.append(f'#EXT-X-MAP:URI="{name}"')
        previous = init
        name = f"part{i}." + ("m4s" if init else "ts")
        received += get_segment(dl, url, headers, directory / name)
        out.extend([f"#EXTINF:{duration:.9f},", name])
    playlist = directory / "window.m3u8"
    playlist.write_text("\n".join([*out, "#EXT-X-ENDLIST", ""]), encoding="utf8")
    return playlist, start-window[0][0], received


def render(dl, tracks, start, end, directory, output):
    cmd = ["ffmpeg", "-nostdin", "-nostats", "-v", "verbose", "-y"]
    received = 0
    direct = False
    for i, track in enumerate(tracks):
        protocol = track.get("protocol", "")
        if protocol.startswith("m3u8"):
            path, offset, count = hls_window(dl, track, start, end, directory / str(i))
            received += count
        elif protocol == "https" and track.get("ext") in ("mp4", "m4a", "webm"):
            headers = track.get("http_headers", {})
            with dl.urlopen(Request(track["url"], headers={**headers, "Range": "bytes=0-0"})) as response:
                if response.status != 206 or not response.headers.get("Content-Range", "").startswith("bytes 0-0/"):
                    raise ValueError("This track does not support byte-range downloads.")
            cmd.extend(["-rw_timeout", "20000000", "-seekable", "1", "-headers",
                        "".join(f"{k}: {v}\r\n" for k, v in headers.items())])
            path, offset, direct = track["url"], start, True
        else:
            raise ValueError("This track does not support verified range downloads.")
        # Seeking to zero can discard the opening GOP on timestamped MPEG-TS inputs.
        if offset > 0:
            cmd.extend(["-ss", str(offset)])
        cmd.extend(["-i", str(path)])
    cmd.extend(["-map", "0:v:0", "-map", f"{len(tracks)-1}:a:0", "-t", str(end-start),
                "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-movflags", "+faststart", str(output)])
    run = subprocess.run(cmd, stderr=subprocess.PIPE, timeout=max(120, int(4*(end-start))))
    if run.returncode:
        raise ValueError("FFmpeg could not seek and encode the selected interval.")
    return None if direct else received
