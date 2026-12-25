#!/usr/bin/env python3
"""TwoKnock: two-step phone alerts for Frigate, sent through Pushover.

Step 1: a quiet notice with a snapshot as soon as Frigate reports a person.
Step 2: a loud one with the AI description, or a loud plain one when the description is late.
With ALERT_AI=0 there is one loud notice and no second step.

  alerts.py          run forever
  alerts.py --test   send one test alert and exit

All settings come from environment variables; see README.md. Secrets are never logged.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import common

FRIGATE = common.address("FRIGATE_URL", "http://127.0.0.1:5000")
PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
TOKEN = common.secret("PUSHOVER_TOKEN")
USER = common.secret("PUSHOVER_USER")
LABELS = common.names("ALERT_LABELS", "person")
COOLDOWN = common.number("ALERT_COOLDOWN_SECONDS", 120, 0, 86400)
POLL = common.number("ALERT_POLL_SECONDS", 3, 1, 60, float)
OFFLINE_AFTER = common.number("CAMERA_OFFLINE_SECONDS", 180, 0, 86400)   # 0: no offline messages
MUTED = common.names("ALERT_MUTED_CAMERAS")
REQUIRE_ZONE = common.switch("ALERT_REQUIRE_ZONE")
AI = common.switch("ALERT_AI")
AI_WAIT = common.number("ALERT_AI_WAIT_SECONDS", 90, 10, 1200)
CONTROL_URL = common.address("ALERT_CONTROL_URL")
# Not checked: the link is only passed on to the phone, so app links such as myapp:// are fine too.
LINK, LINK_TITLE = common.text("ALERT_LINK_URL"), common.text("ALERT_LINK_TITLE", "Open Frigate")
TIME_FORMAT = common.text("ALERT_TIME_FORMAT", "%H:%M")
WORDING = {name: common.text("ALERT_" + name, default) for name, default in {
    "TITLE": "{what} at {camera}",
    "TEXT": "{time}{names}",
    "AI_TITLE": "{what} at {camera} · AI",
    "AI_TEXT": "{time} · AI: {description}",
    "OFFLINE_TITLE": "{camera} is offline",
    "OFFLINE_TEXT": "No video for a few minutes. Check its power and network.",
    "ONLINE_TITLE": "{camera} is back online",
    "ONLINE_TEXT": "Video is coming in again."}.items()}
FIELDS = {"what", "camera", "time", "names", "description"}

try:
    TZ = ZoneInfo(common.text("ALERT_TIME_ZONE", "UTC"))
except Exception:
    common.fail("ALERT_TIME_ZONE must be a name such as Europe/London")
for _name, _words in WORDING.items():
    if not _words or set(re.findall(r"\{(.*?)\}", _words)) - FIELDS:
        common.fail(f"ALERT_{_name} may only use {{what}} {{camera}} {{time}} {{names}} {{description}}")

WINDOW = 900          # look back this far for reviews (ongoing reviews are always returned)
FRESH = 300           # don't alert on a review that ended longer ago than this
SNAPSHOT_BUDGET = 12  # seconds to wait for a snapshot; every other alert waits behind it
PASS_BUDGET = 20      # follow-ups never hold up new alerts longer than about this
FOLLOWUP_TTL = 1800   # a quiet notice still owes its loud one; keep trying this long (Frigate or Pushover outage)
CONTROL_GRACE = 60    # wait this long for the feed, then go by its last known settings
QUIET_PRIORITY = -1   # Pushover: shown without a sound
EVENT_ID = re.compile(r"[0-9]+(?:\.[0-9]+)?-[A-Za-z0-9_-]+\Z")
STATE_DIR = os.environ.get("STATE_DIRECTORY") or "state"   # systemd sets STATE_DIRECTORY
STATE_FILE = os.path.join(STATE_DIR, "state.json")
CONTROL_FILE = os.path.join(STATE_DIR, "control.json")


def quiet_hours(value):
    """'22:00-07:00' as two times; None when not set."""
    if not value:
        return None
    try:
        start, end = (datetime.strptime(part.strip(), "%H:%M").time() for part in value.split("-"))
    except ValueError:
        common.fail("ALERT_QUIET_HOURS must look like 22:00-07:00")
    return start, end


QUIET = quiet_hours(common.text("ALERT_QUIET_HOURS"))


def log(msg):
    print(f"{datetime.now(TZ):%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def get(path, timeout=10, raw=False):
    with urllib.request.urlopen(FRIGATE + path, timeout=timeout) as r:
        data = r.read()
    return data if raw else json.loads(data)


def pretty(camera):
    return camera.replace("_", " ").title()


def words(name, **values):
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], ""), WORDING[name])


def in_quiet_hours(now):
    if not QUIET:
        return False
    (start, end), t = QUIET, now.time()
    return (start <= t < end) if start <= end else (t >= start or t < end)


def loud_priority():
    return QUIET_PRIORITY if in_quiet_hours(datetime.fromtimestamp(time.time(), TZ)) else 0


def pushover(title, message, image=None, priority=0, url=None):
    """Returns "sent", "retry" (it did not get through), "unsure" (handed over, but no answer: it may have arrived)
    or "rejected" (4xx: won't ever work)."""
    fields = {"token": TOKEN, "user": USER, "title": title, "message": message, "priority": str(priority)}
    if url:
        fields.update(url=url, url_title=LINK_TITLE)
    boundary = uuid.uuid4().hex
    body = bytearray()
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    if image:
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"attachment\"; "
                 f"filename=\"snapshot.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n").encode()
        body += image + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(PUSHOVER_URL, data=bytes(body),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return "sent" if r.status == 200 else "retry"
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500 and e.code not in (408, 429):
            log(f"pushover rejected the message (HTTP {e.code})")
            return "rejected"
        log(f"pushover server error (HTTP {e.code})")
        return "retry"
    except urllib.error.URLError as e:  # no connection, or it broke while sending: the message never got there whole
        log(f"pushover send failed ({type(e).__name__})")
        return "retry"
    except Exception as e:  # sent, but the answer got lost
        log(f"pushover did not answer ({type(e).__name__})")
        return "unsure"


def snapshot(event_id):
    """The snapshot can lag the review item by a moment, so retry briefly."""
    end = time.monotonic() + SNAPSHOT_BUDGET
    for _ in range(6):
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            img = get(f"/api/events/{urllib.parse.quote(event_id)}/snapshot.jpg?bbox=1&h=720",
                      timeout=max(0.5, min(5, left)), raw=True)
            if img and len(img) < 5_000_000:
                return img
        except Exception:
            pass
        time.sleep(1)
    return None


# --- the record of sent alerts ---------------------------------------------------------------------------------------

UNSAVED = {"state": False}


def usable(p):
    """A pending entry with everything the follow-up needs; anything else is dropped, so it can't stop the service."""
    return (isinstance(p, dict) and isinstance(p.get("camera"), str) and isinstance(p.get("created"), (int, float))
            and isinstance(p.get("next_check", 0), (int, float)) and isinstance(p.get("events"), list) and bool(p["events"])
            and all(isinstance(e, str) for e in p["events"]) and isinstance(p.get("review"), dict)
            and p["review"].get("camera") == p["camera"] and isinstance(p["review"].get("data"), dict))


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
        return {"handled": dict(s.get("handled", {})), "last_sent": dict(s.get("last_sent", {})),
                "pending": {r: p for r, p in dict(s.get("pending", {})).items() if usable(p)}}
    except FileNotFoundError:
        pass
    except Exception as e:
        log(f"the record of sent alerts is damaged ({type(e).__name__}); kept as state.json.damaged, starting a new one")
        try:
            os.replace(STATE_FILE, STATE_FILE + ".damaged")
        except OSError:
            pass
    return {"handled": {}, "last_sent": {}, "pending": {}}


def save_state(state):
    """A failed save (full disk) never stops alerts: they go on from memory and the save is tried again."""
    tmp = STATE_FILE + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, STATE_FILE)
        UNSAVED["state"] = False
    except OSError as e:
        if not UNSAVED["state"]:
            log(f"could not save the record of sent alerts ({type(e).__name__}); will keep trying")
        UNSAVED["state"] = True


# --- pause, mute and privacy -----------------------------------------------------------------------------------------
# A camera that is turned off in Frigate counts as private. The optional feed (ALERT_CONTROL_URL) adds a pause, muted
# cameras and private cameras. When that feed can't be reached, its last known settings stay in force. If they were
# never read (first start, or a damaged file), nothing is known about them: then no alert goes out until it answers.

CONTROL = {"paused_until": 0, "muted": set(), "privacy": set(), "at": 0, "ok": False, "fail_since": None,
           "known": False, "unsaved": False, "on": set()}   # on: the cameras Frigate itself just called on


def load_control():
    """Last known settings from before a restart of this service."""
    try:
        with open(CONTROL_FILE) as f:
            CONTROL["paused_until"], CONTROL["muted"], CONTROL["privacy"] = common.read_control(json.load(f))
        CONTROL["known"] = True
    except FileNotFoundError:
        pass
    except Exception as e:
        log(f"saved alert settings not usable ({type(e).__name__}); reading them again")


def save_control():
    try:
        tmp = CONTROL_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"paused_until": CONTROL["paused_until"], "muted": sorted(CONTROL["muted"]),
                       "privacy": sorted(CONTROL["privacy"])}, f)
        os.replace(tmp, CONTROL_FILE)
        CONTROL["unsaved"] = False
    except OSError as e:
        if not CONTROL["unsaved"]:
            log(f"could not save alert settings ({type(e).__name__}); will keep trying")
        CONTROL["unsaved"] = True


def controls_usable(cam=None):
    """True when the settings are current, or the feed has been down so long that the last known ones are used. In that
    case Frigate itself must have said just now that this camera is on: a camera in privacy never alerts on old news."""
    return CONTROL["ok"] or (CONTROL["known"] and (cam in CONTROL["on"] if cam else bool(CONTROL["on"]))
                             and CONTROL["fail_since"] is not None
                             and time.monotonic() - CONTROL["fail_since"] >= CONTROL_GRACE)


def read_feed():
    if not CONTROL_URL:
        return 0, set(), set()
    with urllib.request.urlopen(CONTROL_URL, timeout=2) as r:
        return common.read_control(json.loads(r.read(65536)))


def refresh_control():
    if time.time() - CONTROL["at"] < 10:
        return
    CONTROL["at"] = time.time()
    before = (CONTROL["paused_until"], CONTROL["muted"], CONTROL["privacy"])
    # Frigate is asked every time, also while the feed is down. Known privacy stays in force for a camera it does not name.
    on = cameras_on()
    CONTROL["on"] = {c for c, v in (on or {}).items() if v}
    kept = before[2] if on is None else {c for c in before[2] if c not in on}
    off = kept if on is None else kept | {c for c, v in on.items() if not v}
    try:
        new = read_feed()
        if on is None and not CONTROL["known"]:
            raise ValueError("Frigate has not said yet which cameras are on")
        new = (new[0], new[1], new[2] | off)
        CONTROL["paused_until"], CONTROL["muted"], CONTROL["privacy"] = new
        if CONTROL["fail_since"] is not None:
            log("alert settings can be read again")
        CONTROL.update(ok=True, fail_since=None, known=True)
    except Exception as e:
        if CONTROL["fail_since"] is None:
            CONTROL["fail_since"] = time.monotonic()
            log(f"alert settings can't be read ({type(e).__name__}); "
                + ("keeping the last known ones" if CONTROL["known"] else "no alerts until they can"))
        CONTROL["ok"] = False
        new = (before[0], before[1], before[2] | off)  # only ever adds cameras while the feed is down
        CONTROL["privacy"] = new[2]
        if not CONTROL["known"]:
            return
    if CONTROL["unsaved"] or before != new or not os.path.exists(CONTROL_FILE):
        save_control()


def cameras_on():
    """Which cameras are on (False: turned off), read from Frigate itself. None when it can't be read in full."""
    try:
        cams = get("/api/config", timeout=3)["cameras"]
        return {c: v.get("enabled") is True for c, v in cams.items()} if cams else None
    except Exception:
        return None


def silenced(cam):
    return (cam in MUTED or cam in CONTROL["muted"] or cam in CONTROL["privacy"]
            or time.time() < CONTROL["paused_until"])


def recheck(cam):
    """Settings read again right before a message: "suppressed", "retry" (not known) or None (go ahead)."""
    CONTROL["at"] = 0
    refresh_control()
    if silenced(cam):
        return "suppressed"
    return None if controls_usable(cam) else "retry"


# --- which reviews count ---------------------------------------------------------------------------------------------

def alert_zones():
    return {cam: {k for k, z in cfg.get("zones", {}).items() if z.get("enabled", True)}
            for cam, cfg in get("/api/config", timeout=3)["cameras"].items()}


def zone_filter(item, configured):
    """True: in an active zone (or the camera has none). False: checked, not in one. None: could not check."""
    cam = item["camera"]
    active = configured.get(cam)
    if not active:
        return True
    data = item.get("data") or {}
    inside, unknown = [], False
    for eid in data.get("detections") or []:
        if not isinstance(eid, str) or not EVENT_ID.fullmatch(eid):
            continue
        try:
            event = get("/api/events/" + eid, timeout=2)
        except Exception:
            unknown = True
            continue
        if event.get("camera") == cam and event.get("label") in LABELS and active.intersection(event.get("zones") or []):
            inside.append(eid)
    if not inside:
        return None if unknown else False
    item["data"] = dict(data, detections=inside)
    return True


def matching(item):
    data = item.get("data") or {}
    return not silenced(item.get("camera")) and bool(set(data.get("objects") or []) & LABELS)


# --- step 1: the first notice ----------------------------------------------------------------------------------------

def details(review):
    """The words that every alert about this review can use."""
    data = review.get("data") or {}
    people = [s for s in (data.get("sub_labels") or []) if isinstance(s, str)]
    return {"what": ", ".join(sorted(set(data.get("objects") or []) & LABELS)).capitalize(),
            "camera": pretty(review.get("camera", "")),
            "time": datetime.fromtimestamp(review.get("start_time") or time.time(), TZ).strftime(TIME_FORMAT),
            "names": f" ({', '.join(people)})" if people else ""}


def send_review(item, image_event=None, priority=None):
    cam = item.get("camera", "")
    det = image_event or ((item.get("data") or {}).get("detections") or [None])[0]
    img = snapshot(det) if det else None
    stop = recheck(cam)  # after the snapshot: the camera may have been muted or turned off in the meantime
    if stop:
        return stop
    prio, values = loud_priority() if priority is None else priority, details(item)
    result = pushover(words("TITLE", **values), words("TEXT", **values), img, prio, LINK or None)
    log(f"alert {cam}: {result} ({'quiet' if prio < 0 else 'loud'}, snapshot {'yes' if img else 'no'})")
    return result


def process(items, state, retry_at, configured):
    now = time.time()
    handled, last_sent = state["handled"], state["last_sent"]
    changed, by_camera = False, {}
    for item in items:
        rid = item.get("id")
        if not rid or rid in handled or not matching(item):
            continue
        end = item.get("end_time")
        if end is not None and end < now - FRESH:
            continue
        if not zone_filter(item, configured):
            continue
        by_camera.setdefault(item["camera"], []).append(item)
    for cam, group in by_camera.items():
        group.sort(key=lambda i: i.get("start_time") or 0, reverse=True)
        if now - last_sent.get(cam, 0) < COOLDOWN:
            result = "cooldown"
        elif now < retry_at.get(cam, 0):
            continue
        else:
            # Quiet when a loud follow-up (or its loud fallback) will come; loud otherwise.
            follow = AI and any(isinstance(v, str) and EVENT_ID.fullmatch(v)
                                for v in ((group[0].get("data") or {}).get("detections") or []))
            result = send_review(group[0], priority=QUIET_PRIORITY if follow else None)
            if result == "unsure" and not follow:
                if group[0]["id"] not in state.get("unsure", []):  # once more, in 30 s; then it counts as sent
                    state["unsure"] = (state.get("unsure", []) + [group[0]["id"]])[-20:]
                    retry_at[cam] = now + 30
                    continue
            if result in ("sent", "unsure") and follow:  # the loud one follows either way
                queue_followup(group[0], state, now)
        if result == "retry":
            retry_at[cam] = now + 30
            continue
        if result in ("sent", "unsure"):
            last_sent[cam] = now
        for item in group:
            handled[item["id"]] = now
        changed = True
        save_state(state)  # before the next camera, so a restart can't send this one again
    current = {item.get("id") for item in items}
    for rid in [r for r, at in handled.items() if r not in current and at < now - 3600]:
        del handled[rid]
        changed = True
    if changed:
        save_state(state)


# --- step 2: the loud follow-up --------------------------------------------------------------------------------------

def queue_followup(item, state, now):
    data = item.get("data") or {}
    ids = [v for v in (data.get("detections") or []) if isinstance(v, str) and EVENT_ID.fullmatch(v)][:4]
    if not ids:
        return
    review = {"camera": item["camera"], "start_time": item.get("start_time") or now,
              "data": {"objects": list(set(data.get("objects") or []) & LABELS),
                       "sub_labels": [v for v in data.get("sub_labels") or [] if isinstance(v, str)],
                       "detections": ids}}
    # An unfinished follow-up of the same camera is kept: its first notice was quiet, so replacing it would mean that
    # alert never makes a sound.
    state["pending"][item["id"]] = {"camera": item["camera"], "events": ids, "created": now, "next_check": now,
                                    "review": review}


def send_followup(item, description):
    review, cam = item["review"], item["camera"]
    stop = recheck(cam)
    if stop:
        return stop
    img = snapshot(item.get("image_event") or item["events"][0])
    stop = recheck(cam)  # the snapshot can take a few seconds; read the settings again
    if stop:
        return stop
    values = dict(details(review), description=description)
    result = pushover(words("AI_TITLE", **values), words("AI_TEXT", **values), img, loud_priority(), LINK or None)
    log(f"AI follow-up {cam}: {result} (snapshot {'yes' if img else 'no'})")
    return result


def find_description(item, budget):
    """Look for the AI text on the pending events. Returns (text or None, lookups left)."""
    ids = item["events"]
    offset = item.get("cursor", 0) % len(ids)
    for eid in ids[offset:] + ids[:offset]:
        if budget <= 0:
            break
        budget -= 1
        item["cursor"] = (item.get("cursor", 0) + 1) % len(ids)
        try:
            event = get("/api/events/" + eid, timeout=2)
        except Exception:
            continue
        if event.get("camera") != item["camera"] or event.get("label") not in LABELS:
            continue
        item["image_event"] = eid
        value = (event.get("data") or {}).get("description")
        if isinstance(value, str) and value.strip():
            item["description"] = " ".join(value.split())[:600]
            return item["description"], budget
    return None, budget


def process_followups(state, configured):
    """One camera's trouble never stops another's alert, and every delivery is saved at once, so a restart can't send
    it twice."""
    budget, started = 2, time.monotonic()
    # Longest-waiting first, so a few cameras without a description yet can't use up every lookup.
    for rid, item in sorted(state["pending"].items(), key=lambda p: p[1].get("next_check", 0)):
        if time.monotonic() - started > PASS_BUDGET:
            break  # new alerts come first; the rest keep their place for the next round, a few seconds later
        try:
            changed, budget = process_pending(rid, item, state, configured, budget)
        except Exception as e:
            log(f"follow-up error ({type(e).__name__})")
            item["next_check"] = time.time() + 30
            changed = True
        if changed:
            save_state(state)


def process_pending(rid, item, state, configured, budget):
    """One pending alert. Returns (state changed, description lookups left)."""
    pending, now, cam = state["pending"], time.time(), item["camera"]
    if now - item["created"] > FOLLOWUP_TTL or silenced(cam):
        if now - item["created"] > FOLLOWUP_TTL:
            log(f"AI follow-up {cam}: gave up after {FOLLOWUP_TTL}s")
        del pending[rid]
        return True, budget
    if now < item.get("next_check", 0):
        return False, budget
    due = not AI or now - item["created"] >= AI_WAIT
    if not due and not item.get("description") and budget <= 0:
        return False, budget  # no lookups left this round; it keeps its place in the queue
    # The zone check already passed when this was queued. Here it only narrows the events to those in the zone;
    # a failed lookup or a zone edited since then does not cancel the alert.
    if configured.get(cam) and zone_filter(item["review"], configured):
        item["events"] = item["review"]["data"]["detections"]
        if item.get("image_event") not in item["events"]:
            item.pop("image_event", None)
            item.pop("description", None)
    description = item.get("description")
    if AI and not description:
        # At the deadline, always look one last time before falling back.
        description, left = find_description(item, len(item["events"]) if due else budget)
        budget = budget if due else left
    item["next_check"] = now + 3
    if not description and not due:
        return True, budget
    if description:
        result = send_followup(item, description)
    else:
        result = send_review(item["review"], item.get("image_event"))
        log(f"AI follow-up {cam}: no description in time, loud fallback {result}")
    # "unsure" is tried once more, not for half an hour: a second sound is better than none, sixty are not.
    if result == "retry" or result == "unsure" and not item.get("unsure"):
        item["unsure"] = item.get("unsure") or result == "unsure"
        item["next_check"] = time.time() + 30
        return True, budget
    del pending[rid]
    return True, budget


# --- cameras that stop sending video ---------------------------------------------------------------------------------

def check_cameras(state):
    try:
        cams = get("/api/stats").get("cameras", {})
    except Exception:
        return
    now = time.time()
    if not controls_usable():
        return  # can't tell a camera that was turned off from a broken one
    for cam, s in cams.items():
        if cam in MUTED or cam in CONTROL["privacy"]:
            state.pop(cam, None)  # off on purpose, not offline
            continue
        fps = s.get("camera_fps") or 0
        st = state.setdefault(cam, {"down_since": None, "alerted": False})
        values = {"camera": pretty(cam), "time": datetime.now(TZ).strftime(TIME_FORMAT)}
        if fps > 0:
            if st["alerted"] and recheck(cam) is None:
                if pushover(words("ONLINE_TITLE", **values), words("ONLINE_TEXT", **values)) == "retry":
                    continue
                log(f"camera {cam} back online")
            st.update(down_since=None, alerted=False)
        else:
            st["down_since"] = st["down_since"] or now
            # Paused or muted: keep tracking, and tell the owner once the pause or mute is over.
            if not st["alerted"] and now - st["down_since"] >= OFFLINE_AFTER and recheck(cam) is None:
                if pushover(words("OFFLINE_TITLE", **values), words("OFFLINE_TEXT", **values)) != "retry":
                    st["alerted"] = True
                    log(f"camera {cam} offline")


# --- running ---------------------------------------------------------------------------------------------------------

def run():
    state, retry_at, cam_state = load_state(), {}, {}
    next_cam_check, zones = 0, None if REQUIRE_ZONE else {}
    load_control()
    log(f"started: AI follow-up {'on' if AI else 'off'}, pause/mute feed {'on' if CONTROL_URL else 'off'}, "
        f"cooldown {COOLDOWN}s")
    while True:
        refresh_control()
        try:
            since = time.time() - WINDOW
            items = get(f"/api/review?severity=alert&after={since:.0f}&limit=500")
            if REQUIRE_ZONE and (items or state["pending"]):
                try:
                    zones = alert_zones()
                except Exception:
                    if zones is None:  # never read since the start: can't tell which zones count yet
                        raise
            if items or state["pending"]:
                process(items, state, retry_at, zones)
        except urllib.error.URLError as e:
            log(f"frigate not reachable ({type(e).__name__})")
        except Exception as e:
            log(f"error ({type(e).__name__}: {e})")
        # Runs even when Frigate did not answer: a quiet notice still owes its loud one.
        process_followups(state, zones or {})
        if UNSAVED["state"]:
            save_state(state)
        if CONTROL["unsaved"]:  # also while the feed is down
            save_control()
        if OFFLINE_AFTER and time.time() >= next_cam_check:
            check_cameras(cam_state)
            next_cam_check = time.time() + 30
        time.sleep(POLL)


def test():
    img = None
    try:
        load_control()
        refresh_control()
        for event in get("/api/events?limit=20&has_snapshot=1"):
            if controls_usable(event["camera"]) and not silenced(event["camera"]):
                img = snapshot(event["id"])
                break
    except Exception:
        pass
    ok = pushover("Camera alerts: test", "If you can see this, camera alerts work.", img, 0, LINK or None) == "sent"
    print(f"test sent (snapshot {'yes' if img else 'no'})" if ok else "test failed")
    return 0 if ok else 1


if __name__ == "__main__":
    if not TOKEN or not USER:
        common.fail("PUSHOVER_TOKEN and PUSHOVER_USER are needed")
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    sys.exit(test() if "--test" in sys.argv else run())
