#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# test_eleven_audio.py
# Purpose : Exam for eleven_audio.py, offline: the HTTP call is replaced by canned responses, so no
#           account, key or credits are used. Checks requests, saving, loops, plan-based licensing,
#           ASSET_LOG rows (checked before anything is spent), error mapping, and that the API key never
#           lands in any output. The redirect cases run the real HTTP call against stand-in servers on
#           127.0.0.1, still offline: the key must not follow a redirect off its https origin.
# Usage   : python tools/audio/wavesmith/test_eleven_audio.py
# Exit    : 0 all pass, 1 a case failed
# Authored: Written with Claude (Opus 5.5, claude-opus-5-5)
# ---------------------------------------------------------------------------
import contextlib
import http.server
import io
import json
import math
import os
import struct
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eleven_audio as ea  # noqa: E402
from wavfile import read_wav_channels  # noqa: E402

KEY = "sk_exam_DO_NOT_LEAK_1234"
LOG = """# Asset Log

| ID | Type | File(s) in repo | Source / URL | Author | License | Attribution text (if required) | AI-assisted? | Modified? | Date added | Notes |
|---|---|---|---|---|---|---|---|---|---|---|
| A-0001 | | | | | | | no | no | 2026-01-01 | |

## Rules
"""


def tone_pcm(seconds, rate, freq=220.0):
    """Stereo, interleaved L R, like the real API (the right channel slightly quieter)."""
    n = int(seconds * rate)
    frames = [int(12000 * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)]
    return struct.pack(f"<{2 * n}h", *(v for f in frames for v in (f, int(f * 0.8))))


class Fake:
    """Stands in for eleven_audio.http: records calls, answers from a script."""

    def __init__(self, tier="creator", status="active", audio=b"ID3fake-mp3", sub_status=200, gen_status=200,
                 gen_body=None, sub_body=b'{"detail": {"status": "missing_permissions"}}'):
        self.calls, self.sub_body = [], sub_body
        self.tier, self.status, self.audio = tier, status, audio
        self.sub_status, self.gen_status, self.gen_body = sub_status, gen_status, gen_body

    def __call__(self, method, url, key, body=None):
        self.calls.append((method, url, key, body))
        if url.endswith("/v1/user/subscription"):
            if self.sub_status != 200:
                return self.sub_status, {}, self.sub_body
            return 200, {}, json.dumps({"tier": self.tier, "status": self.status, "character_count": 100,
                                        "character_limit": 10000,
                                        "next_character_count_reset_unix": 1800000000}).encode()
        if self.gen_status != 200:
            return self.gen_status, {}, self.gen_body or b'{"detail": "nope"}'
        return 200, {"X-Trace-Id": "req_1", "character-cost": "42"}, self.audio


class ElevenAudioExam(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "ASSET_LOG.md").write_text(LOG, encoding="utf-8")
        self.real_http, self.real_key = ea.http, ea.get_key
        ea.get_key = lambda: KEY
        self.cwd = os.getcwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self.cwd)
        ea.http, ea.get_key = self.real_http, self.real_key
        self.tmp.cleanup()

    def run_tool(self, fake, *args):
        ea.http = fake
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ea.main([str(a) for a in args])
        return rc, out.getvalue() + err.getvalue()

    def everything_written(self):
        return "".join(p.read_text(encoding="utf-8", errors="replace") for p in self.root.rglob("*")
                       if p.is_file() and p.suffix in (".json", ".md", ".txt"))

    def test_sfx_request_and_mp3_saved_with_sidecar(self):
        fake = Fake()
        rc, out = self.run_tool(fake, "sfx", "--text", "door creaks", "--seconds", 2, "--out", "sfx/door.mp3")
        self.assertEqual(rc, 0, out)
        method, url, key, body = fake.calls[-1]
        self.assertEqual((method, key), ("POST", KEY))
        self.assertIn("/v1/sound-generation?output_format=mp3_44100_128", url)
        self.assertEqual(body, {"text": "door creaks", "model_id": ea.SFX_MODEL, "prompt_influence": 0.3,
                                "duration_seconds": 2.0})
        self.assertEqual((self.root / "sfx/door.mp3").read_bytes(), b"ID3fake-mp3")
        side = json.loads((self.root / "sfx/door.gen.json").read_text(encoding="utf-8"))
        self.assertEqual(side["request"]["text"], "door creaks")
        self.assertIn("commercial", side["license"])
        self.assertEqual(side["request_id"], "req_1")
        self.assertEqual(side["credits"], "42")
        self.assertIn("cost 42 credits", out)

    def test_music_wav_from_pcm_with_crossfade_loop(self):
        fake = Fake(audio=tone_pcm(6.0, 24000))
        rc, out = self.run_tool(fake, "music", "--prompt", "music box", "--seconds", 6, "--instrumental",
                                "--format", "pcm_24000", "--out", "m/night.wav", "--loop-crossfade", 1)
        self.assertEqual(rc, 0, out)
        body = fake.calls[-1][3]
        self.assertEqual(body["music_length_ms"], 6000)
        self.assertTrue(body["force_instrumental"])
        s, rate, loop, channels = read_wav_channels(self.root / "m/night.wav")
        self.assertEqual((rate, channels), (24000, 2), "stereo kept")
        frames = len(s) // 2
        self.assertAlmostEqual(frames / rate, 5.0, places=2, msg="crossfade shortens by its length")
        self.assertEqual(loop, (0, frames - 1), "loop points count frames, not samples")
        self.assertLess(abs(s[0] - s[-2]) + abs(s[1] - s[-1]), 0.1, "end must flow into the start, per channel")

    def test_pcm_length_is_right_and_mono_downmixes(self):
        # Met for real: reading the API's stereo PCM as mono doubled the length and garbled the sound
        rc, out = self.run_tool(Fake(audio=tone_pcm(1.0, 22050)), "sfx", "--text", "x", "--format", "pcm_22050",
                                "--out", "s.wav")
        self.assertEqual(rc, 0, out)
        s, rate, _, channels = read_wav_channels(self.root / "s.wav")
        self.assertAlmostEqual(len(s) / channels / rate, 1.0, places=2)
        rc, out = self.run_tool(Fake(audio=tone_pcm(1.0, 22050)), "sfx", "--text", "x", "--format", "pcm_22050",
                                "--out", "m.wav", "--mono")
        self.assertEqual(rc, 0, out)
        s, rate, _, channels = read_wav_channels(self.root / "m.wav")
        self.assertEqual(channels, 1)
        self.assertAlmostEqual(len(s) / rate, 1.0, places=2)

    def test_format_must_fit_the_file_before_spending(self):
        # Kimi's audit: pcm_garbage spent a request then failed; pcm into .mp3 wrote a WAV under an .mp3 name
        for out, fmt in (("a.wav", "pcm_garbage"), ("a.mp3", "pcm_44100"), ("a.wav", "mp3_44100_128"),
                         ("a.mp3", "mp3_fast")):
            fake = Fake()
            rc, text = self.run_tool(fake, "sfx", "--text", "x", "--format", fmt, "--out", out)
            self.assertEqual(rc, 2, (out, fmt))
            self.assertIn("does not fit", text)
            self.assertEqual(fake.calls, [], "nothing sent")
        rc, text = self.run_tool(Fake(), "sfx", "--text", "x", "--out", "a.ogg")
        self.assertEqual(rc, 2)

    def test_mp3_options_rejected_before_spending(self):
        fake = Fake()
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "a.mp3", "--mono")
        self.assertEqual(rc, 2)
        self.assertEqual(fake.calls, [], "nothing sent")

    def test_crossfade_needs_wav(self):
        fake = Fake()
        rc, out = self.run_tool(fake, "music", "--prompt", "x", "--out", "m.mp3", "--loop-crossfade", 1)
        self.assertEqual(rc, 2)
        self.assertIn(".wav", out)
        self.assertEqual(fake.calls, [], "nothing sent")

    def test_wav_out_needs_pcm_format(self):
        rc, out = self.run_tool(Fake(), "sfx", "--text", "x", "--format", "mp3_44100_128", "--out", "a.wav")
        self.assertEqual(rc, 2)
        self.assertIn("pcm_", out)

    def test_dry_run_sends_nothing_and_needs_no_key(self):
        ea.get_key = lambda: None
        fake = Fake()
        rc, out = self.run_tool(fake, "music", "--prompt", "calm", "--out", "a.mp3", "--dry-run")
        self.assertEqual(rc, 0, out)
        self.assertEqual(fake.calls, [])
        self.assertIn("/v1/music", out)
        self.assertFalse((self.root / "a.mp3").exists())

    def test_missing_key_explains_how_to_set_it(self):
        ea.get_key = lambda: None
        rc, out = self.run_tool(Fake(), "sfx", "--text", "x", "--out", "a.mp3")
        self.assertEqual(rc, 2)
        self.assertIn(ea.KEY_ENV, out)
        self.assertIn("Never put it in the project", out)

    def test_log_paid_plan_adds_row_and_evidence(self):
        rc, out = self.run_tool(Fake(), "sfx", "--text", "coin", "--out", "assets/sfx/coin.mp3", "--log")
        self.assertEqual(rc, 0, out)
        log = (self.root / "docs/ASSET_LOG.md").read_text(encoding="utf-8")
        self.assertIn("| A-0001 | sfx | `assets/sfx/coin.mp3` | ElevenLabs API (/v1/sound-generation) |", log)
        self.assertIn("pre-generated", log)
        self.assertNotIn("PLACEHOLDER", log)
        ev = (self.root / "docs/licenses/A-0001.txt").read_text(encoding="utf-8")
        self.assertIn("creator (active)", ev)
        self.assertIn("SHA-256", ev)

    def test_log_free_plan_is_placeholder_with_credit(self):
        rc, out = self.run_tool(Fake(tier="free", status="free"), "sfx", "--text", "coin", "--out", "assets/c.mp3",
                                "--log")
        self.assertEqual(rc, 0, out)
        log = (self.root / "docs/ASSET_LOG.md").read_text(encoding="utf-8")
        self.assertIn("PLACEHOLDER", log)
        self.assertIn(ea.FREE_ATTRIBUTION, log)
        self.assertIn("non-commercial", out)

    def test_log_with_unknown_plan_stops_before_spending(self):
        fake = Fake(sub_status=401)
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "assets/x.mp3", "--log")
        self.assertEqual(rc, 2)
        self.assertIn("--plan", out)
        self.assertFalse(any(c[0] == "POST" for c in fake.calls), "no credits spent")
        rc, out = self.run_tool(Fake(sub_status=401), "sfx", "--text", "x", "--out", "assets/x.mp3", "--log",
                                "--plan", "paid")
        self.assertEqual(rc, 0, out)

    def test_variants_make_one_request_each(self):
        fake = Fake()
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--variants", 3, "--out", "a/hit.mp3")
        self.assertEqual(rc, 0, out)
        self.assertEqual(sum(1 for c in fake.calls if c[0] == "POST"), 3)
        for i in (1, 2, 3):
            self.assertTrue((self.root / f"a/hit_{i}.mp3").is_file())

    def test_errors_map_to_exit_codes(self):
        cases = [(401, b'{"detail": {"status": "invalid_api_key"}}', 2, "rejected"),
                 (422, b'{"detail": [{"loc": ["body", "text"], "msg": "field required"}]}', 2, "body.text"),
                 (429, b'{"detail": {"message": "quota exceeded"}}', 2, "quota exceeded"),
                 (402, b'{"detail": {"message": "Music API is not available for free users."}}', 2,
                  "plan does not include"),
                 (500, b"oops", 1, "try again")]
        for status, body, code, text in cases:
            rc, out = self.run_tool(Fake(gen_status=status, gen_body=body), "sfx", "--text", "x", "--out", "a.mp3",
                                    "--overwrite")
            self.assertEqual(rc, code, status)
            self.assertIn(text, out)

    def test_existing_file_not_overwritten(self):
        (self.root / "a.mp3").write_bytes(b"keep")
        rc, out = self.run_tool(Fake(), "sfx", "--text", "x", "--out", "a.mp3")
        self.assertEqual(rc, 2)
        self.assertEqual((self.root / "a.mp3").read_bytes(), b"keep")

    def test_existing_record_not_overwritten(self):
        # #30: a .gen.json beside a new output was replaced silently
        (self.root / "b.gen.json").write_bytes(b"keep")
        fake = Fake()
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "b.mp3")
        self.assertEqual(rc, 2, out)
        self.assertIn("b.gen.json exists", out)
        self.assertEqual((self.root / "b.gen.json").read_bytes(), b"keep")
        self.assertFalse((self.root / "b.mp3").exists())
        self.assertEqual(fake.calls, [], "refused before spending")

    def test_check_reports_plan(self):
        rc, out = self.run_tool(Fake(tier="free", status="free"), "check")
        self.assertEqual(rc, 0, out)
        self.assertIn("plan free", out)
        self.assertIn("non-commercial", out)

    def test_check_tells_an_invalid_key_from_a_restricted_one(self):
        # #32: an invalid key printed "[ OK ] the key is set ... plan unknown"; a 401 also means a restricted key
        bad = b'{"detail": {"status": "invalid_api_key", "message": "Invalid API key"}}'
        rc, out = self.run_tool(Fake(sub_status=401, sub_body=bad), "check")
        self.assertEqual(rc, 2, out)
        self.assertIn("rejected (Invalid API key)", out)
        self.assertNotIn("[ OK ]", out)
        rc, out = self.run_tool(Fake(sub_status=401), "check")                  # missing_permissions
        self.assertEqual(rc, 0, out)
        self.assertIn("plan is unknown", out)
        fake = Fake(sub_status=401, sub_body=bad)
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "k.mp3", "--plan", "paid")
        self.assertEqual(rc, 2, out)
        self.assertFalse(any(c[0] == "POST" for c in fake.calls), "an invalid key stops before the paid call")

    def test_key_never_written_or_printed(self):
        rc, out = self.run_tool(Fake(), "sfx", "--text", "x", "--out", "assets/x.mp3", "--log", "--debug")
        self.assertEqual(rc, 0, out)
        self.assertNotIn(KEY, out)
        self.assertNotIn(KEY, self.everything_written())

    def test_log_problems_stop_before_spending(self):
        # Met in review: a missing ASSET_LOG was only noticed after the paid request
        (self.root / "docs" / "ASSET_LOG.md").unlink()
        fake = Fake()
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "assets/x.mp3", "--log", "--plan", "paid")
        self.assertEqual(rc, 2, out)
        self.assertIn("ASSET_LOG.md not found", out)
        self.assertEqual([c for c in fake.calls if c[0] == "POST"], [], "no credits spent")
        self.assertFalse((self.root / "assets/x.mp3").exists())
        (self.root / "docs" / "ASSET_LOG.md").write_text(LOG, encoding="utf-8")
        fake = Fake()
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "../outside.mp3", "--log", "--plan", "paid")
        self.assertEqual(rc, 2, out)
        self.assertIn("outside the project", out)
        self.assertEqual([c for c in fake.calls if c[0] == "POST"], [], "no credits spent")
        # A log with no table would reject the row only after the request
        (self.root / "docs" / "ASSET_LOG.md").write_text("# Asset Log\n", encoding="utf-8")
        fake = Fake()
        rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "assets/x.mp3", "--log", "--plan", "paid")
        self.assertEqual(rc, 2, out)
        self.assertIn("no table", out)
        self.assertEqual([c for c in fake.calls if c[0] == "POST"], [], "no credits spent")

    def test_a_redirect_to_another_port_does_not_carry_the_key(self):
        # The real http() against two stand-in servers on 127.0.0.1: the API answers 302 to the second one
        seen = {}

        class Elsewhere(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen["key"] = self.headers.get(ea.KEY_HEADER)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"audio")

            def log_message(self, *a):
                pass

        other = http.server.HTTPServer(("127.0.0.1", 0), Elsewhere)

        class Api(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen["api_key"] = self.headers.get(ea.KEY_HEADER)
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{other.server_port}/blob")
                self.end_headers()

            def log_message(self, *a):
                pass

        api = http.server.HTTPServer(("127.0.0.1", 0), Api)
        for srv in (other, api):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            status, _, data = self.real_http("GET", f"http://127.0.0.1:{api.server_port}/v1/x", KEY)
        finally:
            for srv in (api, other):
                srv.shutdown()
                srv.server_close()
        self.assertEqual((status, data), (200, b"audio"))
        self.assertEqual(seen.get("api_key"), KEY, "the API itself gets the key")
        self.assertIsNone(seen.get("key"), "the key must not follow a redirect to another port")

    def test_redirect_rule_keeps_the_key_on_its_https_origin_only(self):
        api = "https://api.elevenlabs.io/v1/music"
        for new, rule in (("https://api.elevenlabs.io/v1/other", "keep"), ("https://api.elevenlabs.io:443/x", "keep"),
                          ("https://api.elevenlabs.io:8443/x", "strip"), ("https://storage.example/x", "strip"),
                          ("http://api.elevenlabs.io/v1/other", "refuse"), ("ftp://api.elevenlabs.io/x", "refuse")):
            self.assertEqual(ea.redirect_rule(api, new), rule, new)
        req = urllib.request.Request(api, headers={ea.KEY_HEADER: KEY})
        with self.assertRaises(ea.ServiceError):
            ea.KeepKeyOnHost().redirect_request(req, io.BytesIO(), 302, "Found", {}, "http://api.elevenlabs.io/x")
        new = ea.KeepKeyOnHost().redirect_request(req, io.BytesIO(), 302, "Found", {}, "https://storage.example/x")
        self.assertNotIn(ea.KEY_HEADER, {h.lower() for h, _ in new.header_items()})

    def test_out_of_range_lengths_are_usage_errors(self):
        for args in (("sfx", "--text", "x", "--seconds", 31, "--out", "a.mp3"),
                     ("music", "--prompt", "x", "--seconds", 2, "--out", "a.mp3")):
            rc, _ = self.run_tool(Fake(), *args)
            self.assertEqual(rc, 2, args)


# ---- review fixes (#234-#237) ---------------------------------------------------------------------------------
class Opener:
    """Stands in for eleven_audio.OPENER: raises, or answers with a body, for the real http()."""

    def __init__(self, exc=None, body=b""):
        self.exc, self.body = exc, body

    def open(self, req, timeout=None):
        if self.exc is not None:
            raise self.exc
        body = self.body

        class Resp:
            status, headers = 200, {}

            def read(self, n=-1):
                return body if n < 0 else body[:n]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return Resp()


class ReviewFixesExam(unittest.TestCase):
    run_tool = ElevenAudioExam.run_tool

    def setUp(self):
        ElevenAudioExam.setUp(self)
        self.real_opener, self.real_max = ea.OPENER, getattr(ea, "MAX_AUDIO_BYTES", None)

    def tearDown(self):
        ea.OPENER, ea.MAX_AUDIO_BYTES = self.real_opener, self.real_max
        ElevenAudioExam.tearDown(self)

    def posts(self, fake):
        return [c for c in fake.calls if c[0] == "POST"]

    def test_a_bad_loop_fade_is_refused_before_paying(self):
        """#235: --loop-crossfade was checked only after the paid request; the audio was then thrown away."""
        for fade in ("2", "-1", "0"):
            fake = Fake(audio=tone_pcm(3.0, 24000))
            rc, out = self.run_tool(fake, "music", "--prompt", "x", "--seconds", 3, "--format", "pcm_24000",
                                    "--out", f"m/a{fade}.wav", "--loop-crossfade", fade)
            self.assertEqual(rc, 2, out)
            self.assertEqual(self.posts(fake), [], f"fade {fade}: no credits spent")

    def test_a_fade_the_answer_cannot_hold_keeps_the_audio(self):
        """#235: with no --seconds the length is known only after paying; the audio is now kept, unlooped."""
        fake = Fake(audio=tone_pcm(2.0, 24000))
        rc, out = self.run_tool(fake, "music", "--prompt", "x", "--format", "pcm_24000", "--out", "m/b.wav",
                                "--loop-crossfade", 1.5)
        self.assertEqual(rc, 0, out)
        self.assertIn("without a loop", out)
        self.assertTrue((self.root / "m/b.wav").is_file())

    def test_empty_or_non_audio_answers_are_refused(self):
        """#235: a 200 with no body, JSON or HTML was saved as the MP3 and reported [ OK ]."""
        class Typed(Fake):
            def __init__(self, audio, ctype=""):
                super().__init__(audio=audio)
                self.ctype = ctype

            def __call__(self, method, url, key, body=None):
                st, h, data = super().__call__(method, url, key, body)
                return st, (dict(h, **{"Content-Type": self.ctype}) if method == "POST" and self.ctype else h), data
        for n, fake in enumerate([Typed(b""), Typed(b'{"detail": "busy"}', "application/json"), Typed(b"<html>x")]):
            rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", f"e/{n}.mp3", "--log", "--plan", "paid")
            self.assertEqual(rc, 1, out)
            self.assertFalse((self.root / f"e/{n}.mp3").exists(), out)
            self.assertNotIn("e/", (self.root / "docs" / "ASSET_LOG.md").read_text(encoding="utf-8"))

    def test_an_unknown_plan_is_not_a_commercial_licence(self):
        """#236: a subscription answer without a tier, or with a tier the tool does not know, logged 'paid'."""
        for tier in (None, "mystery_tier"):
            fake = Fake(tier=tier)
            rc, out = self.run_tool(fake, "sfx", "--text", "x", "--out", "u/x.mp3", "--log")
            self.assertEqual(rc, 2, out)
            self.assertIn("--plan", out)
            self.assertEqual(self.posts(fake), [], "stopped before paying")
        rc, out = self.run_tool(Fake(tier=None), "sfx", "--text", "x", "--out", "u/y.mp3")
        self.assertEqual(rc, 0, out)
        side = json.loads((self.root / "u/y.gen.json").read_text(encoding="utf-8"))
        self.assertIn("unknown", side["license"])

    def test_variants_saved_before_a_failure_are_logged(self):
        """#235: a failure on variant 2 left variant 1 saved and paid for, but never logged."""
        class SecondFails(Fake):
            def __call__(self, method, url, key, body=None):
                if method == "POST" and len(self.posts()) == 1:
                    self.calls.append((method, url, key, body))
                    return 500, {}, b"oops"
                return super().__call__(method, url, key, body)

            def posts(self):
                return [c for c in self.calls if c[0] == "POST"]
        rc, out = self.run_tool(SecondFails(), "sfx", "--text", "x", "--variants", 3, "--out", "v/hit.mp3", "--log")
        self.assertEqual(rc, 1, out)
        log = (self.root / "docs" / "ASSET_LOG.md").read_text(encoding="utf-8")
        self.assertIn("v/hit_1.mp3", log)
        self.assertNotIn("v/hit_2.mp3", log)
        self.assertIn("1 of 3 saved and logged", out)

    def test_a_dropped_paid_request_says_it_may_be_charged(self):
        """#234: a timeout after the POST read "could not reach"; IncompleteRead was an unexpected failure."""
        import http.client
        import socket
        for exc in (http.client.IncompleteRead(b"ID3"), socket.timeout("timed out")):
            ea.OPENER = Opener(exc=exc)
            rc, out = self.run_tool(self.real_http, "sfx", "--text", "x", "--out", "d/x.mp3", "--plan", "paid")
            self.assertEqual(rc, 1, out)
            self.assertIn("may have made it", out)
            self.assertNotIn("unexpected", out)

    def test_an_oversized_answer_is_refused(self):
        """#235: the answer was read without a bound."""
        ea.MAX_AUDIO_BYTES = 10
        ea.OPENER = Opener(body=b"ID3" + b"x" * 50)
        rc, out = self.run_tool(self.real_http, "sfx", "--text", "x", "--out", "o/x.mp3", "--plan", "paid")
        self.assertEqual(rc, 1, out)
        self.assertIn("more than", out)
        self.assertFalse((self.root / "o/x.mp3").exists())

    def test_a_key_echoed_by_the_server_is_not_printed(self):
        """#237: the server's error text went into the message as it was."""
        body = json.dumps({"detail": {"message": f"invalid key {KEY}"}}).encode()
        rc, out = self.run_tool(Fake(gen_status=422, gen_body=body), "sfx", "--text", "x", "--out", "k/x.mp3")
        self.assertEqual(rc, 2, out)
        self.assertNotIn(KEY, out)
        self.assertIn("<key>", out)


def serve_body(promised=100000, sent=1000):
    """A local server that promises `promised` bytes, sends `sent` and drops the connection (#319)."""
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def _go(self):
            self.send_response(200)
            self.send_header("Content-Length", str(promised))
            self.end_headers()
            self.wfile.write(b"x" * sent)
            self.wfile.flush()
            self.close_connection = True
        do_GET = do_POST = _go

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/x"


REAL_HTTP = ea.http     # the module's own request function, before any exam replaces it


class ShortBodyExam(unittest.TestCase):
    """#319: an answer that ends before its Content-Length is refused; a POST says the credits may be gone."""

    def test_a_cut_off_answer_is_refused(self):
        srv, url = serve_body(100000, 1000)
        self.addCleanup(srv.shutdown)
        with self.assertRaises(ea.ToolError) as ctx:
            REAL_HTTP("GET", url, "key")
        self.assertIn("1000 of 100000", str(ctx.exception))
        with self.assertRaises(ea.ServiceError) as ctx:
            REAL_HTTP("POST", url, "key", {})
        self.assertIn("credits", str(ctx.exception))

    def test_a_complete_answer_still_works(self):
        srv, url = serve_body(1000, 1000)
        self.addCleanup(srv.shutdown)
        status, _, data = REAL_HTTP("GET", url, "key")
        self.assertEqual((status, len(data)), (200, 1000))


if __name__ == "__main__":
    unittest.main(verbosity=1)
