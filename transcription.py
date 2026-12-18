import json
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path


def sentences(raw, duration):
    """Group timed speech at punctuation or a pause, retaining Whisper's audio clock."""
    cues = []
    fragments = []
    start = end = 0.0

    def flush():
        text = "".join(fragments).strip()
        if text and end > start:
            cues.append({"start": start, "end": end, "text": text})
        fragments.clear()

    for segment in raw["transcription"]:
        text = segment["text"].strip()
        if not text or re.fullmatch(r"\[[^\]]+\]|\([^)]*\)", text):
            continue
        # Offsets for punctuation inside a segment come from Whisper's token alignment.
        timed = [t for t in segment.get("tokens", [])
                 if not t["text"].startswith("[_") and t.get("offsets", {}).get("from", -1) >= 0]
        limits = segment["offsets"]
        # Some VAD builds return token offsets on the silence-compressed clock
        # while segment offsets already refer to the source recording.
        if ("".join(t["text"] for t in timed).strip() != text or
                any(t["offsets"]["from"] < limits["from"] or t["offsets"]["to"] > limits["to"]
                    for t in timed)):
            flush()
            left = max(cues[-1]["end"] if cues else 0, limits["from"] / 1000)
            right = min(duration, limits["to"] / 1000)
            if right > left:
                cues.append(dict(start=left, end=right, text=text))
            continue
        for token in timed:
            value = token["text"]
            left = min(duration, max(0, token["offsets"]["from"] / 1000))
            right = min(duration, max(left, token["offsets"]["to"] / 1000))
            if fragments and (left - end > 0.8 or (left - start >= 12 and value.startswith(" "))):
                flush()
            if not fragments:
                start = max(left, cues[-1]["end"] if cues else 0)
                end = start
            fragments.append(value)
            end = max(end, right)
            if re.search(r'[.!?।॥。！？][”"’)]*\s*$', value):
                flush()
    flush()
    return {"language": raw["result"]["language"], "sentences": cues}


def publish(raw_file, folder, duration):
    raw = json.loads(raw_file.read_text(encoding="utf-8", errors="replace"))
    result = sentences(raw, duration)
    temp = folder / "transcript.tmp"
    temp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    temp.replace(folder / "transcript.json")
    return len(result["sentences"])


def whisper_runtime(work):
    cli = work / "whisper/Release/whisper-cli.exe"
    model = work / "ggml-small-q5_1.bin"
    gpu = work / "whisper-gpu/Release/whisper-cli.exe"
    if gpu.is_file() and (work / "turbo.bin").is_file():
        cli, model = gpu, work / "turbo.bin"
    if not cli.is_file() or not model.is_file():
        raise FileNotFoundError("Install the project Whisper executable and model to transcribe audio.")
    return cli, model


def transcribe(folder, work, update, source=None):
    vad = ["--vad", "--vad-model", str(work / "vad.bin")] if (work / "vad.bin").is_file() else []
    try:
        cli, model = whisper_runtime(work)
        update(folder, transcript_status="Preparing audio", transcript_error="")
        with tempfile.TemporaryDirectory(dir=work) as temp:
            wav = Path(temp) / "audio.wav"
            prefix = Path(temp) / "recognized"
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(source or folder / "preview.mp4"),
                            "-map", "0:a:0", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
                           check=True)
            update(folder, transcript_status="Transcribing")
            subprocess.run([str(cli), "-m", str(model), "-f", str(wav), "-l", "auto", "-t",
                            str(min(4, os.cpu_count() or 1)), "-bs", "1", "-bo", "1", "-nf",
                            "-mc", "0", *vad, "-ml", "100", "-sow",
                            "-ojf", "-of", str(prefix)], check=True, cwd=cli.parent,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           stdout=subprocess.DEVNULL, timeout=6 * 3600)
            with wave.open(str(wav), "rb") as audio:
                duration = audio.getnframes() / audio.getframerate()
            publish(prefix.with_suffix(".json"), folder, duration)
        update(folder, transcript_status="Ready")
    except Exception as exc:
        if source is not None:
            raise
        update(folder, transcript_status="Failed", transcript_error=str(exc)[:700])
