# Runs

Read this before creating a project, changing its environment, configs, run
layout, or what runs write, reading another run's output, or running a sweep or
on a cluster.

Runs are standard Hydra jobs. Hydra composes the config, creates the job's
output folder, saves the config and overrides in `.hydra/`, and sends Python
logging to `<script>.log` there. The code writes its outputs into that folder as
ordinary files with ordinary libraries. The only additions are two small Hydra
callbacks in `utils/hydra.py` (from `assets/utils/`): `GitInfo` records the git
commit, `LatestLink` keeps the `latest` link.

## pixi

```toml
[workspace]
name = "project"
channels = ["conda-forge"]
platforms = ["osx-arm64", "linux-64"]     # linux-64 is required for the clusters

[dependencies]
python = "3.12.*"

[pypi-dependencies]
hydra-core = ">=1.3"
numpy = "*"
matplotlib = "*"

[activation.env]
PYTHONPATH = "$PIXI_PROJECT_ROOT"      # project packages (utils/, <concept>/) import from scripts

[tasks]
train = "python experiments/train.py"
evaluate = "python experiments/evaluate.py"
```

Hydra arguments pass through the task: `pixi run train model.width=128`,
`pixi run train -m model.width=32,64,128`.

## Configs and the run folder

Hydra's default folders are named by time only (`outputs/<date>/<time>/`, and
`multirun/<date>/<time>/<job number>/` for sweeps). Every config here puts the
run's name in front (from `assets/configs/config.yaml`):

```yaml
run:
  name: ours-${scene.name}-w${model.width}

hydra:
  run:
    dir: runs/${run.name}/${now:%Y-%m-%d_%H-%M-%S_%f}-${oc.env:RUN_ID,local}
  sweep:
    dir: runs/.sweeps/${now:%Y-%m-%d_%H-%M-%S_%f}-${oc.env:RUN_ID,local}          # multirun.yaml of the sweep
    subdir: ../../${run.name}/${now:%Y-%m-%d_%H-%M-%S_%f}-${oc.env:RUN_ID,local}-${hydra.job.num}  # each trial in runs/<its name>/
  job:
    chdir: false
  callbacks:
    git:
      _target_: utils.hydra.GitInfo
    latest:
      _target_: utils.hydra.LatestLink
```

Keep these blocks in every entry point's config: one `configs/<entry>.yaml` per
entry point, or a shared file listed in each one's `defaults`. Use config groups
for variants, and check the composed config with `--cfg job --resolve` before an
important run.

A run folder then holds:

```text
runs/<name>/<timestamp>-<launch>[-<trial>]/
├── .hydra/config.yaml, overrides.yaml, hydra.yaml   # Hydra
├── <script>.log                                     # Hydra: Python logging, check the launch log for tracebacks
├── .success                                        # only after a normal return
├── git_commit.txt, git_diff.patch                   # GitInfo: commit and uncommitted changes
└── ... whatever the run writes                      # metrics, figures, tables, arrays, checkpoints
runs/<name>/latest -> <timestamp>-<launch>[-<trial>]          # the newest run that finished without an error
```

`latest` moves only when the job returns normally, and never back to an older
folder. A job that raises (including a failed validation) or is killed keeps its
folder but not the link. `.hydra/config.yaml` keeps interpolations as written;
turn values that come from the environment into explicit config values when
they matter for reproduction.

## An entry point

A standard Hydra function (`assets/run.py`):

```python
import logging
import time
from pathlib import Path
import hydra
from hydra.core.hydra_config import HydraConfig
from omegaconf import DictConfig

log = logging.getLogger(__name__)

@hydra.main(version_base="1.3", config_path="../configs", config_name="train")
def main(cfg: DictConfig) -> None:
    out = Path(HydraConfig.get().runtime.output_dir)
    model = hydra.utils.instantiate(cfg.model)
    start = time.monotonic()
    for step in range(cfg.steps):
        ...
        if step % cfg.log_every == 0:
            log.info("step %d/%d loss %.4g elapsed %.0fs", step, cfg.steps, loss, time.monotonic() - start)
    ...                    # write outputs into `out`
    validate(...)          # raise on failure: the job fails and latest stays
```

Scripts run from the project root (`chdir: false`), so relative paths resolve
against the root. The root is on `PYTHONPATH` (pixi activation, below), so
`utils` and the project's own packages import from any script. Write
everything a run produces into `out`, never next to the code or into another
run's folder.

## Run names

`run.name` says what the run is and what it runs on, in the project's terms:

- what the run is: the method or its role (`ours`, `baseline`, `reference`),
  and the computation when it is not the obvious one (`eval-…`, `frames-…`, or
  a figure's content such as `error-maps-…`);
- what it runs on: the scene or dataset as the project calls it (`ai57_008`,
  `bunny`);
- what tells it from its siblings: the few settings that differ between the
  project's runs, written short (`w64`, `fp16`, `sigma0.1`).

Build it by interpolation from the config values it names, so it cannot drift
from what ran. A run that reads another run's result repeats that name
(`eval-<name>`). A rerun of the same thing (after a fix, a failure, an
interruption) keeps the name and gets a new dated folder. Keep the vocabulary
small and stable across the project.

## What a run writes

Write with the libraries the project already uses, in formats anyone can open:

- **Progress**: each `log_every` line carries the step out of the total and the
  elapsed time (`step 12000/20000 ... elapsed 16800s`), so anyone can read the
  rate and an ETA from the log.
- **Scalars over time**: `log.info` for the log, plus a file to plot from: a CSV
  with one row per observation (`step, split, loss, ...`), or the framework's
  own logger pointed at `out` (Lightning's `CSVLogger` or `TensorBoardLogger`
  with `save_dir=out`, a TensorBoard `SummaryWriter(out)`).
- **Per-sample results**: tables (`.csv`, `.parquet`) with a `sample_id` column,
  or arrays (`.npy`, `.npz`) with the IDs alongside.
- **Images and figures**: `.png` (`matplotlib.pyplot.imsave`, `fig.savefig`),
  `.svg` for diagrams, `.plotly.json` for interactive figures.
- **Checkpoints and state**: the framework's format (`torch.save`, ...).

Record during the run, at a cadence set in config: scalars often (`log_every`),
images more coarsely (`image_every`, plus once at the start and the end); never
buffer everything until the end. Keep file names, columns, and units stable
across runs. Put each observation's axes (`step`, `split`, `sample_id`) in its
row, not in column or file names, except a step number in an image file name
(`recon_view0_step000100.png`).

**Every run is inspectable on its own**, without the code or a report. Save as
images over the steps everything cheap to compute from state the run already
has: the output next to its reference and input on a fixed set of samples or
views; the error or residual on a fixed colour scale; optimized parameters that
are images or fields, and their gradients; the intermediate quantities the
claim depends on. Same samples, size, and colour scale at every step. Skip only
what is genuinely expensive (an extra full render per step), and then save it
less often rather than never.

## Store what is expensive

Split the pipeline where the cost drops. An expensive run (training, fitting,
rendering, simulation, evaluation over the test set) stores everything a later
figure or table could need: per-sample and per-point values, not only means;
predictions and errors keyed by stable sample IDs that refer back to the
dataset instead of copying it; the final model or state.

An analysis run reads those folders, computes summaries with cheap code, and
writes the figures and tables a report shows, named for what they show.
Plotting functions take explicit stored data and return a `Figure`; colours,
method order, and axis limits for a comparison come from one module and are
passed in explicitly, not derived from each run's own data. Changing a figure
means rerunning only its analysis run.

## Reading other runs

A run that reads another names it in its config:

```yaml
inputs:
  evaluation: runs/eval-ours-ai57_008-w64/latest     # or a dated folder, pinned
```

and logs the folder it actually read, with the link resolved:

```python
source = Path(cfg.inputs.evaluation).resolve(strict=True)
log.info("input evaluation: %s", source)
```

Pin the dated folder in config for runs a report will cite, so rerunning the
upstream run does not silently change the analysis. Read only run folders and
datasets in `data/`, never another script's temporary files.

## Parameter studies

Only after feasibility. Declare the parameter space, seeds, and budget in
config.

- **Hydra multirun** (`pixi run train -m model.width=32,64,128 seed=0,1`) when
  the configurations are separate experiments to compare or select from. Every
  trial needs its own `run.name` (the varied values are in it), so each lands in
  its own `runs/<name>/` with its own `latest`. The sweep's `multirun.yaml` is
  kept in `runs/.sweeps/<time>/`.
- **An in-run grid** when the configurations are evaluation conditions of one
  experiment (noise levels, contamination rates): declare the grid in config,
  write one table row per cell, and report per cell, not only aggregates.

A study's summary is an analysis run that lists the expected trials from the
same grid as the sweep (not from what happens to exist) and fails if any trial
has no finished run since the sweep started. Never present a partial study as
complete by dropping trials.

Start coarse: few seeds and cells to find where the answer is clear, then more
seeds only where the decision depends on it. Record the runtime budget (the
longest acceptable single run, agreed with the user). When runs keep exceeding
it, make the code faster first (profile, vectorize, cache shared work, run
trials in parallel through a Hydra launcher), keeping the fast version checked
against the slow one.

## Dispatching work

Copy `assets/dispatch/remote.py` to `experiments/remote.py` with mode 0644.
Use the bundled config and callbacks above for unique output paths, commit
metadata and local `latest` links. The script uses standard-library Python,
Git, SSH and rsync locally. The Linux host needs Bash, rsync, setsid and Pixi
on PATH or in `~/.pixi/bin`. Start from the project root, with a commit and
a locked Linux environment. No installed Pixi extension or service is needed.

```toml
[tasks]
train = "python experiments/train.py"
fermat = "python experiments/remote.py fermat"
kuma = "python experiments/remote.py kuma --slurm kuma"
kuma-debug = "python experiments/remote.py kuma --slurm kuma_debug"
```

```bash
ssh fermat nvidia-smi
pixi run fermat -g 1 --interval 10 run train -m seed=0,1,2
pixi run fermat --detach run evaluate model.width=64
pixi run fermat status <id>
pixi run fermat watch <id>
pixi run fermat pull <id>
pixi run kuma-debug run train steps=10
pixi run kuma run train model.width=32,64
```

Options go before `run`. Everything after the task goes to Pixi verbatim.
A random 12-hex-digit ID reserves `~/projects/<project>-<id>` on the host.
Each launch gets a fresh checkout and Pixi environment. No later upload
modifies that checkout. Git-tracked and nonignored untracked files are sent
except for `.pixi/`, `runs/` and `data/`. Keep secrets ignored. Commit inputs
before cited runs. The patch covers tracked edits only. Stage shared inputs at
`~/projects/<project>/data` (Slurm uses `/scratch/$USER/<project>/data`).
A checkout links that folder if present. Prior runs are not uploaded. Stage
any upstream inputs explicitly or run dependent analysis locally.

The worker runs detached. By default the client copies that launch's `runs/`
back every 15 seconds without deleting local files. This includes
`runs/.launch/<id>.log` and excludes Submitit internals and remote `latest`
links. Use unique Hydra paths as above. Fixed filenames outside those paths
can overwrite local files. Live copies can be incomplete. After the launcher
exits, the client checksums the final transfer, publishes local `latest` only
for successful trials and returns the launcher's exit code. Check every
expected trial's `.success` before citing results.

Ctrl-C stops the local watcher only. `--detach` starts without a watcher.
Resume with `watch <id>` from the same project and host or use `pull <id>`
once. Keep a watcher running for continuous sync. If a launcher is killed
without writing an exit code, inspect the log and use a one-time pull.
Remote checkouts, environments and scratch outputs remain until explicitly
cleaned up. Check storage before large studies.

### Slurm clusters

Read `slurm` and the cluster skill first. Install the cluster's production and
debug YAMLs in `configs/hydra/launcher/` and add `hydra-submitit-launcher`.
Verify the chosen config inherits `submitit_slurm`. Never run a bare workstation
command on a login node. The cluster tasks above inject `-m hydra/launcher=…`
and put runs on scratch. The login node hosts only setup and the waiting
launcher. Use the debug task for measurements and apply the Slurm efficiency
gate before production. Round-robin SSH may reach another login node, so use
the launch log and scheduler to verify state.

Keep the Slurm skill's existing `cluster.sh` and profile under a distinct
task such as `kuma-admin` for `storage`, `gpu`, `ssh` and `pack`. Its checkout
and `pull` are separate from these isolated launches. Existing projects using
`ssh.sh` or `cluster.sh` can add the new task under another name.
