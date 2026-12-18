# Clipo 2.0 foundation

Install Python 3.10+, Node 24, FFmpeg and ffprobe. Run
`python -m pip install -r requirements.txt` and `npm install` from this folder.

Run `python -B -m unittest -v` and `npm run eval:smoke`. The eval uses synthetic
input and the echo provider, so it requires no model credentials.

Import `youtube_tools` and call:

- `inspect(url)` for duration, languages and supported resolutions.
- `get_transcript(url, folder, work, language=None)` for cached captions or
  an audio-only Whisper transcript. Dedicate the cache folder to one source
  and requested language.
- `export_clip(url, start, end, height, destination, language=None)` for a
  verified MP4. Supply timestamps in seconds and a fresh destination to
  retain any previous export.

On this machine, pass `C:/Clippo/work` as the Whisper runtime directory.
A separate runtime directory can instead contain
`whisper/Release/whisper-cli.exe` and `ggml-small-q5_1.bin`, or
`whisper-gpu/Release/whisper-cli.exe` and `turbo.bin`.
Optional `vad.bin` enables voice activity detection.
