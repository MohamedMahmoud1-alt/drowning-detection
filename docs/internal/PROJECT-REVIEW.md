# Project review

An audit of this repository: what holds up, what does not, and what was done about
each problem. It was written by reading the code and the artifacts rather than the
README, and every claim below is tied to a file you can open.

Scope note: a separate review branch owns `integrations/n8n/**`,
`src/incident_emitter.py` and `src/ack_tokens.py`. Findings in those files are
recorded here under [Reported to the n8n review](#reported-to-the-n8n-review) and
were deliberately not changed on this branch, so the two branches stay mergeable.

## Verdict

The engineering is better than the results. The pipeline is honestly built, the
docs mostly refuse to overclaim, and the numbers in the README trace to artifacts
that actually contain them. The weak points are the detector (which the docs
already admit), a second stale copy of the pipeline inside the notebook, the
licence and provenance of the data, and a handful of real bugs in the plumbing
between the detector and the outside world. Six of those bugs are fixed here with
a test each.

What a reader should not take away: that this is close to deployable. It is not.
Alarm-level precision and recall have never been measured, and on the project's own
benchmark clip no alarm of any severity fired.

---

## Strengths

Each of these was checked against the file that produces it.

**1. Every headline number in the README is real.** I re-derived the whole results
table from the artifacts. `results/model_summary.json` contains 2,561,683
parameters, a 5,407,685-byte checkpoint, and best-epoch metrics of P 0.400 / R 0.477
/ mAP@50 0.349 / mAP@50-95 0.160; `results/training_results.csv` row 5 carries
exactly those, and row 10 carries the "final epoch" row the README quotes.
`results/realtime_report_test_pool.json` contains 19.69 ms mean, 20.94 ms p95,
53.2 FPS, 524 frames, 76 raw ByteTrack IDs, 37 canonical swimmers and 8 rejected
noise tracks. Its `events` list is 54 entries: 29 `BOUNDARY_EXIT`, 14
`SURFACED_RECOVERY`, 11 `SUBMERSION_START` — which is exactly the README's "0
warnings, 0 critical alarms" claim, and it is true. `weights/best.pt` is
5,407,685 bytes on disk, matching `docs/DATA.md`.

**2. The derived-event corpus is documented to the event.** `docs/EVENT_ANNOTATION.md`
claims 320 events, 82 of them `strong`; `results/derived_event_summary.json` says
320 and 82. Its per-cue counts (152 `translation_stop`, 118 `area_collapse`, 82
`disappearance`), its per-split counts (202 / 47 / 43 / 28), its 54
`absent_to_clip_end`, and its corpus totals (62 videos, 91 segments, 48,070 frames,
288 kept tracks) all match. `split_check.ok` is `true`, so the video-grouped split
is internally consistent — no video appears in two splits. That is a leak-free
split done properly, and it is verified, not asserted.

**3. The evaluation document says what it did not measure.** `docs/EVALUATION.md`
carries an explicit "Not measured" list, notes that the confusion matrix was taken
at `conf 0.25` while the pipeline runs at `0.18`, and states plainly that the
temporal layer's ability to filter false positives is design intent rather than a
measurement. The README opens with a "not a safety product" banner. This is the
single hardest thing to get right in a project like this, and it is right.

**4. The alerting path cannot slow the video loop.** `src/alerts.py` and
`src/incident_emitter.py` both push to a bounded queue drained by a daemon thread,
with a drop-oldest policy. Neither raises into the pipeline. Retries honour
Telegram's `retry_after` and treat non-429 4xx as final. This is the correct shape
for an alerting side-channel and it is not accidental — the docstrings argue for
it.

**5. There are no secrets in the repository or in its history.** I scanned all 29
commits for bot tokens, AWS keys, GitHub tokens, private key blocks and long
literal API keys. Nothing. The Telegram configuration is environment-only, and
`.env` is ignored with `.env.example` exempted.

**6. The n8n integration has a real test suite.** 102 tests, external services
stubbed, a manual clock, and a token-parity test that runs the Python and the
JavaScript HMAC implementations against each other so the two sides of the ACK
contract cannot drift. The suite is a genuine asset.

**7. The event derivation is config-driven.** Every threshold lives in
`configs/submersion_events.yaml`, the file's comments explain each one, and the
values match the code's use of them. Re-running the derivation is a config edit,
not a code edit.

---

## Weaknesses and open problems

Severity is about what breaks if it is left alone: **High** means wrong behaviour or
a claim that does not hold, **Medium** means it costs someone time or trust, **Low**
is hygiene.

### High

**H1. The point-in-polygon test was wrong for any non-rectangular water polygon.**
*Fixed.* `point_in_polygon()` divided by `abs(yj - yi)` in its ray-crossing test.
For an edge that runs upward the intersection is computed on the wrong side of the
edge, so a point inside the polygon is reported outside and vice versa. Axis-aligned
rectangles hide it completely — horizontal edges never satisfy the crossing guard,
and vertical edges have `xj == xi` so the numerator is zero either way. The default
ROI is a rectangle, which is why the benchmark numbers stand. But
`detect_pool_water_roi()` returns a convex-hull approximation, so `--auto-roi` was
computing a region and then testing against a different one. Fixed by using the
signed denominator; `tests/test_submersion_detector.py` covers a triangle, a
slanted quadrilateral and the rectangle.

**H2. The notebook contains a second, already-diverged copy of the pipeline.**
*Not fixed — see still open.* `notebooks/computer-vision.ipynb` does not import the
repository's `src/`. It writes the modules into `/kaggle/working/` from string
literals — one cell per chunk, "Appending to /kaggle/working/submersion_detector.py"
— and imports those. 271 of the 349 substantial lines in
`src/submersion_detector.py` and 130 of the 248 in `src/realtime_pipeline.py` appear
verbatim in the notebook. The copy has already drifted, and not subtly: all three
Stage-4 behaviour functions (`_behavior_effect`, `update_behavior`,
`_update_behavior_alerts`) are missing from the notebook entirely, along with every
`behavior_*` field they write. Anyone who opens the Colab and re-runs it gets a
pipeline without the behaviour layer, from a notebook the README describes as the
thing that "builds, runs and benchmarks the pipeline".

**H3. The dataset's licence and provenance are a problem, and the README's licence
section does not say so.** *Not fixed.* `experiments/external-datasets-2026-12/
reports/z5cc-labels.md` establishes that the project's dataset is byte-for-byte the
label set of the `Z5cc/drowning-detection` repository: 91 clips, 48,070 frames,
99,602 boxes, 24,506 of them `drown`. That repository ships **no licence** and
rebuilds its clips by downloading 82 YouTube videos. So the training data is
third-party footage of unknown licence, and `site/assets/demo_clip.mp4` — which is
deployed publicly — is a clip cut from it. The README's licence section mentions
only Ultralytics and AGPL-3.0. The experiments report is honest about all of this;
the README is not. Choosing a licence and deciding what footage may be
redistributed is the team's call, not a reviewer's, so nothing was changed.

**H4. Alerts queued at the end of a stream were silently dropped.**
*Fixed.* Both background workers loop on `while not self._stop.is_set()`, and
`close()` set the stop flag *before* queueing its sentinel, so the loop exited at
the top of the next iteration and discarded everything still waiting. The docstring
said the opposite. The pipeline then called `notifier.close()` without a `flush()`,
so in a live stream this was the alerts from the last seconds of the session — the
ones most likely to matter. `flush()` was also racy: it watched a `_busy` bool that
the worker sets *after* it takes an item, leaving a window where the queue was
empty and nothing looked busy. Fixed with an in-flight counter, a sentinel that
sits behind the backlog, and a flush before every close.

### Medium

**M1. A dropped alert still started its cooldown.** *Fixed.* `_allow()` recorded the
per-swimmer cooldown and consumed a rate-limit slot *before* the message reached the
queue. When the queue was full the alert was dropped and then the same swimmer and
event were suppressed for the whole cooldown on top of it. Now the check and the
record are separate, and the cooldown starts only after the message is accepted.

**M2. `--roi` did not accept the form its own help documented.** *Fixed.* The help
text says `"x1,y1 x2,y2 ..."`; the parser replaced commas with spaces and then split
each token on `:`, so every point became one value and unpacking raised
`ValueError`. Only the undocumented colon form worked. Both are accepted now, and a
malformed value produces an argparse error rather than a traceback.

**M3. `python src/run_demo.py --help` failed on a machine without torch.**
*Fixed.* The module imported `realtime_pipeline` — and therefore torch and
ultralytics — at import time, so `--help` died on `ModuleNotFoundError` before
argparse ran. The import moved into `main()` after `parse_args`.

**M4. `peak_drown_ema` reported the final value, not the peak.** *Fixed.*
`build_summary()` published a field named `peak_drown_ema` rounded from
`trk.drown_ema` at the moment the clip ended. A swimmer whose drown score spiked and
decayed was reported as never having risen above background — contradicting the
events the same run had fired. Now tracks the maximum, publishes it as
`peak_drown_ema`, and keeps the last value beside it as `final_drown_ema`.
Artifacts produced before this commit still carry the old meaning.

**M5. `requirements.txt` omitted two packages the repository's own scripts import.**
*Fixed.* `pyyaml` is imported by `src/derive_submersion_events.py`, which the config
header and `docs/DATA.md` both tell you to run, and by three experiment scripts. On
a clean clone that documented command failed with `ModuleNotFoundError: yaml`.
`Pillow` is imported by the dataset build scripts. Both are now declared.

**M6. The repository layout in the README described a repository that no longer
existed.** *Fixed.* It listed neither `integrations/` nor `experiments/`, neither
`src/incident_emitter.py` nor `src/ack_tokens.py`, and omitted
`docs/EXPERIMENTS.md`, `docs/TRAINING-HANDOFF.md` and
`results/derived_event_summary.json`. Someone looking for the alerting chain or the
dataset work had no pointer to either.

**M7. The README stated a framework version nothing in the repository records.**
*Fixed.* "PyTorch 2.11" appears nowhere in the artifacts, and
`docs/TRAINING-HANDOFF.md` records torch 2.14.1 for the handoff image. Replaced with
the Ultralytics version the checkpoint itself records (8.4.213) and a pointer to
`requirements.txt`.

**M8. `docs/ARCHITECTURE.md` described three things the code does not do.**
*Fixed.* The `SUBMERGED_*` risk formula was given without its 0.85 submerged-time
weight and without the Stage-4 term; noise rejection was described without its
"unless it already carried three drown boxes" exception; and `build_summary()` was
said to return "peak risk", which the code never computed.

**M9. Nothing is pinned.** *Not fixed.* Every requirement is a lower bound
(`torch>=2.1`, `ultralytics>=8.2`, ...), so two installs a month apart resolve
differently and a bug report cannot be tied to a dependency set. The repository
records only one version anywhere (Ultralytics 8.4.213, in the checkpoint
metadata), which is not enough to pin honestly. A lockfile generated from the
environment that produced `results/` is the fix, and only the team has that
environment.

### Low

**L1. Duplicated resolution arithmetic.** `stream()` computes the processed frame
size from `max_output_width` (`proc_w`, `proc_h`), and
`_normalize_frame_resolution()` computes the same numbers again for the actual
resize. They agree today. `frame_area`, which drives `min_box_area_ratio`, is taken
from the first computation, so the two drifting apart would silently change which
boxes are filtered.

**L2. Orphan artifacts.** `results/figures/BoxF1_curve.png` is referenced by no
document and not by `site/index.html`. `results/figures/` and `site/assets/` hold
three byte-identical PNGs; that duplication is *justified* because `site/` is
deployed as a standalone directory, and it is worth keeping — but it should be
regenerated from one source rather than copied by hand.

**L3. Unused public method.** `TelegramAlerter.send_text()` is called by nothing in
the repository. It is a reasonable thing for an embedder to want, so it was left
alone; it is listed here so nobody mistakes it for part of the live path.

**L4. Magic numbers.** `_check_boundary_exit()` uses a hard-coded `15.0` px/s
velocity threshold in four comparisons, while every other threshold in the state
machine is a named field on `SubmersionConfig`.

**L5. No CI.** There is no workflow, no lint configuration and no test runner that
covers `src/`. The n8n suite only runs with its own directory as the discovery root
because its modules import a bare `support`, which is easy to trip over. The README
now documents both commands.

**L6. No `LICENSE` file.** `README.md` says so. Without one the default is
all-rights-reserved, which contradicts publishing the repository as a portfolio
piece, and the AGPL-3.0 obligations that come with Ultralytics weights are not
addressed. This is a decision for the team, not a fix.

---

## Reported to the n8n review

Found here, left unmodified because `src/incident_emitter.py` belongs to the
`n8n-review` branch. They need to land there or the merge order will matter.

**R1 (High) — the test suite is red on any machine that installed
`requirements.txt`.** `encode_frame_jpeg()` documents "returns `None` when there is
no usable image" but indexes `frame.shape` unguarded.
`integrations/n8n/tests/test_emitter.py::test_frame_encoder_without_opencv_returns_none`
asserts `encode_frame_jpeg(object()) is None`. That assertion only holds when OpenCV
is *absent*: the `import cv2` inside the function fails, the function returns early,
and the test passes. Install `requirements.txt` — which is what the README tells you
to do — and the import succeeds, the next line raises `AttributeError`, and the
suite fails with 1 error out of 102. This is reproducible on `main` at 7d68ce4 and
is not caused by this branch. The fix is three lines: read `getattr(frame, "shape",
None)` and return `None` when it is missing or too short, so the contract holds with
and without an image stack.

**R2 (Medium) — `EmitterConfig.redacted()` prints the webhook URL in full.** The
method is what `--show-config` prints and its own docstring promises a redacted
secret, but it redacts `ACK_SIGNING_SECRET` and passes `N8N_WEBHOOK_URL` through
untouched. An n8n webhook URL is a bearer credential: the UUID in the path is the
only thing between the internet and the workflow. Keep the scheme and host, replace
the path.

**R3 (Medium) — the same shutdown-drain bug as H4 is still present.** I checked
`origin/n8n-review`: `IncidentEmitter.close()` there still sets `_stop` before
queueing the sentinel, so the backlog is still discarded, and `flush()` still races
on `_busy`. That branch did fix a different and real bug in the same method — a
worker that outlives the join was being forgotten, letting the next call start a
second thread on the same queue and send everything twice. That fix was worth
having, so the equivalent guard is now in `src/alerts.py` on this branch. The two
changes are compatible; `src/incident_emitter.py` needs both.

---

## Still open

Things this review could not or should not fix, with the reason.

| Item | Why it is still open |
| --- | --- |
| H2 — the notebook's second copy of the pipeline | Closed after this review: the notebook now locates the repository and imports `src/`, and the pasted cells are gone. See the update at the end of this document. |
| H3 — dataset licence and footage redistribution | A licence choice and a redistribution decision belong to the five team members, not to a reviewer. The evidence is in `experiments/external-datasets-2026-12/reports/z5cc-labels.md`. |
| M9 — pinning dependencies | The environment that produced `results/` is not recorded beyond one Ultralytics version, so any pin would be a guess. |
| L6 — adding a `LICENSE` | Same reason as H3. |
| Alarm-level precision and recall | The project has no labelled event ground truth and no held-out footage. This is disclosed in `docs/EVALUATION.md` and is the single biggest gap in the work; it is not a repository defect and cannot be fixed by editing code. |
| No tests for `src/realtime_pipeline.py` or `src/drowning_analysis.py` | Both need torch, ultralytics, a checkpoint and video. Worth adding, but they are integration tests with real cost, not unit tests. |
| `results/*.json` produced before this branch | They still carry the old `peak_drown_ema` meaning and a `submersion_summary` without `final_drown_ema`. Regenerating them needs the 197 MB source clip, which is not in the repository. |

---

## Test counts

Measured on the merged tree (`main` at `d9ce9807`), on a fresh clone:

| Suite | Collected | Passing |
| --- | --- | --- |
| `tests/` — 22 unit tests this review added, plus 5 consistency tests added later | 27 | 27 (13 of them sit in modules that skip on a machine without OpenCV) |
| `integrations/n8n/tests` | 128 | 128 |
| **Total** | **155** | **155** |

The figures this review was written with — 102 n8n tests, and 124 once R1 was fixed —
were taken on the branches before the merge, and the n8n branch added its own emitter
and workflow-shape tests in the meantime. R1 is fixed on that branch, so the one
pre-existing failure is gone.

Run the suites with:

```bash
python -m pytest tests integrations/n8n/tests
```

or, without pytest, one discovery root at a time:

```bash
python -m unittest discover -s tests -p 'test_*.py'
python -m unittest discover -s integrations/n8n/tests -p 'test_*.py'
```

## What was checked, and how

| Area | Method |
| --- | --- |
| Every number in `README.md`, `docs/DATA.md`, `docs/EVALUATION.md`, `docs/EVENT_ANNOTATION.md`, `docs/ARCHITECTURE.md`, `docs/IMPROVEMENTS.md` and `site/index.html` | Re-derived from `results/model_summary.json`, `results/training_results.csv`, `results/realtime_report_test_pool.json`, `results/derived_event_summary.json`, `labels/derived/*.json` and the checkpoint's own size. `docs/EXPERIMENTS.md` belongs to the training agent and was read, not audited number by number |
| Confusion-matrix arithmetic in `docs/EVALUATION.md` | Recomputed all four precision and recall figures from the published cell counts |
| Secrets | Full-history scan of all 29 commits for token, key and private-key patterns |
| Committed artifacts | Notebook output blocks, image assets, duplicated figures, orphan files |
| Imports and dependencies | Every third-party import in `src/`, `experiments/` and `integrations/` matched against `requirements.txt`; cross-module imports verified with the GPU stack stubbed out |
| The documented quick start | `python -m venv`, `pip install -r requirements.txt`, `run_demo.py --help`, both test commands |
| The core pipeline | Read `submersion_detector.py`, `realtime_pipeline.py`, `drowning_analysis.py`, `alerts.py`, `derive_submersion_events.py` and `run_demo.py` in full, looking for off-by-one errors in the windowing, thread and queue misuse, swallowed exceptions and doc/code divergence |
| Sample assets | Inspected `site/assets/frame_01.jpg` directly: an overhead pool shot, swimmers small and faces not resolvable |

---

## Update: after the merge

This review was written on a branch, before the n8n branch and this one were merged. What
changed afterwards, all of it on `main`:

- **R1, R2 and R3 are fixed** on the n8n branch, each with a test: `encode_frame_jpeg`
  returns `None` for anything without a usable shape, `redacted()` keeps the scheme and
  host of a webhook URL and drops the path, and the emitter's `close()`/`flush()` use the
  same in-flight counter and behind-the-backlog sentinel as `alerts.py`.
- **The test suites are green and counted above**: 150 tests on the merged tree, and 155
  once the five repository-consistency tests below are added.
- **H2 is closed.** `notebooks/computer-vision.ipynb` no longer contains a copy of the
  modules. It finds the repository (attached dataset, sibling checkout, or a one-off
  `git clone`), puts `src/` on the path and imports `SubmersionDetector` and
  `RealtimeDrowningPipeline`, asserting that the loaded files come from the repository.
  The notebook shrank from 89 KB to 30 KB and lost 13 cells; the Stage-4 behaviour layer
  is present in the import even though the notebook does not enable it. It has not been
  re-executed end to end here (that needs a GPU and the dataset), so the caveat is that
  the import path is checked, not the run.
- **L1 is closed**: `RealtimeDrowningPipeline._processed_size()` is now the single place
  the processed frame size is computed, and both `stream()` and
  `_normalize_frame_resolution()` call it.
- **L4 is closed**: the hard-coded 15 px/s in `_check_boundary_exit()` is
  `SubmersionConfig.border_exit_speed_px_s`.
- **L2 is closed**: `BoxF1_curve.png` is now referenced from `docs/EVALUATION.md` with the
  number its legend carries, and `scripts/sync_site_assets.py` owns the copy from
  `results/figures/` into `site/assets/` instead of a hand copy.
- **Two gaps this review did not find**, both now closed: `TELEGRAM_API_BASE` and seven
  `N8N_*` variables were read by the code and listed in no example file, and three
  experiment scripts ran their work at import time with absolute paths, so `--help`
  either ran the build or crashed.
- **A guard against recurrence**: `tests/test_repo_consistency.py` fails when a figure is
  orphaned, when `site/assets` drifts from `results/figures/`, when a document is not
  linked from the README, when a relative link does not resolve, or when the code reads
  an environment variable that no example file documents.
- **Still open, deliberately**: H3 and L6 (the licence and the footage, which belong to
  the five authors), M9 (pinning needs the environment that produced `results/`), and
  everything that needs labelled events rather than code.
