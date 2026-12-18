import json
import math
from urllib.parse import parse_qs, urlsplit

from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import RequestError


def tracks(info):
    result = {}
    for field, label in (("subtitles", "YouTube captions"), ("automatic_captions", "YouTube automatic captions")):
        for code, formats in info.get(field, {}).items():
            for item in formats:
                if item.get("ext") != "json3" or not item.get("url"):
                    continue
                query = parse_qs(urlsplit(item["url"]).query)
                if "tlang" in query or code == "live_chat":
                    continue
                lang = code.removesuffix("-orig")
                options = result.setdefault(lang, [])
                if all(source != label for source, _ in options):
                    options.append((label, item["url"]))
    return result


def normalize(events, duration):
    cues = []
    previous = None
    for event in events:
        original = "".join(s.get("utf8", "") for s in event.get("segs", [])).split()
        words = original
        if not words:
            continue
        start = event.get("tStartMs", 0)/1000
        length = event.get("dDurationMs", 0)/1000
        if not math.isfinite(start) or not math.isfinite(length):
            continue
        end = min(duration, start + length)
        if not 0 <= start < end:
            continue
        if previous and start < previous[1] and event.get("wWinId") == previous[2]:
            if start < previous[0]:
                raise ValueError("Unordered captions.")
            prior = previous[3]
            if not event.get("aAppend") and words[:len(prior)] == prior:
                words = words[len(prior):]
                if not words:
                    cues[-1]["end"] = max(cues[-1]["end"], end)
                    previous = (start, max(previous[1], end), previous[2], original)
                    continue
            if cues[-1]["start"] == start:
                cues[-1]["text"] += " " + " ".join(words)
                cues[-1]["end"] = max(end, cues[-1]["end"])
                previous = (start, cues[-1]["end"], previous[2], original)
                continue
            cues[-1]["end"] = min(cues[-1]["end"], start)
        previous = (start, end, event.get("wWinId"), original)
        cues.append(dict(start=start, end=end, text=" ".join(words)))
    margin = min(duration*.35, max(60, duration*.2))
    if (not cues or cues[0]["start"] > margin or cues[-1]["end"] < duration-margin
            or any(a["start"] > b["start"] or b["start"]-a["end"] > max(60, duration*.25)
                   for a, b in zip(cues, cues[1:]))):
        raise ValueError("Incomplete captions.")
    return cues


def retrieve(dl, info, language):
    options = tracks(info)
    base = language.split("-")[0]
    for code in dict.fromkeys([language, base]):
        for label, url in options.get(code, []):
            try:
                with dl.urlopen(Request(url, headers=info.get("http_headers", {}))) as response:
                    cues = normalize(json.load(response)["events"], info["duration"])
                return dict(language=code, source=label, sentences=cues)
            except (OSError, ValueError, KeyError, TypeError, RequestError):
                continue
    return None
