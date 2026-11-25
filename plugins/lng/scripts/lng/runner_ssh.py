import os
import re
import shlex
import signal
import subprocess
import tempfile
import uuid
from pathlib import Path

from .common import git

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3"]


def fail(rc, text):
    return {"rc": rc, "text": text, "status": "fail"}


def host_of(runner):
    host = runner.split(":", 2)[2] if runner.count(":") >= 2 else ""
    return host if HOST_RE.match(host) else None


def remote_script(check, head, ref, nonce, fetch):
    env = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in (check.get("env") or {}).items())
    get = (f"git -C \"$d/w\" fetch -q {shlex.quote(fetch)} {head}" if fetch
           else f"cat > \"$d/b.bundle\" || exit 71\ngit -C \"$d/w\" fetch -q \"$d/b.bundle\" {shlex.quote(ref)}")
    return (f"d=$(mktemp -d \"${{TMPDIR:-/tmp}}/lng-ssh.XXXXXX\") || exit 70\n"
            f"trap 'rm -rf \"$d\"' EXIT\n"
            f"git init -q \"$d/w\" || exit 72\n"
            f"{get} || exit 72\n"
            f"git -C \"$d/w\" checkout -q --detach {head} || exit 73\n"
            f"got=$(git -C \"$d/w\" rev-parse HEAD) || exit 73\n"
            f"[ \"$got\" = {head} ] || exit 74\n"
            f"echo \"LNG-{nonce} HEAD $got\"\n"
            f"cd \"$d/w\" || exit 75\n"
            f"{env}"
            f"sh -c {shlex.quote(check['cmd'])}\n"
            f"rc=$?\n"
            f"printf '\\nLNG-{nonce} EXIT %s\\n' \"$rc\"\n"
            f"exit $rc\n")


def verdict_of(text, nonce, head, rc):
    heads = re.findall(rf"^LNG-{nonce} HEAD (\S+)$", text, re.M)
    exits = re.findall(rf"^LNG-{nonce} EXIT (\d+)$", text, re.M)
    if rc != 0:
        return fail(rc, text)
    if heads != [head]:
        return fail("commit", text + "\nthe host did not confirm the checked commit")
    if exits != ["0"]:
        return fail("exit", text + "\nthe host did not report the command's exit code 0")
    return {"rc": 0, "text": text, "status": "pass"}


def make_bundle(root, ref, head, path):
    if git(root, "update-ref", ref, head).returncode:
        return "cannot create the scratch ref"
    try:
        r = git(root, "bundle", "create", str(path), ref)
        return None if r.returncode == 0 else r.stderr.strip() or "git bundle failed"
    finally:
        git(root, "update-ref", "-d", ref)


def talk(host, script, stdin_path, timeout):
    stdin = open(stdin_path, "rb") if stdin_path else subprocess.DEVNULL
    try:
        proc = subprocess.Popen(["ssh", *SSH_OPTS, "--", host, f"sh -c {shlex.quote(script)}"], stdin=stdin,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                start_new_session=True)
    except OSError as e:
        return "ssh", f"cannot start ssh: {e}"
    finally:
        if stdin_path:
            stdin.close()
    try:
        text, _ = proc.communicate(timeout=timeout)
        return proc.returncode, text
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        text, _ = proc.communicate()
        return "timeout", text + f"\nno result from {host} after {timeout} s"


def run(ctx, check):
    host = host_of(check.get("runner", ""))
    if host is None:
        return fail("host", f"bad ssh host in runner {check.get('runner')}")
    if not isinstance(check.get("cmd"), str) or not check["cmd"].strip():
        return fail("cmd", "an ssh check needs a cmd")
    if any(not ENV_RE.match(k) or not isinstance(v, str) for k, v in (check.get("env") or {}).items()):
        return fail("env", "bad environment variable name")
    head = ctx["head"]
    if not re.fullmatch(r"[0-9a-f]{40,64}", head):
        return fail("head", f"not a full commit id: {head}")
    fetch = (((ctx["adapter"].get("remotes") or {}).get(host)) or {}).get("fetch")
    nonce = uuid.uuid4().hex
    ref = f"refs/lng/ssh/{ctx['unit']['run']}/{ctx['unit']['id']}"
    script = remote_script(check, head, ref, nonce, fetch)
    timeout = check.get("timeout", 600)
    with tempfile.TemporaryDirectory(prefix="lng-bundle-") as tmp:
        bundle = None if fetch else Path(tmp) / "b.bundle"
        if bundle:
            problem = make_bundle(ctx["root"], ref, head, bundle)
            if problem:
                return fail("bundle", problem)
        rc, text = talk(host, script, bundle, timeout)
    return verdict_of(text, nonce, head, rc)
