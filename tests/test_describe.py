"""Offline tests of describe.py: made-up pictures and fake services only.
Run from the main folder: python3 -B -m unittest discover -s tests -v"""
import base64
import importlib.util
import io
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BASE = {"VISION_URL": "http://127.0.0.1:9/v1", "VISION_MODEL": "test-model", "CAMERA_HORIZONS": "driveway:0.1",
        "PATH": os.environ.get("PATH", "")}


def load(**settings):
    with mock.patch.dict(os.environ, {**BASE, **settings}, clear=True):
        spec = importlib.util.spec_from_file_location("describe_under_test", ROOT / "describe.py")
        d = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(d)
    d.log = lambda **k: None
    return d


b = load()


def jpg(w=2560, h=1440, color=(90, 90, 90)):
    buf = io.BytesIO(); Image.new("RGB", (w, h), color).save(buf, "JPEG"); return buf.getvalue()


def size(encoded):
    return Image.open(io.BytesIO(base64.b64decode(encoded))).size


def answers(*texts):
    return [{"choices": [{"message": {"content": t}}]} for t in texts]


def sent(call):
    """(prompt, pictures) of one question to the model."""
    content = call[0][1]["messages"][0]["content"]
    return content[0]["text"], [c["image_url"]["url"].split(",")[1] for c in content[1:]]


DATA = {"box": [0.4, 0.4, 0.1, 0.4], "snapshot_frame_time": 100.0, "path_data": [[[0.45, 0.8], 100.0], [[0.65, 0.8], 102.0]]}


class Clock:
    """Fake time shared by threads: sleeping moves it forward, never back."""
    def __init__(self, t=1000.0): self.start, self.t, self.lock, self.local = t, t, threading.Lock(), threading.local()
    def now(self): return self.t if threading.current_thread() is threading.main_thread() else getattr(self.local, "t", self.start)
    def sleep(self, s):
        self.local.t = self.now() + s
        with self.lock: self.t = max(self.t, self.local.t)


class Box(unittest.TestCase):
    def test_follows_the_path(self):
        x, y, w, h = b.person_box(DATA, 101.0, "porch")
        self.assertAlmostEqual(x + w / 2, 0.55); self.assertAlmostEqual(y + h, 0.8); self.assertAlmostEqual(h, 0.4)

    def test_clamps_at_both_ends(self):
        self.assertAlmostEqual(b.person_box(DATA, 50, "porch")[0], 0.4); self.assertAlmostEqual(b.person_box(DATA, 500, "porch")[0], 0.6)

    def test_scales_with_distance_only_where_the_horizon_is_set(self):
        d = dict(DATA, path_data=[[[0.45, 0.4], 90.0]])
        near, far = b.person_box(d, 100, "driveway"), b.person_box(d, 90, "driveway")
        self.assertAlmostEqual(near[3], 0.4); self.assertLess(far[3], 0.2); self.assertGreaterEqual(far[3], 0.4 * 0.3 - 1e-9)
        self.assertAlmostEqual(b.person_box(d, 90, "porch")[3], 0.4)

    def test_cut_off_box_is_not_scaled(self):
        d = {"box": [0.4, 0.0, 0.1, 0.9], "snapshot_frame_time": 100, "path_data": [[[0.4, 0.4], 90]]}
        self.assertAlmostEqual(b.person_box(d, 90, "driveway")[3], 0.9)

    def test_bad_values(self):
        for box in (None, [], [1, 2, 3], ["a", 0, 1, 1], [0, 0, 0, 1], [0, 0, float("nan"), 1], [True, 0, 1, 1]):
            self.assertIsNone(b.person_box(dict(DATA, box=box), 100, "x"), box)
        d = dict(DATA, path_data=[None, 5, [], [[1], 2], [["a", 1], 2], [[0.45, 0.8], None], [[0.65, 0.8], 102.0]])
        self.assertAlmostEqual(b.person_box(d, 101.0, "x")[0], 0.5); self.assertIsNone(b.person_box({"box": DATA["box"]}, 100, "x"))

    def test_crop_stays_inside(self):
        for box in ([-0.1, 0.5, 0.2, 0.4], [0.95, 0.9, 0.2, 0.4], [0, 0, 1, 1], [0.5, 0.5, 0.01, 0.01]):
            w, h = b.crop(jpg(), box, 1.5).size
            self.assertLessEqual(abs(w - h), 1); self.assertGreater(w, 10); self.assertLessEqual(w, 1440)


class Collect(unittest.TestCase):
    def setUp(self):
        b.CLAIMED.clear(); self.clock = Clock(); self.private = [set(), set()]; self.bad = self.calls = 0
        self.event = {"id": "999.5-abc", "camera": "driveway", "start_time": 999.5, "end_time": None,
                      "data": dict(DATA, snapshot_frame_time=1001, path_data=[[[0.45, 0.8], 1001], [[0.6, 0.8], 1005]])}
        self.live = [self.event]

    def run_it(self, d=b):
        def frame(camera):
            self.calls += 1; n = self.calls; self.clock.sleep(1.3)
            if n <= self.bad: raise OSError("no picture")
            return jpg()
        def fetch(url, timeout=2, limit=0):
            if "in_progress" in url: return json.dumps(self.live).encode()
            if "/api/events/" in url:
                if self.event is None: raise OSError("gone")
                return json.dumps(self.event).encode()
            raise AssertionError(url)
        with mock.patch.object(d, "sharp_frame", frame), mock.patch.object(d, "fetch", fetch), \
             mock.patch.object(d, "private_cameras", lambda: self.private.pop(0)):
            out, self.look = d.collect_sharp(self.clock.now, self.clock.sleep); return out

    def test_three_sharp_pictures(self):
        out = self.run_it(); self.assertEqual([size(x) for x in out], [(448, 448)] * 3); self.assertLessEqual(self.clock.t, 1006.01)

    def test_the_picture_count_is_a_setting(self): self.assertEqual(len(self.run_it(load(PICTURE_COUNT="2"))), 2)
    def test_one_failed(self): self.bad = 1; self.assertEqual(len(self.run_it()), 2)
    def test_all_failed(self): self.bad = 3; self.assertIsNone(self.run_it())

    def test_only_a_small_person_gets_the_check(self):
        self.run_it(); self.assertIsNone(self.look)
        for d, want in ((b, [(336, 336)]), (load(PERSON_CHECK="0"), None)):
            self.setUp(); self.event["data"]["box"] = [0.4, 0.7, 0.03, 0.1]
            self.assertEqual(len(self.run_it(d)), 3); self.assertEqual(self.look and [size(x) for x in self.look], want)

    def test_short_small_event_still_gets_the_check(self):
        self.event["data"]["box"] = [0.4, 0.7, 0.03, 0.1]; self.event["end_time"] = 1000.9
        self.assertIsNone(self.run_it()); self.assertEqual(self.look, [])

    def test_pictures_after_the_end_are_dropped(self): self.event["end_time"] = 1002.5; self.assertEqual(len(self.run_it()), 1)
    def test_very_short_event(self): self.event["end_time"] = 1000.9; self.assertIsNone(self.run_it())

    def test_private_or_unsure(self):
        for states in ([None], [{"driveway"}], [set(), None], [set(), {"driveway"}]):
            b.CLAIMED.clear(); self.private = list(states); self.assertIsNone(self.run_it(), states)

    def test_private_before_the_start_takes_no_picture(self): self.private = [{"driveway"}]; self.run_it(); self.assertEqual(self.calls, 0)

    def test_two_events_is_unsure(self):
        self.live = [self.event, dict(self.event, id="999.6-abd")]; self.assertIsNone(self.run_it()); self.assertEqual(self.calls, 0)

    def test_event_lookup_fails(self):
        self.event = None
        with self.assertRaises(OSError): self.run_it()   # the service catches this and uses Frigate's pictures

    def test_bad_box(self): self.event["data"]["box"] = "x"; self.assertIsNone(self.run_it())

    def test_really_slow_pictures_never_pass_the_limit(self):
        def slow(camera): time.sleep(1.0); return jpg()
        with mock.patch.object(b, "sharp_frame", slow), mock.patch.object(b, "MAX_COLLECT", 1.2), mock.patch.object(b, "CAPTURE_AT", (0, .1, .2)):
            t = time.monotonic(); b.take_pictures("x", time.time(), time.time, time.sleep); self.assertLess(time.monotonic() - t, 0.9)

    def test_who_is_private(self):
        config, feed = {"cameras": {"driveway": {"enabled": True}, "porch": {"enabled": False}}}, {"paused_until": 0, "muted": [], "privacy": ["driveway"]}
        def answer(d, down=""):
            def fetch(url, **k):
                if down and down in url: raise OSError("down")
                return json.dumps(feed if "feed" in url else config).encode()
            with mock.patch.object(d, "fetch", fetch): return d.private_cameras()
        with_feed = load(ALERT_CONTROL_URL="http://feed.invalid/x")
        self.assertEqual(answer(b), {"porch"}); self.assertIsNone(answer(b, "config"))
        self.assertEqual(answer(with_feed), {"driveway", "porch"}); self.assertIsNone(answer(with_feed, "feed")); self.assertIsNone(answer(with_feed, "config"))

    def test_other_stream_name(self):
        d = load(GO2RTC_STREAMS="porch:porch main")
        with mock.patch.object(d, "fetch") as fetch: d.sharp_frame("porch"); d.sharp_frame("driveway")
        self.assertEqual([c[0][0].split("src=")[1] for c in fetch.call_args_list], ["porch%20main", "driveway"])


class Describe(unittest.TestCase):
    F = base64.b64encode(jpg(150, 150)).decode()

    def say(self, *a, texts=(), errors=None, d=b):
        with mock.patch.object(d, "post", side_effect=errors or answers(*texts)) as post: self.post = post; out = d.describe(*a)
        return out["choices"][0]["message"]["content"]

    def test_which_pictures_are_sent(self):
        for sharp, want in ((["s1", "s2", "s3"], ["f1", "s1", "s2", "s3"]), (None, ["f1", "f2"])):
            self.assertEqual(self.say(["f1", "f2"], sharp, texts=[" A person walks,  carrying nothing. "]), "A person walks.")
            self.assertEqual(sent(self.post.call_args), (b.SHARP_PROMPT, want))

    def test_nobody_in_the_sharp_pictures_asks_again(self):
        self.assertEqual(self.say(["f1", "f2"], ["s1"], texts=["A black car is parked.", "A person walks past a car."]), "A person walks past a car.")
        self.assertEqual(sent(self.post.call_args)[1], ["f1", "f2"])

    def test_nobody_twice_is_said_honestly(self):
        self.assertEqual(self.say(["f1"], ["s1"], texts=["A car.", "No person is visible."]), b.UNCLEAR); self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.say(["f1"], texts=["A car."]), b.UNCLEAR)

    def test_no_to_every_picture_changes_the_words(self):
        self.assertEqual(self.say([self.F, self.F], ["s1"], ["look"], texts=["No", "no."]), b.UNCLEAR)
        self.assertTrue(all(c[0][3] == b.LOOK_TIMEOUT for c in self.post.call_args_list))

    def test_any_yes_or_doubt_gives_the_normal_text(self):
        for first in (["yes"], ["No", "Yes."], ["no", "unclear"], ["Not sure"]):
            self.assertEqual(self.say([self.F], ["s1"], ["look"], texts=[*first, "A person walks."]), "A person walks.", first)

    def test_failing_check_gives_the_normal_text(self):
        self.assertEqual(self.say([self.F], ["s1"], ["look"], errors=[TimeoutError()] + answers("A person walks.")), "A person walks.")

    def test_short_event_checks_both_of_frigates_pictures(self):
        self.say([self.F, self.F], None, [], texts=["No", "No"]); self.assertEqual(self.post.call_count, 2)
        self.assertEqual(size(sent(self.post.call_args)[1][0]), (336, 336))

    def test_model_failing_means_no_text(self):
        with self.assertRaises(OSError): self.say(["f1"], errors=[OSError()])
        with self.assertRaises(ValueError): self.say(["f1"], texts=["No carried object is clearly visible."])

    def test_model_settings(self):
        d = load(VISION_MODEL="other", VISION_KEY="k", VISION_TIMEOUT_SECONDS="50", VISION_EXTRA_BODY='{"max_tokens": 99, "stream": true, "x": 1}')
        self.say(["f1"], texts=["A person walks."], d=d); url, body, headers, timeout = self.post.call_args[0]
        self.assertEqual((url, headers, timeout), ("http://127.0.0.1:9/v1/chat/completions", {"Authorization": "Bearer k"}, 50))
        self.assertEqual((body["model"], body["max_tokens"], body["stream"], body["x"]), ("other", 99, False, 1))
        self.say(["f1"], texts=["A person walks."]); self.assertEqual(self.post.call_args[0][2], {})

    def test_who_counts(self):
        for t in ("A person walks.", "Two people stand.", "A child runs.", "A man waves."): self.assertTrue(b.shows_person(t), t)
        for t in ("A black car is parked.", "No person is visible.", "No visible person is present.", "A mandate."): self.assertFalse(b.shows_person(t), t)


class Tidy(unittest.TestCase):
    def test_removed(self):
        for text, want in {
            "A person walks up a driveway, with no clearly visible carried object.": "A person walks up a driveway.",
            "A person walks by the porch. No carried object is clearly visible.": "A person walks by the porch.",
            "A person walks by the porch. No clearly visible carried object.": "A person walks by the porch.",
            "A person walks along the porch carrying nothing.": "A person walks along the porch.",
            "A person turns and walks away carrying no visible object.": "A person turns and walks away.",
            "A person stands by a car, then moves out of view.": "A person stands by a car.",
            "A person walks past a car and exits the frame. ": "A person walks past a car.",
            "A person looks around across the frames.": "A person looks around.",
            "A person holds a leash across the frames near a car": "A person holds a leash near a car."}.items():
            self.assertEqual(b.tidy(text), want)

    def test_kept(self):
        for text in ("A person exits the frame.", "A person leaves a box on the porch.", "A person walks across the driveway carrying a picture frame.",
                     "A person exits the car and walks to the door.", "A person moves a chair out of the way.", "A person carries a bag with no handles.",
                     "Two people walk across the grass, one holding a child.", "A person walks with a dog."):
            self.assertEqual(b.tidy(text), text)

    def test_empty(self):
        for text in ("  ", ".", "No visible object."):
            with self.assertRaises(ValueError): b.tidy(text)


def request(n):
    im = "data:image/jpeg;base64," + base64.b64encode(jpg(500, 500)).decode()
    return {"messages": [{"role": "user", "content": [{"type": "text", "text": "x"}] + [{"type": "image_url", "image_url": {"url": im}}] * n}]}


class Request(unittest.TestCase):
    def test_first_and_last(self): self.assertEqual([size(x) for x in b.prepare(request(5))], [(384, 384)] * 2)

    def test_refused(self):
        away = request(1); away["messages"][0]["content"][1]["image_url"]["url"] = "http://elsewhere.invalid/x.jpg"
        for doc in (request(0), away, dict(request(1), response_format={})):
            with self.assertRaises(ValueError): b.prepare(doc)


class Settings(unittest.TestCase):
    KEY = "x" * 24

    def test_open_listener_needs_a_key(self):
        for host in ("0.0.0.0", "", "::", "192.0.2.5", "somehost"):
            with self.assertRaises(SystemExit, msg=host): load(DESCRIBE_HOST=host).check_settings()
            load(DESCRIBE_HOST=host, DESCRIBE_KEY=self.KEY).check_settings()
        with self.assertRaises(SystemExit): load(DESCRIBE_HOST="0.0.0.0", DESCRIBE_KEY="short").check_settings()
        for host in ("127.0.0.1", "::1", "localhost"): load(DESCRIBE_HOST=host).check_settings()

    def test_where_pictures_may_go(self):
        for url, want in (("http://127.0.0.1:1/v1", 0), ("https://vision.example/v1", 0), ("http://192.168.0.9:1/v1", 1), ("http://vision.example/v1", 1)):
            self.assertEqual(len(load(VISION_URL=url).check_settings()), want, url)
        with self.assertRaises(SystemExit): load(VISION_URL="http://8.8.8.8/v1").check_settings()

    def test_refused(self):
        for name, value in {"VISION_URL": "", "VISION_MODEL": ""}.items():
            with self.assertRaises(SystemExit): load(**{name: value}).check_settings()
        for name, value in {"CAMERA_HORIZONS": "driveway:2", "PICTURE_COUNT": "9", "VISION_EXTRA_BODY": "[1]", "GO2RTC_STREAMS": "porch",
                            "DESCRIBE_KEY": "with space", "VISION_URL": "ftp://x/"}.items():
            with self.assertRaises(SystemExit, msg=name): load(**{name: value})


if __name__ == "__main__":
    unittest.main()
