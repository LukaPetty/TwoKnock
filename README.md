# TwoKnock

**Two-step phone alerts for Frigate: a quiet notice first, then a loud one with an AI description.**

This is an independent project. It is not affiliated with or endorsed by Frigate or Pushover.

When [Frigate](https://frigate.video) sees a person, you get two knocks:

1. **A quiet notice right away.** As soon as Frigate reports a person, you get a silent notification with a snapshot.
2. **A loud alert with an AI description.** When the description is ready ("A person in a red top walks up the driveway."), a second notification makes a sound. If the AI is late or broken, a plain loud alert goes out instead, so a slow model never means a missed sound.

The AI part is optional. Without it you get one loud alert with a snapshot.

> **Please read this first**
>
> - This is a hobby project, **not a security system** and not a substitute for an alarm. Alerts can be late or missing: Frigate, your network, your phone, Pushover or this program can fail.
> - **AI descriptions can be wrong.** They can miss a person, describe the wrong thing or make something up. Look at the picture.
> - **Snapshots leave your home.** Every alert, with its picture and text, goes through [Pushover](https://pushover.net), an outside service. If you point the AI part at a cloud model, pictures go there too.
> - Tell the people you live with, and follow the rules about cameras where you live.

## What is in here

| File | What it does |
| --- | --- |
| `alerts.py` | Watches Frigate and sends the alerts. Python only, nothing to install. |
| `describe.py` | Optional. Makes the AI descriptions with a vision model of your choice. |
| `common.py` | Settings and checks that both use. |
| `settings.env.example` | Example settings with invented camera names. |
| `examples/` | The Frigate settings for the AI part, and two systemd service files. |
| `tests/` | Tests that use fake servers on your own machine. |

## How this differs from what Frigate already does

Frigate has a lot of this built in. Try that first; it may be all you need. According to the Frigate 0.18.4 documentation:

- **[Notifications](https://docs.frigate.video/configuration/notifications/)**: Frigate sends alerts to browsers and to its web app on your phone. They need a secure (https) address and a registered device, and only Chrome shows pictures in them.
- **[Review summaries](https://docs.frigate.video/configuration/genai/genai_review/)**: Frigate can have an AI write a title and short summary of an alert. They are requested when the activity has ended, and Frigate's own notifications show them.
- **[Object descriptions](https://docs.frigate.video/configuration/genai/genai_objects/)**: Frigate can have an AI describe each tracked object, from pictures of its `detect` stream or one snapshot. The AI part here plugs into this feature.

What this project does differently:

- It uses Pushover, so Frigate does not have to be reachable from outside your home.
- One quiet notice, then one loud alert, with a loud fallback after a set time.
- The description is asked for early, while the person is still there, and uses pictures from the full-size camera stream, cut out around the person and following them as they move.
- The prompt asks for one short, plain sentence and tells the model to leave out what it can't see. If the person is small in the picture, the model is first asked whether there is a person at all.

Other projects send Frigate alerts to phones too, some with AI text, for example [frigate-notify-plus](https://github.com/izerok/frigate-notify-plus) and [frigate-notifications](https://github.com/ConnorsApps/frigate-notifications). Compare them before you choose.

## What you need

- Frigate. This was used with version **0.18.4** only. Snapshots must be on, and people must count as *alerts* in Frigate's review settings.
- Python 3.9 or newer (tested with 3.14 on Linux only).
- A Pushover account, its phone app, and an application token from their site.
- For the AI part: Pillow, and a server with a vision model that speaks the OpenAI chat format (`/v1/chat/completions` with pictures). Many local model servers do.

The programs use Frigate's port 5000 and, for the AI part, go2rtc's port 1984. **Neither asks for a password.** Keep both reachable from the same machine only, never from the internet.

## Set up the alerts

```sh
cp settings.env.example settings.env
mkdir -m 700 secrets
# put your Pushover application token in secrets/pushover_token and your user key in secrets/pushover_user
chmod 600 settings.env secrets/*

set -a; . ./settings.env; set +a
python3 alerts.py --test     # sends one real test alert, with a recent snapshot if there is one
python3 alerts.py            # runs until you stop it
```

On its very first start, TwoKnock may also alert about people seen in the last 5 minutes.

To keep it running, see `examples/twoknock-alerts.service`. It runs as its own user with few rights.

## Set up the AI descriptions (optional)

1. Start your vision model server.
2. In `settings.env`, set `VISION_URL` (up to and including `/v1`), `VISION_MODEL` and `ALERT_AI=1`.
3. Install Pillow (`python3 -m pip install -r requirements.txt`, best in a virtual environment) and start the service: `python3 describe.py`
4. Merge the settings in `examples/frigate.yml` into Frigate's config and restart Frigate.
5. Restart `alerts.py`.

Good to know:

- **Ask early.** `after_significant_updates` makes Frigate ask while the person is still there. A smaller number asks sooner, with less to see. If Frigate asks more than 10 seconds after the event started, only Frigate's own small pictures are used.
- **Frigate in Docker.** Inside a container, `127.0.0.1` is the container itself. Either give Frigate host networking, or let `describe.py` listen on an address the container can reach. That needs `DESCRIBE_HOST` and `DESCRIBE_KEY`, and a firewall rule that lets only Frigate in is wise.
- **Stream names.** Sharp pictures come from the go2rtc stream with the same name as the camera. If yours differ, set `GO2RTC_STREAMS`.
- **Leave Frigate's review summaries off** when `describe.py` is its description provider. They use the same provider role, and `describe.py` refuses them.
- Frigate's own prompt is not used. The prompt is in `describe.py`. It is English, and so are the checks on the answer, so descriptions in another language need code changes.
- If the model fails, `describe.py` gives Frigate an error instead of a made-up text, and the loud plain alert goes out.

## All settings

Settings are environment variables. `1` means on and `0` means off. A wrong value stops the program with a message instead of being ignored.

### Both programs

| Setting | Default | Meaning |
| --- | --- | --- |
| `FRIGATE_URL` | `http://127.0.0.1:5000` | Where Frigate's API is. |
| `ALERT_CONTROL_URL` | off | Optional pause, mute and privacy feed; see below. |

### Alerts

| Setting | Default | Meaning |
| --- | --- | --- |
| `PUSHOVER_TOKEN` or `PUSHOVER_TOKEN_FILE` | needed | Your Pushover application token, or a file that holds it. |
| `PUSHOVER_USER` or `PUSHOVER_USER_FILE` | needed | Your Pushover user key, or a file that holds it. |
| `ALERT_AI` | `0` | `1`: quiet notice first, loud description after it. `0`: one loud alert. |
| `ALERT_AI_WAIT_SECONDS` | `90` | How long to wait for the description before the loud plain alert (10 to 1200). |
| `ALERT_TIME_ZONE` | `UTC` | For the time in alerts and for quiet hours, such as `Europe/London`. |
| `ALERT_TIME_FORMAT` | `%H:%M` | How the time looks. `%I:%M %p` gives 09:30 PM. |
| `ALERT_LABELS` | `person` | Frigate labels that alert, with commas. The AI part only describes people. |
| `ALERT_COOLDOWN_SECONDS` | `120` | After an alert, new events on the same camera stay silent this long. |
| `ALERT_QUIET_HOURS` | off | Such as `22:00-07:00`. Alerts still arrive, without a sound. |
| `ALERT_MUTED_CAMERAS` | none | Cameras that never alert, with commas. |
| `ALERT_REQUIRE_ZONE` | `0` | `1`: a camera that has zones in Frigate only alerts when the person was in one of them. |
| `CAMERA_OFFLINE_SECONDS` | `180` | Say so when a camera sends no video for this long. `0`: never. |
| `ALERT_POLL_SECONDS` | `3` | How often to ask Frigate for news. |
| `ALERT_LINK_URL` | none | A link that opens from the alert. |
| `ALERT_LINK_TITLE` | `Open Frigate` | The text of that link. |
| `ALERT_TITLE`, `ALERT_TEXT` | `{what} at {camera}`, `{time}{names}` | Words of the plain alert. |
| `ALERT_AI_TITLE`, `ALERT_AI_TEXT` | `{what} at {camera} · AI`, `{time} · AI: {description}` | Words of the alert with a description. |
| `ALERT_OFFLINE_TITLE`, `ALERT_OFFLINE_TEXT` | `{camera} is offline`, `No video for a few minutes. Check its power and network.` | Words when a camera stops. |
| `ALERT_ONLINE_TITLE`, `ALERT_ONLINE_TEXT` | `{camera} is back online`, `Video is coming in again.` | Words when it is back. |

`{names}` is filled when Frigate recognised someone. In `settings.env`, put quotes around values with spaces.

The record of sent alerts is kept in the folder `state`, or in systemd's own folder for the service.

### AI descriptions

| Setting | Default | Meaning |
| --- | --- | --- |
| `VISION_URL` | needed | Your model server, up to and including `/v1`. |
| `VISION_MODEL` | needed | The model's name on that server. |
| `VISION_KEY` or `VISION_KEY_FILE` | none | The key for that server, if it wants one. |
| `VISION_TIMEOUT_SECONDS` | `35` | Time limit for one question. One event can take more than one question. |
| `VISION_EXTRA_BODY` | `{}` | Extra fields for the request, as JSON. Useful to turn off a model's thinking, or to change `max_tokens`. |
| `GO2RTC_URL` | `http://127.0.0.1:1984` | Where the full-size pictures come from. |
| `GO2RTC_STREAMS` | none | `camera:stream` pairs with commas, for streams with another name than the camera. |
| `PICTURE_COUNT` | `3` | Sharp pictures per event, 1.25 seconds apart (0 to 6). `0`: only Frigate's own pictures. |
| `PERSON_CHECK` | `1` | Ask first whether there is a person when they are small in the picture. |
| `CAMERA_HORIZONS` | none | `camera:height` pairs with commas; see below. |
| `DESCRIBE_HOST` | `127.0.0.1` | Address to listen on. Anything but this machine needs `DESCRIBE_KEY`. |
| `DESCRIBE_PORT` | `11436` | Port to listen on. |
| `DESCRIBE_KEY` or `DESCRIBE_KEY_FILE` | none | Key that Frigate must send, at least 24 characters. |

**Camera horizons.** On a camera that looks along a path, people get smaller as they walk away. The horizon is the height in the picture where the feet of someone very far away would be: `0` is the top, `1` the bottom. With `driveway:0.12` the cutout shrinks and grows with the person. Without it the cutout keeps one size, which is fine for most cameras.

## Pausing, muting and privacy

**A camera that is turned off in Frigate never alerts**, with or without the feed. The programs ask Frigate each time. Until Frigate has said once which cameras are on, no alert goes out.

If you have a dashboard or script of your own, you can also offer a small feed and set `ALERT_CONTROL_URL` to it. It must answer with exactly these three fields:

```json
{"paused_until": 0, "muted": ["garage"], "privacy": ["porch"]}
```

`paused_until` is a Unix time in seconds; no alerts go out before it. `muted` cameras send no alerts. `privacy` cameras send no alerts, and no sharp pictures are taken from them for the AI. The feed is asked without a password, so keep it on the same machine.

When the feed is set but **can't be reached**, the program is careful:

- If the feed was **never read** (first start, or the saved copy is damaged), **no alerts go out** until it answers.
- If it was read before, the last known pause, mute and privacy settings stay in force, also after a restart. Alerts wait up to 60 seconds for the feed. After that they go out by those settings, but only for cameras that Frigate itself has just said are on.
- `describe.py` takes no sharp pictures while it can't read the feed. The pictures that Frigate itself sent are still described.

So a broken feed can cost you alerts. Leave it off if you don't need it.

## Keeping it safe

- Keys come from environment variables or files, and are never logged. Alert texts and descriptions are not logged either. Camera names and times are.
- `describe.py` listens on your own machine only. It won't start on another address without a key.
- It refuses to send pictures over plain `http://` to a public internet address, and warns for other addresses outside this machine. It does not follow redirects, so a model server can't pass your pictures or key on that way.
- It takes only pictures sent inside the request. It never fetches a picture from an address in a request.
- `DESCRIBE_KEY` travels unencrypted. Use it on a network you trust.
- `.gitignore` leaves out settings, keys, saved state and pictures. Still look at what you commit.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

They need Pillow. They use made-up pictures and fake servers on `127.0.0.1`, and send nothing anywhere.

## What has not been tested

This is a cleaned-up copy of alerts that run in one home. The tests pass, but this copy has not been run against a real Frigate, Pushover or model. Not tested at all:

- other Frigate versions than 0.18.4, and other cameras and layouts
- Windows, macOS, other Python versions than 3.14, and running it inside Docker
- how well descriptions work with other models, at night, or for labels other than `person`
- the systemd files on a live system (only their syntax was checked)
- a vision server in the cloud

Part of a home AI called Myka. [How Myka fits together](https://github.com/LukaPetty/myka) shows the whole setup.

## License

[MIT](LICENSE)
