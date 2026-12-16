"""Copy to experiments/remote.py. Run from the Git/Pixi project root.

python experiments/remote.py fermat -g 1 run train -m seed=1,2
python experiments/remote.py kuma --slurm kuma run train model.width=64
python experiments/remote.py fermat watch ID
"""
import argparse
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess as sp
import sys
import time

quote = shlex.quote


def ssh(host, command, **kwargs):
    return sp.run(["ssh", host, "bash -c " + quote("set -e\n" + command)],
                  check=True, **kwargs)


def upload(host, folder):
    # Use Git's ignore rules, including nested files. Never send Git credentials.
    files = sp.check_output(["git", "ls-files", "-z", "--cached", "--others",
                             "--exclude-standard"]).split(b"\0")
    paths = [p for p in files if p and os.path.lexists(p)
             and not p.startswith((b"runs/", b".pixi/", b"data/"))]
    if any(b"\n" in p for p in paths):
        sys.exit("Cannot transfer filenames containing newlines")
    sp.run(["rsync", "-ltp", "--files-from=-", "./", f"{host}:{folder}/"],
           input=b"\n".join(paths) + b"\n", check=True)
    patch = sp.check_output(["git", "diff", "--binary", "HEAD"])
    ssh(host, f"cat > {folder}/.source.patch", input=patch)


def launch(args, folder, token, project):
    if not args.task or not Path("pixi.lock").is_file():
        sys.exit("run requires a Pixi task and a project with pixi.lock")
    commit = sp.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    # A plain mkdir reserves this checkout exclusively, even on an ID collision.
    ssh(args.host, f"mkdir -p projects && mkdir {folder}")
    upload(args.host, folder)
    task, *overrides = args.task
    command = ["pixi", "run", "--frozen", task]
    setup = "mkdir runs"
    env = f"export RUN_ID={token} RUN_COMMIT={commit}"
    if args.slurm:
        setup = f"""root=/scratch/$USER/{project}-{token}
mkdir -p "$root/runs"
ln -s "$root/runs" runs"""
        env += """
cache=/scratch/$USER/.cache
export HF_HOME=$cache/huggingface TORCH_HOME=$cache/torch CUDA_CACHE_PATH=$cache/nv
export DRJIT_CACHE_DIR=$cache/drjit TRITON_CACHE_DIR=$cache/triton TORCHINDUCTOR_CACHE_DIR=$cache/torchinductor"""
        command.extend(["-m", "hydra/launcher=" + args.slurm])
    command.extend(overrides)
    if args.gpu:
        env += " CUDA_VISIBLE_DEVICES=" + quote(args.gpu)
    data = "/scratch/$USER" if args.slurm else "$HOME/projects"
    worker = f"""pixi install --frozen && {shlex.join(command)}
rc=$?
echo "$rc" > .exit.tmp && mv .exit.tmp .exit"""
    ssh(args.host, f"""cd {folder}
export PATH="$HOME/.pixi/bin:$PATH"
command -v pixi >/dev/null && command -v setsid >/dev/null || exit 1
{setup}
if test -d "{data}/{project}/data"; then
    ln -s "{data}/{project}/data" data
fi
mkdir -p runs/.launch
{env}
nohup setsid bash -c {quote(worker)} </dev/null >runs/.launch/{token}.log 2>&1 &
echo $! > .pid""")
    print(f"Started {args.host}:{folder}  log runs/.launch/{token}.log", flush=True)


def sync(host, folder, token, watch, interval):
    Path("runs").mkdir(exist_ok=True)
    retries = 0
    while True:
        # Read state BEFORE copying so the final pass includes all writes.
        try:
            code = ssh(host, f"cd {folder}; if test -f .exit; then cat .exit; fi",
                       stdout=sp.PIPE, text=True).stdout.strip()
            flags = ["--checksum"] if code else ["--exclude=.success"]
            sp.run(["rsync", "-az", "--safe-links", "--exclude=/*/latest",
                    "--exclude=/.sweeps/*/.submitit/", *flags,
                    f"{host}:{folder}/runs/", "runs/"], check=True)
        except sp.CalledProcessError as error:
            if not watch or error.returncode not in (12, 23, 24, 255) or retries >= 3:
                raise
            retries += 1
            print(f"Sync interrupted, retrying in {interval}s", file=sys.stderr)
            time.sleep(interval)
            continue
        retries = 0
        if code and Path("utils/hydra.py").is_file():
            # Optional integration with the Hydra skill. Never merge remote links.
            sys.path.insert(0, str(Path.cwd()))
            markers = list(Path("runs").glob(f"*/*-{token}*/.success"))
            if markers:
                from utils.hydra import publish_latest
                for marker in markers:
                    publish_latest(marker.parent)
        if code or not watch:
            return int(code or 0)
        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-g", "--gpu")
    group.add_argument("--slurm", metavar="LAUNCHER")
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--detach", action="store_true")
    parser.add_argument("action", choices=["run", "watch", "pull", "status"])
    parser.add_argument("task", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not re.fullmatch(r"[\w][\w.@-]*", args.host) or args.interval < 1:
        parser.error("Use an SSH alias and a positive interval in seconds")
    if args.action == "run" and args.slurm and (
        not re.fullmatch(r"[a-zA-Z0-9_-]+", args.slurm)
        or not Path(f"configs/hydra/launcher/{args.slurm}.yaml").is_file()
        or any("hydra/launcher=" in arg for arg in args.task)
    ):
        parser.error("Select an installed Submitit launcher via --slurm only")
    if args.action == "run":
        token = secrets.token_hex(6)
    elif len(args.task) == 1 and re.fullmatch("[0-9a-f]{12}", args.task[0]):
        token = args.task[0]
    else:
        parser.error("Expected one launch ID")
    project = re.sub(r"[^a-zA-Z0-9_.-]", "_", Path.cwd().name)
    folder = f"projects/{project}-{token}"
    if args.action == "run":
        launch(args, folder, token, project)
    if args.action == "status":
        ssh(args.host, f"""cd {folder}
if test -f .exit; then echo exit "$(cat .exit)"
elif kill -0 "$(cat .pid)" 2>/dev/null; then echo running
else echo "unknown (launcher missing on this host)"; fi
tail runs/.launch/{token}.log""")
        return
    print(f"Resume with: python experiments/remote.py {args.host} watch {token}", flush=True)
    if args.action != "run" or not args.detach:
        return sync(args.host, folder, token, args.action != "pull", args.interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Stopped local monitoring. Remote work was not cancelled.")
    except sp.CalledProcessError as error:
        sys.exit(error.returncode)
