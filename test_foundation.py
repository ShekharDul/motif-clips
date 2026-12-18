import unittest

import captions
import youtube_tools


class FoundationTests(unittest.TestCase):
    def test_rolling_snapshot_and_repeated_spoken_words(self):
        def event(start, end, words):
            return dict(tStartMs=start, dDurationMs=end-start, wWinId=1, segs=[dict(utf8=words)])
        cues = captions.normalize([event(0, 1500, "One"), event(1000, 2200, "One two"),
                                   event(2200, 3000, "two")], 3)
        self.assertEqual([c["text"] for c in cues], ["One", "two", "two"])
        self.assertEqual([c["end"] for c in cues], [1, 2.2, 3])
        with self.assertRaises(ValueError):
            captions.normalize([event(0, 1000, "Intro")], 3600)

    def test_original_caption_priority(self):
        def item(url):
            return [dict(ext="json3", url=url)]
        options = captions.tracks(dict(subtitles={"hi": item("https://example.invalid/manual")},
            automatic_captions={"hi-orig": item("https://example.invalid/auto"),
                                "en": item("https://example.invalid/auto?tlang=en")}))
        self.assertEqual(list(options), ["hi"])
        self.assertEqual([label for label, url in options["hi"]],
                         ["YouTube captions", "YouTube automatic captions"])

    def test_size_matches_selected_tracks(self):
        def track(key, height, video, audio, size):
            return dict(format_id=key, format=key, height=height, vcodec=video, acodec=audio,
                        filesize=size, url="https://example.invalid/"+key, protocol="https", ext="mp4")
        formats = [track("a", None, "none", "aac", 7), track("sd", 480, "h264", "none", None),
                   track("hd", 720, "h264", "none", 20), track("full", 1080, "h264", "aac", 60),
                   track("uhd", 2160, "h264", "none", 100)]
        with youtube_tools.yt_dlp.YoutubeDL(youtube_tools.recording_options()) as dl:
            self.assertEqual(youtube_tools.format_options(dl, formats), [
                dict(height=1080, bytes=60), dict(height=720, bytes=27), dict(height=480, bytes=None)])
