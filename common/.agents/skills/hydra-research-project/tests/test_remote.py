"""Run with Python from a Hydra environment. Uses local rsync, no remote account."""
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import unittest

ASSETS = Path(__file__).resolve().parents[1] / "assets"


class RemoteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo = root / "demo"
        self.host = root / "host"
        self.host.mkdir()
        shutil.copytree(ASSETS, self.repo)
        (self.repo / "dispatch").rename(self.repo / "experiments")
        (self.repo / "run.py").rename(self.repo / "experiments/run.py")
        remote = self.repo / "experiments/remote.py"
        remote.write_text(remote.read_text().replace("/scratch/$USER", "$HOME/scratch"))
        (self.repo / "pixi.lock").touch()
        (self.repo / ".gitignore").write_text("runs/\n__pycache__/\n")
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c",
                     "user.email=test@example.org", "commit", "-qm", "test"]):
            sp.run(["git", *args], cwd=self.repo, check=True)
        self.env = dict(os.environ, HOME=str(self.host), PATH=f"{root}:" + os.environ["PATH"],
                        MPLBACKEND="Agg", PYTHONPATH=".", PYTHON=sys.executable)
        scripts = {
            "ssh": 'cd "$HOME"; exec bash -c "$2"',
            "setsid": 'exec "$@"',
            "rsync": f'''args=()
for arg; do args+=("${{arg/fake:/$HOME/}}"); done
exec "{shutil.which("rsync")}" "${{args[@]}}"''',
            "pixi": '''if [ "$1" = install ]; then exit "${INSTALL_RC:-0}"; fi
shift 2
case "$1" in
  check) shift; printf '%s\\n' "$@" > runs/argv ;;
  train) shift; exec "$PYTHON" experiments/run.py "$@" ;;
  slow) echo "$CUDA_VISIBLE_DEVICES" > runs/live; for i in {1..100}; do
    test -e "$HOME/../demo/runs/live" && break
    sleep 0.1
  done
  test -e "$HOME/../demo/runs/live" || exit 88
  echo done >> runs/live; exit 7 ;;
  *) exit 99 ;;
esac''',
        }
        for name, body in scripts.items():
            script = root / name
            script.write_text("#!/bin/bash\n" + body + "\n")
            script.chmod(0o755)

    def remote(self, *args, rc=0):
        proc = sp.run([sys.executable, "experiments/remote.py", "fake", "--interval", "1", *args],
                      cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, rc, proc.stdout + proc.stderr)
        return proc.stdout

    def test_sweep(self):
        self.remote("run", "train", "-m", "seed=0,1,2")
        links = list(self.repo.glob("runs/*/latest"))
        self.assertEqual(len(links), 3)
        for link in links:
            self.assertTrue((link / "git_commit.txt").read_text())
            self.assertTrue((link / ".success").exists())
        self.remote("run", "train", "steps=0", rc=1)
        self.assertTrue((self.repo / "runs/fit-line-n200-s0/latest/.success").exists())

    def test_isolated_snapshots_and_old_pull(self):
        source = self.repo / "version.txt"
        source.write_text("before")
        first = self.remote("--detach", "run", "train")
        token = re.search(r"watch ([0-9a-f]+)", first)[1]
        self.remote("watch", token)
        link = self.repo / "runs/fit-line-n200-s0/latest"
        before = link.resolve(strict=True)
        source.write_text("after")
        self.remote("run", "train")
        after = link.resolve(strict=True)
        self.assertNotEqual(before, after)
        self.remote("pull", token)
        self.assertEqual(link.resolve(strict=True), after)
        versions = [p.read_text() for p in self.host.glob("projects/*/version.txt")]
        self.assertCountEqual(versions, ["before", "after"])

    def test_resume(self):
        output = self.remote("-g", "2", "--detach", "run", "slow")
        token = re.search(r"watch ([0-9a-f]+)", output)[1]
        self.remote("watch", token, rc=7)
        self.assertEqual((self.repo / "runs/live").read_text(), "2\ndone\n")
        self.remote("pull", token, rc=7)
        self.assertIn("exit 7", self.remote("status", token))

    def test_slurm_forwarding(self):
        launcher = self.repo / "configs/hydra/launcher/kuma.yaml"
        launcher.parent.mkdir(parents=True)
        launcher.touch()
        self.remote("--slurm", "kuma", "run", "check", "label=two words", "seed=1,2")
        self.assertEqual((self.repo / "runs/argv").read_text().splitlines(),
                         ["-m", "hydra/launcher=kuma", "label=two words", "seed=1,2"])
        self.assertEqual(len(list(self.host.glob("scratch/*/runs/argv"))), 1)

    def test_install_failure(self):
        self.env["INSTALL_RC"] = "17"
        self.remote("run", "train", rc=17)


if __name__ == "__main__":
    unittest.main()
