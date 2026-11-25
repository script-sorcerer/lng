"""Whole-tree practice scan: the files to scan, every entry's scanner, practice.require, suppressions (spec 13.3,
13.6). Ticket 17's gate step calls `scan_all` at the head and at the base."""
import os
from pathlib import Path

from . import common
from . import practice_engines as engines
from . import practice_suppress as suppress
from .practice_format import applies, profiles

# Directories a walk never enters in a tree without .git (a scratch copy): version control and caches.
SKIP_DIRS = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox",
                       ".mypy_cache", ".pytest_cache", ".ruff_cache"})


def tracked_files(root):
    """Root-relative posix paths to scan. In a git worktree (root/.git exists, a dir or a worktree's file):
    `git ls-files`. Otherwise a walk that skips SKIP_DIRS and does not follow directory symlinks (a symlink
    is listed, so the engines count it as skipped)."""
    root = Path(root)
    if (root / ".git").exists():
        r = common.git(root, "ls-files", "-z")
        if r.returncode:
            raise SystemExit(f"git ls-files in {root}: {r.stderr.strip()}")
        return sorted(f for f in r.stdout.split("\0") if f)
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        keep = []
        for d in dirnames:
            if d in SKIP_DIRS:
                continue
            if (here / d).is_symlink():
                filenames.append(d)
            else:
                keep.append(d)
        dirnames[:] = keep
        files += [(here / f).relative_to(root).as_posix() for f in filenames]
    return sorted(files)


def _required(adapter):
    return set(((adapter or {}).get("practice") or {}).get("require", []))


def _off_ids(adapter):
    return {o.get("id") for o in ((adapter or {}).get("practice") or {}).get("off", []) if isinstance(o, dict)}


def scan_all(entries, root, adapter, files=None, known_ids=()):
    """{id: result} for every mechanical entry (review entries are left out) over `files` (default
    `tracked_files(root)`). A result is {"status": "ok"|"skipped"|"error", "reason"?, "findings",
    "suppressed", "skipped_files"}. A skipped scan of an engine in practice.require becomes "error".
    Findings under a valid `lng-allow` move to "suppressed"; malformed markers are findings of
    suppress.SUPPRESSION_ID, added to that entry's result (only in the files the entry applies to) or to a
    result of their own ("builtin": True), and none when practice.off turns the entry off.
    Callers decide which entries to pass (practice.off applied, only verified ones for the gate). A marker's
    id is known when it is a scanned entry, a practice.off id or in `known_ids`: pass every catalog id there,
    so that a marker for an entry left out of this scan (unverified, say) is not called malformed."""
    root = Path(root)
    table = profiles()

    def fits(entry, path):
        return applies(entry, path, table)

    files = tracked_files(root) if files is None else list(files)
    classified = engines.classify(root, files)
    need = _required(adapter)
    results = {}
    for entry in entries:
        if entry["engine"] == "review":
            continue
        r = engines.scan(entry, root, files, fits, classified)
        if r["status"] == "skipped" and entry["engine"] in need:
            r = dict(r, status="error",
                     reason=f"engine {entry['engine']} is required (practice.require): {r.get('reason', 'skipped')}")
        results[entry["id"]] = r
    known = {e["id"] for e in entries} | _off_ids(adapter) | set(known_ids) | {suppress.SUPPRESSION_ID}
    allows, malformed = suppress.collect(root, classified[0], known)
    suppress.apply(results, allows)
    # Malformed markers belong to the suppression entry: when it is scanned, only in the files it applies to
    # (its exclude keeps docs and the catalog out); when practice.off turns it off, nowhere; otherwise (no such
    # entry, or one the caller left out) in every readable file, as a builtin result.
    own_entry = next((e for e in entries if e["id"] == suppress.SUPPRESSION_ID), None)
    if suppress.SUPPRESSION_ID in _off_ids(adapter):
        malformed = []
    elif own_entry is not None:
        malformed = [f for f in malformed if fits(own_entry, f["file"])]
    if malformed:
        own = results.setdefault(suppress.SUPPRESSION_ID, {
            "status": "ok", "findings": [], "suppressed": [], "skipped_files": len(classified[1]), "builtin": True})
        seen = {(f["file"], f["line"]) for f in own["findings"]}
        own["findings"] += [f for f in malformed if (f["file"], f["line"]) not in seen]
    return results
