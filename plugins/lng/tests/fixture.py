import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
CLI = PLUGIN / "scripts" / "lng_cli.py"
CHECK_GOOD = "python3 -c \"import sys; sys.exit(0 if open('src/a.txt').read().strip() != 'bad' else 1)\""


def sh(cwd, *args):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(f"{args}: {r.stderr}")
    return r.stdout.strip()


def base_adapter(language="en"):
    return {
        "version": 1,
        "language": language,
        "always": ["guard"],
        "checks": {
            "guard": {"cmd": "test ! -f .fail-here", "timeout": 30},
            "src": {"when": ["src/**"], "cmd": CHECK_GOOD, "timeout": 30},
        },
        "lanes": {"hold": ["lib/secret/**"], "wide": [], "wide_files": 25},
    }


class Fixture:
    def __init__(self, tmp, adapter=None, files=None):
        self.tmp = Path(tmp)
        self.home = self.tmp / "home"
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        sh(self.repo, "git", "init", "-q", "-b", "main")
        sh(self.repo, "git", "config", "user.email", "t@example.invalid")
        sh(self.repo, "git", "config", "user.name", "t")
        for rel, text in (files or {"src/a.txt": "a\n", "lib/b.txt": "b\n", ".gitignore": ".fail-here\n"}).items():
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        sh(self.repo, "git", "add", "-A")
        sh(self.repo, "git", "commit", "-qm", "init")
        self.integ = self.tmp / "integ"
        sh(self.repo, "git", "worktree", "add", "-q", "-b", "integ", str(self.integ))
        self.adapter_path = self.tmp / "lng.json"
        self.set_adapter(adapter or base_adapter())
        self.env = {**os.environ, "LNG_HOME": str(self.home), "LNG_DEDUPE_SECS": "0"}
        self.workers = 0

    def set_adapter(self, adapter):
        self.adapter = adapter
        self.adapter_path.write_text(json.dumps(adapter))

    def lng(self, *args, stdin=None):
        return subprocess.run([sys.executable, "-I", str(CLI), *args], input=stdin, capture_output=True,
                              text=True, env=self.env)

    def plan(self, units, edges=(), run="r1", companions=True):
        units, edges = list(units), list(edges)
        if companions:
            for u in list(units):
                if u.get("kind") == "tests" and not any(e["from"] == u["id"] for e in edges):
                    units.append(unit(f"{u['id']}-impl", [f"impl/{u['id']}/**"]))
                    edges.append({"from": u["id"], "to": f"{u['id']}-impl", "carries": "the tests"})
        path = self.tmp / f"plan-{run}.json"
        path.write_text(json.dumps({"run": run, "integration_worktree": str(self.integ),
                                    "adapter": str(self.adapter_path), "units": units, "edges": list(edges)}))
        return self.lng("plan", str(path))

    def dispatch(self, run="r1"):
        r = self.lng("next", "--run", run)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def worker(self, base):
        self.workers += 1
        path = self.tmp / f"w{self.workers}"
        sh(self.repo, "git", "worktree", "add", "-q", "-b", f"w{self.workers}", str(path), "main")
        sh(path, "git", "reset", "-q", "--hard", base)
        return path

    def commit(self, wt, rel, text):
        target = wt / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        sh(wt, "git", "add", "-A")
        sh(wt, "git", "commit", "-qm", f"edit {rel}")

    def transcript(self, prompt, extra=()):
        self.workers += 1
        path = self.tmp / f"t-{self.workers}.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": prompt}}, *extra]
        path.write_text("".join(json.dumps(x) + "\n" for x in lines))
        return path

    def gate(self, wt, prompt, agent_type="lng:worker", background=None, said="DONE a", transcript=None):
        event = {"hook_event_name": "SubagentStop", "agent_type": agent_type, "agent_id": "a1",
                 "agent_transcript_path": str(transcript or self.transcript(prompt)), "cwd": str(wt),
                 "stop_hook_active": False, "last_assistant_message": said}
        if background:
            event["background_tasks"] = background
        return self.lng("gate", stdin=json.dumps(event))

    def verdict(self, unit, run="r1"):
        path = self.home / "runs" / run / "units" / f"{unit}.verdict.json"
        return json.loads(path.read_text()) if path.exists() else None

    def state(self, run="r1"):
        return json.loads((self.home / "runs" / run / "state.json").read_text())


def unit(uid, scope, tests="none", **kw):
    return {"id": uid, "title": uid, "scope": scope, "done": [f"{uid} done"], "tests": tests, **kw}


class Case(unittest.TestCase):
    adapter = None

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.f = Fixture(self.t.name, self.adapter)

    def tearDown(self):
        self.t.cleanup()
