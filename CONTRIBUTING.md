# Working on this repository

Set up a machine, run the tests, run the pipeline, and the conventions that keep the
documentation honest. If you only want to see the system work, the
[README quick start](README.md#quick-start) is shorter; this page is for changing it.

## Set up

Python 3.10 or newer. The pipeline needs a GPU to be fast but not to be correct: the
unit tests run on a CPU with no weights and no video.

```bash
git clone https://github.com/MohamedMahmoud1-alt/drowning-detection.git
cd drowning-detection
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

That installs the whole stack, including torch and ultralytics (roughly 2 GB). If you
only want to run the tests and the event derivation, this is enough and much smaller:

```bash
pip install numpy opencv-python-headless pyyaml
```

## Run the tests

From the repository root:

```bash
python -m pytest tests integrations/n8n/tests
```

or, with no pytest installed:

```bash
python -m unittest discover -s tests -p 'test_*.py'
python -m unittest discover -s integrations/n8n/tests -p 'test_*.py'
```

On a clean clone the two suites collect **201 tests** (128 in `integrations/n8n/tests`,
73 in `tests/`) and all pass. Three of the modules, 61 tests between them, import OpenCV and
skip without it, so a bare `numpy` + `pyyaml` machine collects 12 of the 73 instead.
Neither suite needs a GPU, the checkpoint or a video.

`tests/test_repo_consistency.py` is not about the pipeline: it checks that the figures
the site shows match `results/figures/`, that no figure is orphaned, that every
document is linked from the README, that relative links resolve, and that every
environment variable the code reads appears in an example file. It fails when the
repository drifts, which is the point.

## Run the pipeline

```bash
python src/run_demo.py --weights weights/best.pt --source /path/to/pool_clip.mp4 \
    --output outputs/demo.mp4 --report outputs/demo_report.json
```

`--help` on `run_demo.py` works without torch or OpenCV installed. The other entry
points:

| Command | What it does |
| --- | --- |
| `python src/run_demo.py --help` | Video in, annotated video and JSON report out |
| `python src/realtime_pipeline.py --help` | The same pipeline with a display window and the run summary printed |
| `python src/alerts.py --show-config` / `--test` | Telegram settings, and one real test message |
| `python src/incident_emitter.py --show-config` / `--test` | n8n webhook settings, and one synthetic incident |
| `python src/derive_submersion_events.py --config configs/submersion_events.yaml` | Rebuild the derived events from the box corpus (needs the dataset) |
| `python scripts/video_ingest.py --help` | Normalise a video to the pipeline's format, with a manifest of every change |
| `python src/drowning_analysis.py train --help` | Stage 4 training (needs the GPU stack; see below) |
| `python experiments/external-datasets-2026-12/materialize.py --help` | Rebuild an audited external dataset from its committed manifest |
| `python scripts/sync_site_assets.py --check` / `--write` | Compare, or copy, the figures the project page shows |
| `python integrations/n8n/sim/run_simulation.py` | Run the whole alert chain against stubs, no services needed |

One rough edge worth knowing before you hit it: `src/drowning_analysis.py` imports torch
and OpenCV at module level because its dataset class subclasses `torch.utils.data.Dataset`,
so unlike `run_demo.py` its `--help` needs the GPU stack installed. Every other script's
`--help` works on a bare machine.

## Conventions

These are the rules the documents are already held to. Breaking one is how a repository
starts disagreeing with itself.

- **No number without an artifact.** Every figure in the README, the site and the report
  names the file it came from, and that file has to contain it. If you add a measurement,
  commit the JSON/CSV that produced it (or the script that regenerates it) and link both.
- **Thresholds live in config, not in code.** Stage 3's parameters are dataclass fields on
  `SubmersionConfig`; the event derivation's are in `configs/submersion_events.yaml`. A
  new constant in a comparison needs a name and a comment, or a reviewer will ask.
- **Say what was not measured.** Every document here has a "not measured" or "still open"
  section. Keep it; it is the most useful part of the repository.
- **Figures are generated, not copied.** `results/figures/` is the source;
  `site/assets/` is a copy made by `scripts/sync_site_assets.py` because `site/` deploys
  as its own directory. Do not paste a PNG into both by hand.
- **The results are read-only history.** `results/` and `docs/EXPERIMENTS.md` record runs
  that happened; do not edit their numbers. Regenerate them with the script that made
  them, or add a new file.
- **The notebook imports `src/`.** `notebooks/computer-vision.ipynb` used to carry its own
  copy of two modules as string literals, and the copy had drifted (it was missing all of
  Stage 4). It now locates the repository and imports `src/`, so there is one
  implementation. Do not paste module source back into a cell.

## What not to commit

`.gitignore` covers most of it. The short version: no `.env` or tokens, no dataset, no
videos or `outputs/`, no checkpoints except `weights/best.pt` (5.4 MB, the one the quick
start loads), and no notebook outputs.

## Where things stand

- The licence position is unresolved and belongs to the five authors: there is no
  `LICENSE` file, the training footage is third-party and the demo clip is from it. The
  README states this; do not quietly add a licence.
- Dependencies are lower bounds, not pins, because the environment that produced
  `results/` was never recorded beyond one Ultralytics version. A lockfile from that
  environment would be an improvement; a guessed one would be a lie.
- Alarm-level precision and recall are unmeasured. That is the biggest open item in
  `docs/PROJECT-REPORT.md`, and it needs annotated clips, not code.
