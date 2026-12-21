# Run it on your own machine

Three parts, and they are independent. Part 1 runs the detector on a video. Part 2
runs the project site on your laptop so the in-browser detector is real. Part 3 is
the optional Telegram / n8n alert chain. You can stop after part 1 and everything
in the project still works.

The commands below are **Windows + PowerShell**, because that is the machine this
was written for. macOS and Linux are at the [end](#macos-and-linux).

Nothing here needs a GPU, the dataset, or a download of the model. The trained
checkpoint (`weights/best.pt`, 5.4 MB) and the in-browser model
(`site/assets/model/best.onnx`, 9.8 MB) both ship in the repository.

## If you read nothing else

From the repository root in PowerShell, after the `winget` lines for Git and
Python below, in a fresh PowerShell window:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\start_local.py --pipeline
```

The last line checks the machine, runs the detector on the clip in the repo, then
prints the site URL to open (`http://127.0.0.1:8000/app.html`). Stop there if you
only need the detector. Part 3 (n8n) is separate and optional.

---

## What you need

| Thing | Needed for | How to check |
| --- | --- | --- |
| Git for Windows | getting the code | `git --version` |
| Python 3.10 – 3.12, 64-bit | parts 1 and 2 | `py -3 --version` |
| Docker Desktop | part 3 only | `docker version` |
| Node.js 20 LTS or newer | part 3 only (two helper scripts) | `node -v` |
| ~2 GB of disk | the Python environment | — |

Install what you are missing with `winget` (it ships with Windows 10/11):

```powershell
winget install --id Git.Git -e
winget install --id Python.Python.3.12 -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id Docker.DockerDesktop -e     # part 3 only, then reboot
```

Close and reopen PowerShell after installing, or the new commands are not on
`PATH` yet.

Put the project **outside OneDrive** (for example `C:\Users\you\projects\`).
OneDrive locks files while it syncs, and `pip install` then fails with a
permission error that reads like a Python problem and is not one.

---

## 0. Get the code

```powershell
cd $HOME
New-Item -ItemType Directory -Force projects | Out-Null
cd projects
git clone https://github.com/MohamedMahmoud1-alt/drowning-detection.git
cd drowning-detection
```

Everything below runs **from the repository root**, that is the `drowning-detection`
folder. Scripts in this project use paths relative to it; running them from
somewhere else is the most common way to get "file not found" for a file that is
right there.

---

## 1. The detection pipeline

### 1.1 Check Python

```powershell
py -3 --version
```

`Python 3.12.7` and similar is what you want. Two failures to recognise:

- **`py` is not recognised.** Python is not installed, or was installed without the
  launcher. Install it with the `winget` line above (or python.org, and tick *Add
  python.exe to PATH*), then reopen PowerShell.
- **`python` opens the Microsoft Store.** That is the Windows stub, not Python. Use
  `py -3` instead, or install real Python as above.

If you have several versions, `py -3.12 -m venv .venv` pins the one you want.

### 1.2 Create the environment and install

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

That is three to five minutes. Notes on the two lines that matter:

- **Call `.\.venv\Scripts\python.exe` directly instead of activating the venv.**
  Activation is the step that fails on Windows: `.\.venv\Scripts\Activate.ps1` is
  blocked by the default execution policy with *"running scripts is disabled on
  this system"*. You can either run
  `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` first and then
  activate, or skip activation entirely and use the path above. The path always
  works, and it cannot install into the wrong interpreter.
- **The `--index-url .../cpu` line is deliberate.** Plain `pip install torch` on
  Windows pulls the CUDA build, about 2.5 GB, to run on a GPU you may not have.
  The CPU build is a few hundred MB and is what the numbers in part 1.3 were
  measured on. If you do have an NVIDIA GPU and want to use it, install torch from
  the default index instead and skip `--index-url`; the pipeline picks CUDA up by
  itself and says so on the first frame.

### 1.3 Run it on the clip that is in the repository

```powershell
.\.venv\Scripts\python.exe src\run_demo.py --weights weights\best.pt --source site\assets\demo_clip.mp4 --output outputs\demo.mp4 --report outputs\demo_report.json
```

A ten-second pool clip, 300 frames, 880x496. It prints something like:

```
Telegram alerts: off
[ALERT] t=   0.97s  BOUNDARY_EXIT            swimmer #7  Swimmer #7 exited frame boundary.
...
Annotated video: outputs\demo.mp4
Report: outputs\demo_report.json
300 frames · 40.91 ms/frame · 21.4 FPS · 31 events
```

Open `outputs\demo.mp4`: every swimmer has a box and an ID, the HUD shows the
submersion clock, and the events in the report match the lines printed. That run
took **15 seconds** on one CPU core, at **41 ms per frame**.

What to expect on your laptop: the detector is YOLO26n at 640x640, and the cost is
almost all CPU inference. One core gives ~40 ms/frame; a normal 4-8 core laptop
lands around 15-40 ms/frame, so 25-60 FPS, and the bottleneck moves to the video
decode. It will not be slower than the number above unless the machine is busy.
No GPU is used unless you install a CUDA build of torch.

### 1.4 Your own video

```powershell
.\.venv\Scripts\python.exe src\run_demo.py --weights weights\best.pt --source "C:\videos\pool.mp4" --output outputs\pool.mp4 --report outputs\pool.json
```

- `--max-frames 300` stops after 300 frames, to try a long file quickly.
- `--display` watches it live in a window instead of only writing the file.
- `--source 0` uses the first webcam; `--source rtsp://...` uses a camera stream.
- `--conf 0.25` raises the threshold if you get boxes on splashes and reflections.
- `--no-alerts` keeps Telegram off even when the variables in part 3 are set.

Footage that is not already 30 FPS and a sane size should go through the ingest
tool first (`python scripts\video_ingest.py --help`, and `docs/INGEST.md`).

### 1.5 One command that checks the machine and runs the above

```powershell
.\.venv\Scripts\python.exe scripts\start_local.py --pipeline
```

It checks the interpreter, the dependencies, the two model files and Docker, runs
the pipeline on the demo clip, then starts the site from part 2 and prints the URL
to open. It installs nothing and downloads nothing. Without `--pipeline` it only
checks and serves the site; with `--no-serve` it only checks.

---

## 2. The site, on your own machine

`site/` is a static page that runs the exported model **in the browser** with
onnxruntime-web. It has to be served over HTTP: double-clicking
`site\app.html` fails with *"The model could not be loaded"*, because the browser
refuses to fetch the model from a `file://` page. That is not a bug you can work
around with a setting; serve it.

```powershell
.\.venv\Scripts\python.exe scripts\start_local.py
```

It prints:

```
Serving site/ on http://127.0.0.1:8000
  detector page:  http://127.0.0.1:8000/app.html
  project page:   http://127.0.0.1:8000/index.html
```

Open **<http://127.0.0.1:8000/app.html>** in Chrome or Edge, then:

1. Click the **Your clip** tab at the top.
2. **Choose a file** and pick `site\assets\demo_clip.mp4` from the repository.
3. Switch on **Run the detector**. The first time, the page fetches the 9.8 MB
   model and the 21 MB WASM runtime from the local server, so give it 10-30
   seconds; the status line says it is still loading rather than looking hung.
4. Boxes appear on the video, and the chip next to the switch shows the real
   readout for this machine, not the recorded run's: on the single-core machine
   this was written on it read `wasm · 4.6 fps · 219 ms · 6 boxes`, and a normal
   laptop reads several times faster.
5. **CPU / GPU / Auto** next to it picks the backend. `GPU` needs a browser with
   WebGPU (recent Chrome or Edge); on integrated graphics it is often *slower*
   than CPU, and on a browser without WebGPU it says so instead of pretending.
   `Auto` tries GPU first and falls back.

Only the **Your clip** and **Device camera** tabs run the model on your machine.
The recorded run, pool view, incident log and escalation drill are the project's
recorded and simulated data, which is what the page says on each panel. **Device
camera** asks the browser for camera permission and says so when there is no
camera to give it.

`start_local.py` sends the two headers `site/vercel.json` sends in production
(`Cross-Origin-Opener-Policy`, `Cross-Origin-Embedder-Policy`). With them the
browser is cross-origin isolated and the WASM runtime uses several threads.
Without them the detector still runs, on one thread: that is the fallback, and it
is why `python -m http.server 8000 --directory site` also works, only slower.

### Port already in use

`start_local.py` moves to the next free port by itself and prints the URL it used,
so read that line. If you are serving with something else and 8000 is taken:

```powershell
netstat -ano | findstr :8000      # last column is the PID
taskkill /PID <pid> /F
```

Ports that Windows itself uses: 5000 (AirPlay-era services), 5357, and sometimes
8080 or 3000 from other dev tools. If the browser cannot connect at all, check the
URL line: a different port than you typed is the usual reason.

---

## 3. The n8n alert chain (optional)

This is what turns an event into a Telegram photo with an "I'm responding" button,
an escalation if nobody taps it, a row in a Google Sheet and a closing email. The
workflow needs a real Postgres, so Docker is the supported path.

**Skip this entirely if you only need the detector.** With `N8N_WEBHOOK_URL`
unset the pipeline is a no-op towards n8n and behaves exactly as in part 1.

### 3.1 Docker Desktop must be running

Start it from the Start menu and wait until it says **Engine running**. Then:

```powershell
docker version
```

If that prints a client and a server section, you are ready. *"error during
connect ... dockerDesktopLinuxEngine: The system cannot find the file specified"*
means Docker Desktop is not running yet. The first launch may ask you to accept a
licence, sign in, or enable the WSL 2 backend and reboot; do that once.

### 3.2 Telegram: the bot and two chat ids

1. Message [@BotFather](https://t.me/BotFather), send `/newbot`, keep the token.
2. Send your new bot a message from the phone that will act as the lifeguard, and
   another from your own account, then read both chat ids:

   ```powershell
   Invoke-RestMethod "https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates" |
     ForEach-Object { $_.result } | ForEach-Object { $_.message.chat.id }
   ```

   A bot cannot write to a chat it has never been spoken to in, so this step is
   not optional. In PowerShell `curl` is an alias for `Invoke-WebRequest` and does
   not take `curl`'s flags; use `Invoke-RestMethod` as above, or `curl.exe`.

### 3.3 Fill in `.env`

```powershell
cd integrations\n8n\deploy
Copy-Item env.template .env
notepad .env
```

Six values must be set before anything starts:

| Line in `.env` | What goes there |
| --- | --- |
| `LIFEGUARD_CHAT_ID` | the lifeguard's chat id from 3.2 |
| `SUPERVISOR_CHAT_ID` | your own chat id from 3.2 |
| `SUPERVISOR_EMAIL` | where the escalation and closing report go |
| `ACK_SIGNING_SECRET` | `node -e "console.log(require('crypto').randomBytes(32).toString('base64url'))"` |
| `N8N_ENCRYPTION_KEY` | `node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"` |
| `TELEGRAM_BOT_TOKEN` | the same bot token as above. n8n sends with it; the poller needs it to collect the button taps |

Windows has no `openssl` in PowerShell, hence the two one-liners. Keep
`N8N_ENCRYPTION_KEY` somewhere: if it changes after you attach credentials, n8n
cannot decrypt them and all four have to be entered again.

`ESCALATION_WINDOW_SEC` stays at **15**. It is not 8 for a reason, explained in
[`deploy/README.md`](../integrations/n8n/deploy/README.md).

### 3.4 Start it

One PowerShell entry point does the checks, starts everything, waits for it and
imports the workflow:

```powershell
cd integrations\n8n\deploy
powershell -ExecutionPolicy Bypass -File .\up.ps1
```

`-ExecutionPolicy Bypass` is needed because a fresh Windows profile refuses to run
a downloaded `.ps1` at all. It applies to that one invocation only.

The first run does nothing but create `deploy\.env` from the template and list
what to fill in. Fill it in as in 3.3 and run it again. It then names any value
still empty, checks that Docker Desktop is running and that the port is free,
starts **three containers** with `docker compose` (n8n, Postgres, and the Telegram
poller), waits for `/healthz`, imports and activates the workflow, and prints what
is left to do. Re-running it is safe.

If `node` is missing or the import cannot authenticate, the workflow can always be
imported by hand: **n8n -> Workflows -> Import from File ->
`workflows\drowning-incident-alert.json`**. The automatic import uses
`N8N_API_KEY` from **Settings -> n8n API -> Create an API key**, or
`N8N_EMAIL` + `N8N_PASSWORD` for the owner account.

Manual equivalent, if you would rather see each step:

```powershell
docker compose up -d
docker compose ps            # n8n, postgres and poller, all Up
node import-workflow.mjs
```

`up.sh` in the same directory is the macOS and Linux twin of `up.ps1`; the two do
the same checks and print the same next steps. On Windows, use `up.ps1`.

The full kit, including what each container does and how to read its logs, is
[`integrations/n8n/deploy/README.md`](../integrations/n8n/deploy/README.md).

### 3.5 Attach the four credentials

In the n8n editor, open the workflow and double-click each node; the dropdown is
in the node's credential field, and every node carries a note naming its own
credential. Full table in
[`deploy/README.md`](../integrations/n8n/deploy/README.md) step 5:

| Credential | Used by | What it needs |
| --- | --- | --- |
| Postgres `drowning-ledger` | every `Ledger:` node | host `postgres`, db/user/password `n8n` |
| Telegram `drowning-bot` | every `Telegram:` node | the bot token |
| Google Sheets `drowning-sheets` | the two `Sheets:` nodes | OAuth2 client, redirect `<WEBHOOK_URL>rest/oauth2-credential/callback` |
| Gmail `drowning-mail` | the closing report | same OAuth2 client, send permission |
| Gemini header auth | the two `Gemini:` nodes | header `x-goog-api-key`, your key |

Also create the sheet (one tab `Incidents`, header row in row 1, exact column names
in the deploy README) and put its id in `DROWNING_SHEET_ID`.

### 3.6 Smoke test

```powershell
node smoke-test.mjs
```

It posts one synthetic incident and prints what you should see, in order: the
Telegram photo with the button, the sheet row `OPEN`, and either the acknowledgement
or, after `ESCALATION_WINDOW_SEC`, the supervisor escalation. If the photo looks
like a single pixel, that is expected: the test uses `site/assets/frame_01.jpg` when
it exists and an embedded 1x1 JPEG when it does not, and that file is not in the
repository. Nothing else about the chain changes.

### 3.7 The ACK button works without a public URL

The button is delivered by Telegram, and Telegram cannot reach `localhost`. The kit
solves that with the **poller** container: it collects the button taps and hands
them to n8n from inside the compose network. `up.ps1` starts it with the rest, and
`docker compose logs -f poller` shows each tap arriving.

If the poller is not running, the alert still arrives and the escalation still
fires, but the button spins forever. Start it with `docker compose up -d poller`.

A tunnel (`cloudflared tunnel --url http://localhost:5678`, or ngrok) is only
needed if you later move n8n to a host with a hostname and want Telegram to call it
directly. Then put the `https://...` URL into `.env` as `WEBHOOK_URL` with the
trailing slash, run `docker compose up -d` and re-activate the workflow. Leave
`WEBHOOK_URL` at `http://localhost:5678/` otherwise.

You do **not** need `integrations/n8n/ack_service/` for this. It is only for the
WhatsApp channel, which cannot send a button; the Telegram path signs and verifies
its own button in the workflow.

### 3.8 Point the pipeline at it

In the same PowerShell window, then run the detector as in part 1:

```powershell
$env:N8N_WEBHOOK_URL = "http://localhost:5678/webhook/drowning/incident"
$env:N8N_INCIDENT_SOURCE_ID = "pool_cam_01"
$env:N8N_POOL_LANES = "6"
$env:N8N_POOL_DEEP_END = "top"
.\.venv\Scripts\python.exe src\run_demo.py --weights weights\best.pt --source site\assets\demo_clip.mp4
```

Environment variables set like this last for that PowerShell window only. The
"lane 3 of 6, deep end" line in the alert is a guess from the box centre: set the
two pool variables from a frame you can see, and check one alert before trusting
it.

### 3.9 Stop, and start again

```powershell
docker compose stop        # keeps the database, the credentials and the key
docker compose up -d       # same state back
docker compose down -v     # full reset: ledger, credentials, encryption key
```

---

## The things people actually get wrong

| Symptom | Cause | Fix |
| --- | --- | --- |
| `py : The term 'py' is not recognized` | Python not installed, or no launcher | `winget install Python.Python.3.12`, reopen PowerShell |
| `python` opens the Microsoft Store | that is the Windows stub | use `py -3`, or install real Python |
| `running scripts is disabled on this system` | PowerShell execution policy on `Activate.ps1` | skip activation, call `.\.venv\Scripts\python.exe` directly |
| `ModuleNotFoundError: torch` (or `cv2`, `ultralytics`) | installed with the wrong Python | reinstall with `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` |
| `can't open file 'src\run_demo.py'` | wrong working directory | `cd` to the repository root first |
| `weights\best.pt` not found | you are not in the repo root, or the clone is incomplete | `git status`, then re-clone |
| `models\best.onnx` "missing" | `models/` is git-ignored: it is the ONNX *export* directory, not an input | nothing to do, the pipeline does not use it |
| `[WinError 10048]` or "port in use" | something already listens on the port | `netstat -ano | findstr :8000`, `taskkill /PID <pid> /F`, or another `--port` |
| Site loads, no boxes, "The model could not be loaded" | the page was opened from `file://` | serve it: `start_local.py`, or `py -3 -m http.server 8000 --directory site` |
| Boxes but 3-5 fps in the browser | single-thread WASM, or a slow machine | use `start_local.py` (sends the isolation headers), and try the CPU/GPU switch |
| `dockerDesktopLinuxEngine` error | Docker Desktop not running | start it, wait for "Engine running", `docker version` |
| `up.ps1` will not run, "running scripts is disabled" | PowerShell execution policy | run it as `powershell -ExecutionPolicy Bypass -File .\up.ps1` |
| Smoke test: 404 from the webhook | the workflow is not active | `node import-workflow.mjs`, or the toggle in the editor |
| Alert arrives, button spins forever | the poller is not running | `docker compose up -d poller`, see 3.7 |
| Alert photo is one pixel | `site/assets/frame_01.jpg` is not in the repo | expected, see 3.6 |
| Annotated video will not play | the writer uses MPEG-4 Part 2 (`mp4v`) in an `.mp4` container, which some Windows players reject | open it in VLC, or write `.avi` instead: `--output outputs\demo.avi` |

---

## What has been run, and where

The Windows commands above are the same operations as the ones that were tested,
translated to PowerShell; no Windows machine was available while writing this, so
the two Windows-only steps (creating the venv with `py -3`, and Docker Desktop)
are documented from their own error messages rather than from a run. Everything
else was executed on a clean clone:

- `pip install -r requirements.txt` into a fresh venv, then
  `src/run_demo.py` on `site/assets/demo_clip.mp4`: 300 frames, 41 ms/frame,
  21 FPS, 31 events, annotated MP4 written and decoded back.
- `python -m pytest tests integrations/n8n/tests`: 213 passed, 6 skipped.
- The site served locally two ways, then loaded in headless Chrome with the
  detector switched on and a clip loaded: `state: running`, boxes drawn on the
  canvas, no console errors. Also tested from `file://`, which fails exactly as
  described in part 2.
- `up.sh` (the macOS and Linux twin of `up.ps1`, same checks) with no `.env`, with
  an incomplete `.env`, and with its port already in use: it wrote the template,
  named the missing values, and told you to move to `N8N_PORT=5679`. Docker itself
  was not available on the machine used to write this, so the compose path was not
  started end to end, and `up.ps1` was not run on Windows here; it is documented
  from the kit and from the PowerShell error messages it guards against.

---

## macOS and Linux

Same three parts, same order. Differences only:

```bash
git clone https://github.com/MohamedMahmoud1-alt/drowning-detection.git
cd drowning-detection
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt      # Linux: add the CPU index for torch
.venv/bin/python src/run_demo.py --weights weights/best.pt \
    --source site/assets/demo_clip.mp4 --output outputs/demo.mp4 --report outputs/demo.json
.venv/bin/python scripts/start_local.py                  # http://127.0.0.1:8000/app.html
```

- On Linux, `pip install torch` from PyPI pulls the CUDA wheels as well; use
  `--index-url https://download.pytorch.org/whl/cpu` first if there is no NVIDIA GPU.
- The venv is `.venv/bin/` rather than `.venv\Scripts\`, and `python3` rather than `py -3`.
- Part 3 is the same kit: `up.sh` instead of `up.ps1`, no execution-policy flag, and
  `openssl rand -hex 32` is available for `N8N_ENCRYPTION_KEY`.
- To find what holds a port: `lsof -i :8000` (macOS and Linux), then `kill <pid>`.
