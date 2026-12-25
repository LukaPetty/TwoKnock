"""Offline tests of alerts.py with a fake clock, Frigate, feed and Pushover. Nothing leaves this machine.
Run from the main folder: python3 -B -m unittest discover -s tests -v"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FEED = "http://feed.invalid/alert-control"
BASE = {"PUSHOVER_TOKEN": "test", "PUSHOVER_USER": "test", "ALERT_AI": "1", "ALERT_CONTROL_URL": FEED,
        "ALERT_REQUIRE_ZONE": "1", "PATH": os.environ.get("PATH", "")}


def load(statedir=None, **settings):
    """A fresh alerts.py with only these settings."""
    statedir = statedir or tempfile.mkdtemp()
    with mock.patch.dict(os.environ, {**BASE, "STATE_DIRECTORY": statedir, **settings}, clear=True):
        spec = importlib.util.spec_from_file_location("alerts_under_test", ROOT / "alerts.py")
        n = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(n)
    n.log = lambda *a: None
    return n, statedir


class World:
    """Fake time, Frigate, feed and Pushover around the real service loop. sent: (second, priority, with AI text)."""
    def __init__(w, statedir=None, t=1_800_000_000.0, **settings):
        w.n, w.dir = load(statedir, **settings)
        n = w.n
        w.t = w.T0 = t
        w.sent, w.shown, w.items, w.off, w.zones, w.event_zones = [], [], [], [], {}, ["path"]
        w.control = {"paused_until": 0, "muted": [], "privacy": []}
        w.feed_up = w.event_up = w.review_up = w.config_up = lambda s: True
        w.push = lambda s: "sent"
        w.text = lambda s, e: None
        w.feed_reads = 0

        class Time:
            def __getattr__(s, k): return getattr(time, k)
            time = staticmethod(lambda: w.t)
            monotonic = staticmethod(lambda: w.t - w.T0 + 1000)
            @staticmethod
            def sleep(x): w.t += x
        n.time = Time()

        def urlopen(req, timeout=None):
            assert req == FEED, req
            w.feed_reads += 1
            if not w.feed_up(w.s()):
                raise urllib.error.URLError("down")
            return io.BytesIO(json.dumps(w.control).encode())
        request = type("R", (), {"urlopen": staticmethod(urlopen), "Request": n.urllib.request.Request})
        n.urllib = type("U", (), {"request": request, "error": urllib.error, "parse": n.urllib.parse})

        def get(path, timeout=10, raw=False):
            if "/snapshot.jpg" in path:
                return b"x"
            if path.startswith("/api/events/"):
                if not w.event_up(w.s()):
                    w.t += timeout
                    raise urllib.error.URLError("event")
                e = path.split("/")[-1]
                return {"camera": "driveway", "label": "person", "zones": w.event_zones, "data": {"description": w.text(w.s(), e)}}
            if path.startswith("/api/review"):
                if not w.review_up(w.s()):
                    raise urllib.error.URLError("review")
                return [i for i in w.items if i["start_time"] <= w.t]
            if path == "/api/config":
                if not w.config_up(w.s()):
                    raise urllib.error.URLError("config")
                return {"cameras": {"driveway": {"enabled": "driveway" not in w.off, "zones": {}}}}
            return {}
        n.get = get
        n.alert_zones = lambda: {"driveway": set(w.zones.get("driveway", ())), "porch": set()}
        n.check_cameras = lambda s: None

        def pushover(title, msg, image=None, priority=0, url=None):
            result = w.push(w.s())
            if result == "sent":
                w.sent.append((round(w.s()), priority, "AI" in title))
                w.shown.append((title, msg, url))
            return result
        n.pushover = pushover

    def s(w): return w.t - w.T0

    def item(w, i, at=0, dur=60):
        w.items.append({"id": i, "camera": "driveway", "severity": "alert", "start_time": w.T0 + at,
                        "end_time": w.T0 + at + dur, "data": {"objects": ["person"], "detections": [f"1.0-{i}"]}})

    def run(w, until):
        class Stop(BaseException):
            pass

        def sleep(x):
            w.t += x
            if w.s() >= until:
                raise Stop
        w.n.time.__class__.sleep = staticmethod(sleep)
        try:
            w.n.run()
        except Stop:
            pass
        return w.sent


def loud(sent): return [x for x in sent if x[1] >= 0]


def disk_full(until, real_name=None):
    """An os module whose replace() fails while until() is true."""
    class Os:
        def __getattr__(s, k): return getattr(os, k)
        @staticmethod
        def replace(a, b):
            if until() and (real_name is None or b.endswith(real_name)):
                raise OSError(28, "full")
            return os.replace(a, b)
    return Os()


class TwoSteps(unittest.TestCase):
    def test_quiet_first_then_loud_with_text(self):
        w = World(); w.item("a"); w.text = lambda s, e: "A person walks." if s > 10 else None; s = w.run(400)
        self.assertEqual(len(s), 2); self.assertLess(s[0][1], 0); self.assertEqual(s[1][1:], (0, True))
        self.assertIn("A person walks.", w.shown[1][1])

    def test_ai_late_gives_a_loud_plain_alert(self):
        w = World(); w.item("a"); s = w.run(400)
        self.assertEqual(len(s), 2); self.assertEqual(s[1][1:], (0, False)); self.assertTrue(85 <= s[1][0] <= 110, s)

    def test_the_wait_is_a_setting(self):
        w = World(ALERT_AI_WAIT_SECONDS="30"); w.item("a"); s = w.run(400)
        self.assertEqual(len(s), 2); self.assertTrue(30 <= s[1][0] <= 40, s)

    def test_text_after_the_wait_is_not_sent_again(self):
        w = World(); w.item("a"); w.text = lambda s, e: "A person walks." if s > 120 else None
        self.assertEqual([x[2] for x in w.run(900)], [False, False])

    def test_ai_off_gives_one_loud_alert(self):
        w = World(ALERT_AI="0"); w.item("a"); w.text = lambda s, e: "never used"; s = w.run(900)
        self.assertEqual([x[1:] for x in s], [(0, False)]); self.assertLess(s[0][0], 10)

    def test_ai_turned_off_while_one_is_waiting(self):
        w = World(); w.item("a"); w.run(20); v = World(w.dir, t=w.t, ALERT_AI="0"); v.items = w.items
        self.assertEqual([x[1:] for x in v.run(300)], [(0, False)])

    def test_quiet_hours_keep_everything_quiet(self):
        now = datetime.fromtimestamp(1_800_000_000, __import__("zoneinfo").ZoneInfo("UTC"))
        w = World(ALERT_QUIET_HOURS=f"{now:%H}:00-{(now.hour + 2) % 24:02}:00"); w.item("a"); s = w.run(400)
        self.assertEqual(len(s), 2); self.assertEqual(loud(s), [])

    def test_quiet_hours_over_midnight(self):
        n, _ = load(ALERT_QUIET_HOURS="22:00-07:00")
        for hour, quiet in ((21, False), (22, True), (3, True), (7, False)):
            self.assertEqual(n.in_quiet_hours(datetime(2026, 1, 1, hour)), quiet, hour)

    def test_cooldown(self):
        w = World(ALERT_AI="0"); w.item("a", 0); w.item("b", 60); w.item("c", 200); self.assertEqual(len(w.run(500)), 2)

    def test_restart_after_sending_does_not_repeat(self):
        w = World(); w.item("a"); a = list(w.run(150)); v = World(w.dir, t=w.t); v.items = w.items
        self.assertEqual((len(a), v.run(400)), (2, []))

    def test_wording_and_link(self):
        w = World(ALERT_AI="0", ALERT_TITLE="{what} seen: {camera}", ALERT_TEXT="at {time}{names}", ALERT_TIME_ZONE="Asia/Tokyo",
                  ALERT_LINK_URL="https://cameras.example/review")
        w.item("a"); w.items[0]["data"]["sub_labels"] = ["Alex"]; w.run(60)
        hour = datetime.fromtimestamp(w.T0, w.n.TZ).strftime("%H:%M")
        self.assertEqual(w.shown, [("Person seen: Driveway", f"at {hour} (Alex)", "https://cameras.example/review")])

    def test_ai_text_with_braces_is_left_alone(self):
        w = World(); w.item("a"); w.text = lambda s, e: "A person {camera} 100%."; w.run(60)
        self.assertIn("A person {camera} 100%.", w.shown[1][1])


class Trouble(unittest.TestCase):
    def test_zone_lookup_fails_after_the_quiet_one(self):
        w = World(); w.zones = {"driveway": ["path"]}; w.item("a"); w.event_up = lambda s: s < 3; s = w.run(1500)
        self.assertEqual((len(s), len(loud(s))), (2, 1))

    def test_frigate_down_after_the_quiet_one(self):
        w = World(); w.item("a"); w.review_up = w.event_up = lambda s: s < 3; self.assertEqual(len(loud(w.run(1500))), 1)

    def test_newer_alert_keeps_the_older_one_loud(self):
        w = World(); w.item("a", 0, 400); w.item("b", 130); w.push = lambda s: "retry" if 80 < s < 125 else "sent"
        self.assertEqual(len(loud(w.run(900))), 2)

    def test_not_in_a_zone(self):
        w = World(); w.zones = {"driveway": ["path"]}; w.event_zones = ["street"]; w.item("a"); self.assertEqual(w.run(900), [])

    def test_zones_do_not_matter_by_default(self):
        w = World(ALERT_REQUIRE_ZONE="0"); w.zones = {"driveway": ["path"]}; w.event_zones = []; w.item("a")
        self.assertEqual(len(loud(w.run(400))), 1)

    def test_pushover_out_for_fifteen_minutes(self):
        w = World(); w.item("a"); w.push = lambda s: "retry" if 3 < s < 900 else "sent"; self.assertEqual(len(loud(w.run(1700))), 1)

    def test_full_disk_never_stops_or_repeats(self):
        w = World(); w.item("a"); w.n.os = disk_full(lambda: True); s = w.run(600); self.assertEqual((len(s), len(loud(s))), (2, 1))

    def test_damaged_record_is_kept(self):
        w = World(); Path(w.dir, "state.json").write_text("{oops"); w.item("a")
        self.assertEqual(len(loud(w.run(300))), 1); self.assertTrue(Path(w.dir, "state.json.damaged").exists())

    def test_damaged_pending_entries_are_dropped(self):
        w = World(); bad = {"x": 3, "y": {}, "z": {"camera": "driveway", "created": 1, "events": [], "review": {}}}
        Path(w.dir, "state.json").write_text(json.dumps({"pending": bad})); w.item("a"); self.assertEqual(len(loud(w.run(300))), 1)

    def test_very_old_pending_entry_is_dropped(self):
        w = World(); review = {"camera": "driveway", "start_time": w.T0 - 2000, "data": {"objects": ["person"], "detections": ["1.0-z"]}}
        entry = {"camera": "driveway", "events": ["1.0-z"], "created": w.T0 - 2000, "next_check": 0, "review": review}
        Path(w.dir, "state.json").write_text(json.dumps({"pending": {"z": entry}})); self.assertEqual(w.run(200), [])

    def test_failing_follow_ups_do_not_hold_up_new_alerts(self):
        w = World(); n = w.n; n.refresh_control(); state = {"handled": {}, "last_sent": {}, "pending": {}}
        for i in range(10):
            n.queue_followup({"id": f"p{i}", "camera": "driveway", "data": {"objects": ["person"], "detections": [f"1.0-{i}{k}" for k in "abcd"]}}, state, w.t - 100)
        w.event_up = lambda s: False; w.push = lambda s: "retry"; start = w.t; n.process_followups(state, {}); self.assertLess(w.t - start, 45)

    def test_every_waiting_alert_gets_its_turn(self):
        w = World(); n = w.n; n.refresh_control(); state = {"handled": {}, "last_sent": {}, "pending": {}}; looked = set(); get = n.get
        def watch(p, **k):
            if p.startswith("/api/events/") and "snap" not in p: looked.add(p[-1])
            return get(p, **k)
        n.get = watch
        for c in "abcde":
            n.queue_followup({"id": c, "camera": "driveway", "data": {"objects": ["person"], "detections": [f"1.0-{c}"]}}, state, w.t)
        for _ in range(5): n.process_followups(state, {}); w.t += 3
        self.assertEqual(looked, set("abcde"))

    def test_lost_answer_repeats_once_at_most(self):
        for ai, want in (("1", 3), ("0", 2)):
            w = World(ALERT_AI=ai); w.item("a"); got = []
            w.n.pushover = lambda *a, **k: (got.append(1), "unsure")[1]; w.run(1700); self.assertEqual(len(got), want, ai)

    def test_pushover_answers(self):
        n, _ = load()
        for error, want in ((urllib.error.HTTPError("u", 429, "x", {}, io.BytesIO()), "retry"), (urllib.error.HTTPError("u", 400, "x", {}, io.BytesIO()), "rejected"),
                            (urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO()), "retry"), (TimeoutError(), "unsure"), (urllib.error.URLError("refused"), "retry")):
            with mock.patch.object(n.urllib.request, "urlopen", side_effect=error): self.assertEqual(n.pushover("t", "m"), want)
            if hasattr(error, "close"): error.close()


class Feed(unittest.TestCase):
    """Pause, mute and privacy."""
    def test_feed_off(self):
        w = World(ALERT_CONTROL_URL=""); w.item("a"); s = w.run(400)
        self.assertEqual((len(s), len(loud(s)), w.feed_reads), (2, 1, 0))

    def test_feed_off_and_camera_off_in_frigate(self):
        w = World(ALERT_CONTROL_URL=""); w.off = ["driveway"]; w.item("a"); self.assertEqual(w.run(600), [])

    def test_feed_off_waits_until_frigate_says_which_cameras_are_on(self):
        w = World(ALERT_CONTROL_URL=""); w.config_up = lambda s: s > 50; w.item("a"); s = w.run(600)
        self.assertGreaterEqual(s[0][0], 50); self.assertEqual(len(loud(s)), 1)

    def test_never_read_means_no_alert(self):
        w = World(); w.item("a"); w.feed_up = lambda s: False; self.assertEqual(w.run(900), [])

    def test_never_read_is_still_unknown_after_a_restart(self):
        w = World(); w.feed_up = lambda s: False; w.run(100)
        v = World(w.dir); v.feed_up = lambda s: False; v.item("a", 5); self.assertEqual(v.run(900), [])

    def test_damaged_settings_file_means_no_alert(self):
        w = World(); Path(w.dir, "control.json").write_text('{"paused_until":0}'); w.item("a"); w.feed_up = lambda s: False
        self.assertEqual(w.run(900), [])

    def test_down_later_waits_then_goes_by_the_last_settings(self):
        w = World(); w.item("a", 30); w.feed_up = lambda s: s < 20; s = w.run(900)
        self.assertEqual((len(s), len(loud(s))), (2, 1)); self.assertGreaterEqual(s[0][0], 75)

    def test_brief_outage(self):
        w = World(); w.item("a"); w.feed_up = lambda s: s > 30; self.assertEqual(len(loud(w.run(900))), 1)

    def test_paused(self):
        w = World(); w.control["paused_until"] = w.T0 + 5000; w.item("a"); self.assertEqual(w.run(900), [])

    def test_muted_in_settings(self):
        w = World(ALERT_MUTED_CAMERAS="porch, driveway"); w.item("a"); self.assertEqual(w.run(900), [])

    def test_muted_stays_muted_when_the_feed_dies_and_after_a_restart(self):
        w = World(); w.control["muted"] = ["driveway"]; w.feed_up = lambda s: s < 20; w.item("a", 30); self.assertEqual(w.run(300), [])
        v = World(w.dir); v.feed_up = lambda s: False; v.item("b", 5); self.assertEqual(v.run(600), [])

    def test_privacy_during_the_snapshot(self):
        w = World(); w.item("a"); get = w.n.get
        def turn_private(p, **k):
            if "/snapshot.jpg" in p: w.control["privacy"] = ["driveway"]
            return get(p, **k)
        w.n.get = turn_private; self.assertEqual(w.run(400), [])

    def when(self, w, change):
        real = w.n.refresh_control
        def refresh():
            change(); real()
        w.n.refresh_control = refresh

    def test_feed_says_no_privacy_while_frigate_is_out(self):
        w = World(); w.off = ["driveway"]; w.control["privacy"] = ["driveway"]
        def change():
            if w.s() > 20: w.control["privacy"] = []; w.config_up = lambda s: False
        self.when(w, change); w.item("a", 40); self.assertEqual(w.run(600), []); self.assertEqual(w.n.CONTROL["privacy"], {"driveway"})

    def test_camera_off_though_the_feed_never_said_so(self):
        w = World(); w.off = ["driveway"]; w.item("a"); self.assertEqual(w.run(600), [])

    def test_privacy_really_lifted(self):
        w = World(); w.control["privacy"] = ["driveway"]
        def change():
            if w.s() > 20: w.control["privacy"] = []
        self.when(w, change); w.item("a", 60); self.assertEqual(len(loud(w.run(600))), 1)

    def test_feed_down_and_camera_turned_off_in_frigate(self):
        w = World(); w.feed_up = lambda s: s < 20; w.item("a", 30)
        def change():
            if w.s() > 25: w.off = ["driveway"]
        self.when(w, change); self.assertEqual(w.run(900), [])

    def test_feed_down_and_frigate_silent_waits(self):
        w = World(); w.feed_up = lambda s: s < 20; w.config_up = lambda s: s < 20 or s > 700; w.item("a", 30, 900); s = w.run(1500)
        self.assertEqual(len(loud(s)), 1); self.assertGreater(s[0][0], 700)

    def test_camera_missing_from_frigate_stays_private(self):
        w = World(); n = w.n; w.control["privacy"] = ["driveway"]; n.refresh_control(); get = n.get
        n.get = lambda p, **k: {"cameras": {"porch": {"enabled": True}}} if p == "/api/config" else get(p, **k)
        w.control["privacy"] = []; w.t += 20; n.refresh_control(); self.assertEqual(n.CONTROL["privacy"], {"driveway"})

    def test_feed_down_and_frigate_names_only_another_camera(self):
        w = World(); w.feed_up = lambda s: s < 20; get = w.n.get
        w.n.get = lambda p, **k: {"cameras": {"porch": {"enabled": True}}} if p == "/api/config" and w.s() >= 20 else get(p, **k)
        w.item("a", 30); self.assertEqual(w.run(900), [])

    def test_failed_settings_save_is_repeated(self):
        w = World(); w.n.refresh_control(); w.n.os = disk_full(lambda: w.s() < 60, "control.json"); w.control["muted"] = ["driveway"]
        w.run(200); self.assertEqual(json.loads(Path(w.dir, "control.json").read_text())["muted"], ["driveway"])

    def test_new_mute_is_saved_even_if_the_feed_dies(self):
        w = World(); w.n.refresh_control(); w.n.os = disk_full(lambda: w.s() < 60, "control.json"); w.control["muted"] = ["driveway"]
        w.feed_up = lambda s: s < 30; w.run(200)
        v = World(w.dir); v.feed_up = lambda s: False; v.item("b", 5); self.assertEqual(v.run(600), [])


class Offline(unittest.TestCase):
    def test_offline_and_back_and_a_fresh_mute(self):
        w = World(); n, _ = load(); n.urllib, n.time, got, fps = w.n.urllib, w.n.time, [], [0]
        n.pushover = lambda *a, **k: (got.append(a[0]), "sent")[1]
        n.get = lambda p, **k: {"cameras": {"driveway": {"camera_fps": fps[0], "enabled": True}}}
        state = {}; n.refresh_control(); n.check_cameras(state); w.t += 5000; n.CONTROL["at"] = w.t
        w.control["muted"] = ["driveway"]; n.check_cameras(state); self.assertEqual(got, [])
        w.control["muted"] = []; n.check_cameras(state); self.assertEqual(got, ["Driveway is offline"])
        fps[0] = 5; n.check_cameras(state); self.assertEqual(got[1:], ["Driveway is back online"])


class Settings(unittest.TestCase):
    def test_refused(self):
        for name, value in {"ALERT_QUIET_HOURS": "late", "ALERT_TIME_ZONE": "Nowhere/Here", "ALERT_AI": "yes", "ALERT_COOLDOWN_SECONDS": "x",
                            "ALERT_AI_WAIT_SECONDS": "5000", "FRIGATE_URL": "file:///etc/hosts", "ALERT_CONTROL_URL": "http://u:p@h/",
                            "ALERT_TITLE": "{camera.__class__}", "ALERT_TEXT": "{oops}"}.items():
            with self.assertRaises(SystemExit, msg=name): load(**{name: value})

    def test_secret_from_a_file(self):
        with tempfile.NamedTemporaryFile("w") as f:
            f.write("from-a-file\n"); f.flush()
            n, _ = load(PUSHOVER_TOKEN="", PUSHOVER_TOKEN_FILE=f.name); self.assertEqual(n.TOKEN, "from-a-file")
            with self.assertRaises(SystemExit) as stop: load(PUSHOVER_TOKEN="hidden-value", PUSHOVER_TOKEN_FILE=f.name)
        self.assertNotIn("hidden-value", str(stop.exception))
        with self.assertRaises(SystemExit): load(PUSHOVER_TOKEN="", PUSHOVER_TOKEN_FILE="/nonexistent")


if __name__ == "__main__":
    unittest.main()
