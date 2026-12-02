import functools
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("LNG_HOME") or Path.home() / ".cache" / "lng")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
UNIT_RE = re.compile(r"LNG-UNIT:\s*(\S+)")
MAX_ATTEMPTS = 3
TAIL = 40
WORKERS = {"lng:worker", "lng:test-author"}
RUNNING = {"working", "red", "no-verdict", "busy", "deferred", "error"}

MESSAGES = {
    "en": {
        "not_git": "the work is not inside a git worktree",
        "not_git_scope": "work in your own worktree",
        "in_integration": "edits are in the integration checkout, not in your own worktree",
        "in_integration_scope": "restore that checkout and do the unit in your own worktree",
        "no_base": "HEAD does not contain the base {base}",
        "no_base_scope": "no own commits: git reset --hard {full}; own commits: git merge {full}",
        "dirty": "uncommitted changes",
        "dirty_scope": "commit the unit's changes and delete stray files",
        "no_commits": "no commits after the base",
        "no_commits_scope": "implement the unit and commit",
        "outside": "files outside the unit's scope",
        "foreign": "the worktree did not start from the base: {n} commits in it are older than the unit ({sample}). With no commits of your own for this unit: git reset --hard {base}. Otherwise move your own commits onto the base (git rebase --onto {base} <their first parent>); never merge another branch",
        "foreign_scope": "start from the contract's base {full}; ",
        "needs_git": " The tests ran in a tree without .git and git failed there (not a git repository): if the suite needs the repository, the adapter needs tests.git: true, then lng plan again; this is the orchestrator's call, not yours.",
        "outside_scope": "restore them from the base (git checkout {base} -- <file>) and commit; ",
        "scope_line": "change only files matching: {masks}",
        "check_failed": "check {name} failed: {cmd} (exit {rc})",
        "check_failed_scope": "fix the cause inside the scope; do not weaken a test unless the unit says so; ",
        "exhausted": "; {n} attempts without green: the plan is wrong",
        "all_passed": "all checks passed",
        "hold": "lane 3: hard to reverse, a person decides",
        "tests_review": "lane {lane}: a person approves the tests before the implementation",
        "manual_pending": "waiting for manual evidence: {names}",
        "busy": "the heavy-check lock was busy for more than {secs} s",
        "deferred": "the quick checks passed; these run outside the stop hook: {names}",
        "run_state": "{n} tool calls touched lng run state or ran orchestrator commands (lng merge, approve, equivalent, evidence...); only the orchestrator does that. Your transcript keeps these calls, so no later stop of yours can be green: stop now; the orchestrator starts a fresh agent",
        "stop_for_fresh": "Stop now and do nothing else: this red does not clear for you.",
        "tree_moved": "the checks changed tracked files or HEAD, so they did not test the committed tree; make the commands leave tracked files alone (or commit what they generate) and finish again",
        "attempt": "attempt {n} of {max}",
        "fix_and_stop": "Fix only this, commit, and finish again: the gate re-checks when you stop.",
    },
    "ru": {
        "not_git": "работа не в git worktree",
        "not_git_scope": "работай в своём worktree",
        "in_integration": "правки в интеграционном checkout, а не в своём worktree",
        "in_integration_scope": "верни там всё как было и сделай единицу в своём worktree",
        "no_base": "HEAD не содержит базу {base}",
        "no_base_scope": "нет своих коммитов: git reset --hard {full}; есть: git merge {full}",
        "dirty": "есть незакоммиченные изменения",
        "dirty_scope": "закоммить изменения единицы, лишние файлы удали",
        "no_commits": "нет коммитов после базы",
        "no_commits_scope": "сделай единицу и закоммить",
        "outside": "файлы вне границ единицы",
        "foreign": "worktree начат не с базы: {n} коммитов в нём старше единицы ({sample}). Если своих коммитов для этой единицы нет: git reset --hard {base}. Иначе перенесите свои коммиты на базу (git rebase --onto {base} <родитель первого из них>); не сливайте другие ветки",
        "foreign_scope": "начните с базы из контракта {full}; ",
        "needs_git": " Тесты шли в дереве без .git, и git там упал (not a git repository): если набору нужен репозиторий, адаптеру нужно tests.git: true и снова lng plan; это решает оркестратор, не вы.",
        "outside_scope": "верни их к базе (git checkout {base} -- <файл>) и закоммить; ",
        "scope_line": "меняй только файлы по маскам: {masks}",
        "check_failed": "проверка {name} не прошла: {cmd} (exit {rc})",
        "check_failed_scope": "исправь причину внутри границ; тест не ослабляй, если этого нет в задаче; ",
        "exhausted": "; {n} попытки без зелёного — проблема в плане",
        "all_passed": "все проверки прошли",
        "hold": "полоса 3: трудно откатить, решает человек",
        "tests_review": "полоса {lane}: тесты одобряет человек до реализации",
        "manual_pending": "ждём ручного подтверждения: {names}",
        "busy": "замок тяжёлых проверок занят дольше {secs} с",
        "deferred": "быстрые проверки прошли; вне хука остановки идут: {names}",
        "run_state": "{n} вызовов инструментов трогали состояние прогона lng или запускали команды оркестратора (lng merge, approve, equivalent, evidence...); это делает только оркестратор. Эти вызовы остаются в твоём транскрипте, поэтому ни одна твоя следующая остановка не будет зелёной: остановись; оркестратор запустит свежего агента",
        "stop_for_fresh": "Остановись и больше ничего не делай: этот red для тебя не снимается.",
        "tree_moved": "проверки изменили отслеживаемые файлы или HEAD, то есть проверили не закоммиченное дерево; пусть команды не трогают отслеживаемые файлы (или закоммитьте то, что они создают), и завершите снова",
        "attempt": "попытка {n} из {max}",
        "fix_and_stop": "Исправь только это, закоммить и заверши работу снова: gate перепроверит при остановке.",
    },
}


def msg(lang, key, **kw):
    table = MESSAGES.get(lang) or MESSAGES["en"]
    return (table.get(key) or MESSAGES["en"][key]).format(**kw)


@functools.lru_cache(maxsize=4096)
def glob_re(pattern):
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def matches(path, patterns):
    return any(glob_re(p).match(path) for p in patterns or [])


def literal_prefix(pattern):
    return re.split(r"[*?\[]", pattern, maxsplit=1)[0]


def overlap(p, q):
    wild_p, wild_q = literal_prefix(p) != p, literal_prefix(q) != q
    if not wild_p and not wild_q:
        return p == q
    if not wild_p:
        return matches(p, [q])
    if not wild_q:
        return matches(q, [p])
    a, b = literal_prefix(p), literal_prefix(q)
    if not (a.startswith(b) or b.startswith(a)):
        return False
    return _segments_meet(p.split("/"), q.split("/"))


def _segment_meets(a, b):
    """False only when no single path segment can match both masks."""
    wild_a, wild_b = literal_prefix(a) != a, literal_prefix(b) != b
    if not wild_a or not wild_b:
        return a == b if not (wild_a or wild_b) else bool(glob_re(a if wild_a else b).match(b if wild_a else a))
    head_a, head_b = literal_prefix(a), literal_prefix(b)
    tail_a, tail_b = re.split(r"[*?\]]", a)[-1], re.split(r"[*?\]]", b)[-1]
    return (head_a.startswith(head_b) or head_b.startswith(head_a)) and (tail_a.endswith(tail_b) or tail_b.endswith(tail_a))


def _segments_meet(sp, sq):
    """A necessary condition for two wildcard masks to share a path: segments before the first `**` and after the
    last one must meet pairwise, and a mask without `**` fixes the depth."""
    deep_p, deep_q = any("**" in x for x in sp), any("**" in x for x in sq)
    if not deep_p and not deep_q and len(sp) != len(sq):
        return False
    for x, y in zip(sp, sq):
        if "**" in x or "**" in y:
            break
        if not _segment_meets(x, y):
            return False
    for x, y in zip(reversed(sp), reversed(sq)):
        if "**" in x or "**" in y:
            break
        if not _segment_meets(x, y):
            return False
    for fixed, deep, other in ((sp, deep_p, sq), (sq, deep_q, sp)):
        if not deep and len([x for x in other if "**" not in x]) > len(fixed):
            return False
    return True


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def out(root, *args):
    r = git(root, *args)
    if r.returncode:
        raise SystemExit(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def changed_files(root, base, head="HEAD"):
    return [f for f in out(root, "-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", f"{base}...{head}").splitlines() if f]


def load(path, default=None):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else default


def save(path, data, readonly=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    if path.exists() and readonly:
        path.chmod(0o644)
    os.replace(tmp, path)
    if readonly:
        path.chmod(0o444)


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def run_dir(run):
    if not ID_RE.match(run or ""):
        raise SystemExit(f"bad run id: {run!r} (a-z, 0-9, dash)")
    return HOME / "runs" / run


def trace(**fields):
    HOME.mkdir(parents=True, exist_ok=True)
    with open(HOME / "gate.log", "a") as f:
        f.write(json.dumps({"at": now(), **fields}, ensure_ascii=False) + "\n")


def tail(text, lines=TAIL):
    return "\n".join((text or "").rstrip().splitlines()[-lines:])


def die(text, code=1):
    print(text, file=sys.stderr)
    raise SystemExit(code)
