#!/usr/bin/python3
"""hx — leader/worker agent harness for herdr + coding-agent CLIs.

Leader  : Claude Code (Opus) — plans, creates tasks, reviews, approves/rejects.
Workers : `hx dispatch` hands queued tasks to worker slots (w1..wN). Each task runs in its own git worktree,
          opened as a herdr sub-workspace under the leader, with one of the agent CLIs
          (Antigravity agy, Claude Code, Codex, OpenCode, pi).
Accounts: every account keeps its sign-in in its own directory (~/.hx/accounts/<name>/), signed in once,
          balanced automatically. `hx auth add` sets up a new one.
"""
import argparse
import base64
import datetime
import fnmatch
import hashlib
import json
import marshal
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import uuid
import sys
import tempfile
import threading
import time
import types
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

WIN = os.name == "nt"
MAC = sys.platform == "darwin"
if WIN:
    import ctypes
    import msvcrt
else:
    import fcntl

REAL_HOME = Path(os.environ.get("HX_REAL_HOME") or Path.home())
HX_HOME = Path(os.environ.get("HX_HOME") or REAL_HOME / ".hx")
CONFIG_PATH = HX_HOME / "config.json"
STATE_DIR = HX_HOME / "state"
ACC_STATE = STATE_DIR / "accounts.json"
ACC_LOCK = STATE_DIR / "accounts.lock"
SRC_DIR = Path(__file__).resolve().parent
# ~/.hx/leader.md overrides the leader prompt that ships next to hx.py
LEADER_PROMPT = HX_HOME / "leader.md" if (HX_HOME / "leader.md").exists() else SRC_DIR / "leader.md"

DEFAULT_CONFIG = {
    "agy_path": shutil.which("agy") or str(REAL_HOME / ".local/bin/agy"),
    "claude_path": "claude",
    "leader_model": "opus",
    # Claude Code's own "opus"/"sonnet" aliases can lag behind a new release: hx sends these IDs instead, so
    # leader_model "opus", claude:opus and claude:sonnet@medium run the newest model. Update here on a release.
    "claude_aliases": {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6"},
    "leader_agent": "claude",       # "claude" | "agy" (Gemini leader, see leader_agy_cmd)
    "leader_account": "",           # agy leader: which Antigravity account's quota the leader uses
    "leader_agy_model": "gemini-4-neon-high",
    # Gemini leader only: when leader_account's Gemini quota (5h or weekly) is used up, the dispatcher swaps the
    # leader for a Claude Code leader on `account` (`model`) and back once the quota has reset or both windows are
    # below resume_below_pct. State: <repo>/.hx/leader_mode.json; `hx leader-mode`, `hx leader --mode ...`.
    "leader_fallback": {"enabled": True, "agent": "claude", "account": "acc1", "model": "claude-opus-5-6",
                        "resume_below_pct": 90},
    # auto = leader runs tests/builds without asking you (Claude Code auto mode)
    "leader_permission_mode": "auto",
    # push the base branch after every approved merge (only if the remote exists)
    "auto_push": True,
    # team mode: after the leader reviewed and approved, merge the PR right away (`gh pr merge --squash`)
    # instead of waiting for you. Off = you merge PRs on GitHub.
    "auto_merge": False,
    "push_remote": "origin",
    "workers": 3,
    # machines hx can drive over SSH: `hx --on win up "goal"`. ssh = host alias in ~/.ssh/config (as seen from
    # the other machine); repos_root maps ~/Developer/<repo> here to <repos_root>/<repo> there.
    # "machine" names this computer (default: the first entry whose os matches). Example:
    #   {"mac": {"ssh": "mac", "os": "mac", "repos_root": "~/Developer"},
    #    "win": {"ssh": "mypc", "os": "windows", "repos_root": "C:\\Users\\me\\Developer"}}
    "machines": {},
    "machine": "",
    # herdr session hx uses ("" = the default session that a plain `herdr` attaches to)
    "herdr_session": "",
    # terminal backend hx opens its workspace in:
    #   "herdr" — the herdr TUI server (`herdr`)
    #   "hc"    — the herdr desktop app (herdr-core `hc` + `herdr-app`): leader and task workers show up as tabs
    #             of a space "hx · <repo>" in the app
    #   "auto"  — keep the backend a repo's live session already uses; otherwise hc when the app is running,
    #             else herdr.  (`hx up --mux hc|herdr` overrides it for one start)
    # Optional "hc_path" / "herdr_app_path" point at the binaries when they are not on PATH.
    "mux": "auto",
    # Antigravity workers run as an interactive `agy` in a child terminal (instead of `agy -p`) so the herdr
    # app lists them as agents under their task tab. Only with the hc backend; also settable per repo in
    # <repo>/.hx/settings.json. Experimental: completion is "the agent's turn ended", the report is a file.
    "agy_interactive": False,
    # same for Claude Code workers (`claude:*` models): an interactive claude in a child terminal listed under the
    # leader in the herdr app instead of `claude -p`. Needs the hc backend; also settable per repo.
    "claude_interactive": False,
    # same for pi workers (`pi:*` models)
    "pi_interactive": False,
    # services that answer one request at a time per key: the pi workers of an account take turns there, so with
    # 2 account_slots one worker thinks while the other runs its tools (pi/one-request.ts)
    "pi_one_request_hosts": ["inference.coralbricks.ai"],
    # worker accounts, in order (`hx auth add` appends; `hx auth renumber` closes gaps)
    "accounts": [],
    # agent CLI binaries when they are not on PATH: {"codex": "/path/to/codex"}
    "agent_paths": {},
    # tier -> models in priority order; the next one is used only when the earlier ones are out of quota.
    # Plain IDs are Antigravity models; other agents use "<agent>:<model>" — claude:opus, codex:default,
    # opencode:anthropic/claude-sonnet-4-6, pi:default ("default" = that CLI's own default model).
    "tiers": {
        "hard": ["claude-opus-5-5-high", "gemini-4-carbon-high", "claude:opus", "gemini-4-neon-high",
                 "gemini-4-hydrogen-xhigh"],
        # Helium (newer, cheaper and stronger than Hydrogen) runs on the Plus/Free accounts: normal work and
        # research go there first, Hydrogen when Helium's quota is gone, Claude after that
        "normal": ["gemini-helium-high", "gemini-4-hydrogen-high", "claude-sonnet-5-5-medium", "claude:sonnet@medium"],
        "easy": ["gemini-helium-low", "gemini-4-hydrogen-low", "claude:haiku"],
        "research": ["gemini-helium-high", "gemini-helium-medium", "gemini-4-hydrogen-high", "claude:sonnet@medium"],
    },
    # used only when every account is out of quota for all of a tier's models
    "fallback_models": ["claude:sonnet"],
    # what each plan may run (patterns on model IDs; agy's own list still applies) and its rank: when several
    # accounts can run a model, the lowest rank goes first, so paid quota is kept for what only it can do.
    # Set an account's plan with `hx auth plan acc3 pro`; accounts without a plan run anything at rank 0 except Fable.
    # A user config's "plans" adds to / replaces these by name.
    "plans": {
        "free": {"rank": 1, "models": ["gemini-helium-*", "gemini-4-hydrogen-*"]},  # Google AI Free / Plus
        "plus": {"rank": 2, "models": ["gemini-helium-*", "gemini-4-hydrogen-*"]},
        # pro leaves Helium/Hydrogen to the cheaper accounts: its Gemini quota is shared with Carbon/Neon
        "pro": {"rank": 3, "models": ["gemini-4-carbon-*", "gemini-4-neon-*", "claude-*"]},
        # Claude Pro: no Fable (`claude:fable` runs only on a Max account, and only when asked for with -m)
        "claude-pro": {"rank": 0, "models": ["claude:*opus*", "claude:*sonnet*", "claude:*haiku*"]},
        # Claude Max: everything, Fable included (Fable needs a plan that lists it; plan-less accounts never get it)
        "max": {"rank": 0, "models": ["*"]},
    },
    "task_timeout": "60m",
    "quota_cooldown_min": 30,
    # tasks one account runs at once: by account name, else by agent kind ("*" = the rest)
    "account_slots": {"claude": 2, "antigravity": 2, "*": 2},
    # leave quota for the leader: an account past these 5h / weekly percentages takes no new task
    # (e.g. {"acc5": {"h5": 70, "week": 80}} when acc5 is the login the leader runs under)
    "reserve": {},
    # pause starting tasks while this many finished ones wait for the leader's review (0 = never)
    "review_backlog": 4,
    # 503 "no capacity" etc. — not the account's fault: wait and retry
    "capacity_retries": 5,
    "capacity_wait_sec": 60,
    "account_error_patterns": ["verify your account", "not eligible", "please sign in", "launch the cli without arguments"],
    "quota_patterns": ["RESOURCE_EXHAUSTED", "quota", "rate limit", "rate-limit",
                       "exhausted", "usage limit", "too many requests"],
    "notify_leader": True,
    "poll_sec": 3,
    # keep the Mac awake (idle + system sleep on AC) while hx workers are running; the display may still sleep
    "prevent_sleep": True,
    # how often workers check GitHub for merged PRs (`hx sync` checks immediately)
    "pr_sync_sec": 300,
    # delete build caches (target/, build/) in .hx/wt: finished worktrees go entirely; a review/failed task's
    # cache goes after keep_hours (the next attempt rebuilds it). Never running/queued tasks or live runners.
    # Cargo output that agents leave in their temp scratch folders goes after scratch_hours without a write.
    # Below min_free_gb on the repo's or the temp drive, keep_hours and scratch_hours shrink to 1 hour.
    "cache_janitor": {"enabled": True, "keep_hours": 6, "scratch_hours": 2, "min_free_gb": 60},
    # hold back NEW tasks while the machine is busy (running ones go on): CPU percent averaged over a minute,
    # free memory and free disk space in GB; start_gap_sec between two starts. 0 = no limit.
    "load_guard": {"max_cpu": 85, "min_free_ram_gb": 3, "min_free_disk_gb": 20, "start_gap_sec": 20},
    # environment for every worker, e.g. {"CARGO_INCREMENTAL": "0", "CARGO_BUILD_JOBS": "3"}: worktrees are built
    # a few times and thrown away, so incremental caches and debug info mostly wear out the SSD
    "worker_env": {},
    # share compiled Rust crates between the worktrees with sccache, when it is installed: true, or the cache size
    # such as "20G" (true = 20G). The dispatcher runs its server; without it a build compiles as usual.
    "sccache": False,
    # workers and their builds run below normal priority, so the desktop stays usable
    "worker_low_priority": True,
    # Windows: workers, their builds and tests together may use this share (percent) of the logical processors. The
    # first ones (the fast cores) stay free for the desktop. 100 = no limit.
    "worker_cpu_share": 100,
    # with worker_cpu_share: give the workers the first processors instead and leave the last (slow) ones free. On
    # processors with fast and slow cores a build then takes little more than half the time. The share may reach into
    # the slow cores: the dispatcher tells Windows not to keep the low-priority builds on those (`fast_cores_too`).
    "worker_cpu_fast_first": False,
    # close a task's worker/agent terminals (hc `<repo>-t-NNN`, `-agy`) once it is merged/cancelled/closed;
    # the dispatcher also sweeps leftovers every 10 minutes
    "close_task_terminals": True,
    # point every worker's cargo at one <repo>/.hx/cargo-target (unless CARGO_TARGET_DIR is set)
    "shared_cargo_target": False,
    # dotfiles symlinked from your real HOME into each account HOME so tools keep working
    "home_links": [".gitconfig", ".ssh", ".npmrc", ".nvm", ".cargo", ".rustup", ".pyenv",
                   ".bun", ".deno", ".config/git", ".gradle", ".m2", ".docker", ".zshrc"],
}

ACTIVE = ("queued", "running")
C = {"r": "\033[31m", "g": "\033[32m", "y": "\033[33m", "b": "\033[34m", "m": "\033[35m",
     "c": "\033[36m", "d": "\033[2m", "B": "\033[1m", "0": "\033[0m"}
if not sys.stdout.isatty():
    C = {k: "" for k in C}
STATUS_COLOR = {"backlog": "d", "queued": "y", "running": "c", "review": "m", "pr": "b", "merged": "g",
                "failed": "r", "cancelled": "d", "closed": "d"}
DONE = ("merged", "cancelled", "closed")


# ───────────────────────────── utils ─────────────────────────────

def die(msg, code=1):
    print(f"{C['r']}hx: {msg}{C['0']}", file=sys.stderr)
    sys.exit(code)


def now():
    return time.time()


def ts(t=None):
    return datetime.datetime.fromtimestamp(t or now()).strftime("%Y-%m-%d %H:%M:%S")


def read_json(p, default=None):
    # Windows refuses to open a file for a moment while another process replaces it (write_json): retry
    for attempt in range(12):
        try:
            with open(p) as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return default
        except PermissionError:
            if not WIN or attempt == 11:
                raise
            time.sleep(0.05 * (attempt + 1))


def write_json(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + f".tmp{os.getpid()}")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    # On Windows, os.replace is refused (WinError 5/32) while another process has the target open, e.g. a
    # concurrent `hx ls` reading it. That is momentary: retry, and as a last resort write in place.
    for attempt in range(12):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if not WIN:
                raise
            time.sleep(0.05 * (attempt + 1))
    try:
        with open(p, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


@contextmanager
def flock(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        if WIN:
            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    pass  # LK_LOCK gives up after ~10s; keep waiting
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            return
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def run(cmd, cwd=None, check=True, env=None, capture=True):
    r = subprocess.run(cmd, cwd=cwd, env=env, text=True,
                       stdout=subprocess.PIPE if capture else None,
                       stderr=subprocess.STDOUT if capture else None)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd))} failed:\n{r.stdout or ''}")
    return r


def git(repo_dir, *args, check=True):
    return run(["git", "-C", str(repo_dir), *args], check=check)


def replace_process(cmd, env=None):
    """exec on Unix; Windows has no real exec, so run it and exit with its code."""
    if WIN:
        exe = shutil.which(cmd[0], path=(env or os.environ).get("PATH")) or cmd[0]
        sys.exit(subprocess.call([exe, *cmd[1:]], env=env))
    if env is None:
        os.execvp(cmd[0], cmd)
    os.execvpe(cmd[0], cmd, env)


def pid_alive(pid, started=None):
    """started: proc_start() recorded with the pid — a live pid with another start time is a reused pid."""
    if not pid or int(pid) <= 0:
        return False  # os.kill(0, …) targets the whole process group and would always "succeed"
    if WIN:  # os.kill(pid, 0) would send CTRL_C_EVENT on Windows
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        alive = bool(ok) and code.value == 259  # STILL_ACTIVE
    else:
        try:
            os.kill(pid, 0)
            alive = True
        except (OSError, TypeError):
            alive = False
    if alive and started is not None:
        cur = proc_start(pid)
        return cur is None or cur == started
    return alive


def proc_start(pid):
    """Start time of a process as an opaque value (None if unknown): tells a pid apart from its later reuse."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if WIN:
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        try:
            ft = [ctypes.c_ulonglong() for _ in range(4)]  # creation, exit, kernel, user (FILETIME)
            return ft[0].value if k.GetProcessTimes(h, *[ctypes.byref(x) for x in ft]) else None
        finally:
            k.CloseHandle(h)
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])  # field 22: starttime
    except (OSError, ValueError, IndexError):
        pass
    try:
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


_MY_START = []


def my_start():
    if not _MY_START:
        _MY_START.append(proc_start(os.getpid()))
    return _MY_START[0]


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    user = read_json(CONFIG_PATH, {})
    plans = cfg["plans"]
    cfg.update(user)
    # plans merge by name: a config written before a plan was added (e.g. claude-pro) still has it
    cfg["plans"] = {**plans, **(user.get("plans") or {})}
    return cfg


def ensure_global():
    HX_HOME.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        write_json(CONFIG_PATH, DEFAULT_CONFIG)


# ───────────────────────────── herdr ─────────────────────────────

def herdr_env():
    env = dict(os.environ)
    s = load_config().get("herdr_session")
    # inside a herdr pane the socket is inherited; outside, pick the configured session (default if empty)
    if s and not env.get("HERDR_SOCKET_PATH") and not env.get("HERDR_SESSION"):
        env["HERDR_SESSION"] = s
    return env


def herdr_run(*args, timeout=60):
    try:
        return subprocess.run(["herdr", *args], env=herdr_env(), capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def herdr(*args, timeout=60):
    """Run a herdr API command → (result dict or None, error text)."""
    r = herdr_run(*args, timeout=timeout)
    if r is None:
        return None, "herdr not available"
    try:
        out = json.loads(r.stdout or "{}")
    except ValueError:
        out = {}
    if r.returncode != 0 or "result" not in out:
        return None, (r.stderr or r.stdout or "").strip()
    return out["result"], ""


def herdr_up():
    return herdr("workspace", "list")[0] is not None


def spawn_detached(cmd, log_path, env=None):
    """Start a background process that outlives this terminal."""
    log = open(log_path, "a")
    kw = dict(env=env or dict(os.environ), stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    if WIN:
        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP: the process gets a hidden console of its own, so nothing it
        # starts (git, hc, agy, a re-executed python) opens a visible console window — DETACHED_PROCESS did.
        flags = 0x08000000 | 0x00000200
        if cmd and cmd[0] == sys.executable and "-X" not in cmd:  # main() would re-exec itself with -X utf8
            cmd = [cmd[0], "-X", "utf8", *cmd[1:]]
        try:
            return subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kw)  # + BREAKAWAY_FROM_JOB
        except OSError:
            return subprocess.Popen(cmd, creationflags=flags, **kw)
    return subprocess.Popen(cmd, start_new_session=True, **kw)


def herdr_workspaces():
    res, _ = herdr("workspace", "list")
    return {w["workspace_id"]: w for w in (res or {}).get("workspaces", [])}


def ensure_herdr_server():
    """Start a headless herdr server if none is running; panes live there and `herdr` attaches to it."""
    if not shutil.which("herdr"):
        die("herdr not found — " + ("irm https://herdr.dev/install.ps1 | iex" if WIN else "brew install herdr"))
    if herdr_up():
        return False
    if over_ssh_mac():
        print(f"{C['y']}warning: starting the herdr server from an SSH session — accounts whose sign-in sits in "
              f"the macOS keychain may fail in it. Better: open herdr once on the Mac itself.{C['0']}")
    spawn_detached(["herdr", "server"], STATE_DIR / "herdr-server.log", herdr_env())
    for _ in range(50):
        time.sleep(0.2)
        if herdr_up():
            return True
    die("could not start the herdr server (see ~/.hx/state/herdr-server.log)")


def pane_run(pane, command):
    if is_hc(pane):
        return ({}, "") if hc_send(pane, command) else (None, "hc send failed")
    return herdr("pane", "run", pane, command)


def start_leader(pane, command):
    """pane_run for the leader's start line. A new hc terminal may not be at its prompt yet, so the line can be
    lost (the pane then sits at an empty shell): send, then check for an agent and send again if there is none."""
    if not is_hc(pane):
        return pane_run(pane, command)
    for _ in range(3):
        time.sleep(2)
        pane_run(pane, command)
        for _ in range(12):
            time.sleep(1.5)
            if hc_is_claude(pane):
                return {}, ""
    return None, "leader did not start"


def pane_procs(pane):
    """Command lines of the pane's foreground processes ('' if none / unknown)."""
    if is_hc(pane):
        return hc_procs(pane)
    res, _ = herdr("pane", "process-info", "--pane", pane)
    procs = ((res or {}).get("process_info") or {}).get("foreground_processes") or []
    return "\n".join(p.get("cmdline", "") for p in procs)


def send_to_pane(pane, text):
    """Submit one message to the agent in a pane. False if no agent is up there or it sits at a dialog."""
    # only through a recognised agent: text typed into a bare shell (leader not started yet / exited) is lost
    if is_hc(pane):  # hc send would happily type into a shell, so check for Claude (and no open dialog) first
        t = hc_live().get(pane) or {}
        return str(t.get("agent", "")).lower().startswith(("claude", "antigravity", "agy", "gemini"))             and t.get("status") != "blocked" and hc_send(pane, text)
    res, _ = herdr("agent", "prompt", pane, text)
    return res is not None


def pane_agent_status(pane):
    """The agent state herdr / hc report for a pane: idle, working, blocked, done, unknown — or None when no
    state is reported (no agent recognised there, or a backend without state detection)."""
    if is_hc(pane):
        t = hc_live().get(pane) or {}
        return t.get("status")
    res, _ = herdr("agent", "get", pane)
    if not isinstance(res, dict):
        return None
    info = res.get("agent") if isinstance(res.get("agent"), dict) else res
    return info.get("status")



# ───────────────────────── herdr app (herdr-core `hc` + `herdr-app`) ─────────────────────────
# The desktop app keeps terminals in herdr-core (`hc`) and shows them through `herdr-app`. A terminal started
# with the label `herdr.space=<space id>` appears as a tab of that space, so hx opens one space per repo
# ("hx · <repo>") and every terminal (leader, one per running task) is a tab in it. hc terminal addresses
# ("t7") play the role herdr pane ids play in the session file. Both backends stay available (config "mux").

NO_WINDOW = 0x08000000 if WIN else 0  # CREATE_NO_WINDOW: don't flash a console for hc / herdr-app calls
HC_ADDR = re.compile(r"^(?:[\w.-]+/)?t\d[0-9a-z]*$")  # t95, t1f4: ids grow into base 36


def is_hc(pane):
    return bool(pane) and bool(HC_ADDR.match(str(pane)))


def _tool_path(name, subdir):
    found = shutil.which(name)
    if found:
        return found
    if WIN:
        p = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / subdir / f"{name}.exe"
        if p.exists():
            return str(p)
    return None


def hc_bin():
    return load_config().get("hc_path") or _tool_path("hc", "herdr-core")


def app_bin():
    return load_config().get("herdr_app_path") or _tool_path("herdr-app", "herdr-app")


def _tool_json(binary, args, timeout):
    if not binary:
        return None, "not installed"
    # hc tags text sent from inside an hc terminal as `<hc from="tN">…</hc>` (HC_TERMINAL_ID). hx is not a person
    # in a terminal: a tagged shell line fails, and a tagged leader message reads as another terminal talking
    env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
    try:
        r = subprocess.run([binary, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    try:
        out = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        out = {"text": r.stdout}
    if r.returncode != 0 or (isinstance(out, dict) and out.get("error")):
        err = out.get("error") if isinstance(out, dict) else ""
        return None, str(err or r.stderr or r.stdout).strip()
    return out, ""


def hc(*args, timeout=60):
    """Run an hc command → (parsed JSON or None, error text)."""
    return _tool_json(hc_bin(), args, timeout)


def app(*args, timeout=60):
    """Run a herdr-app command → (parsed JSON or None, error text)."""
    return _tool_json(app_bin(), args, timeout)


def hc_text(*args, timeout=60):
    b = hc_bin()
    if not b:
        return ""
    try:
        r = subprocess.run([b, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout


def hc_up():
    return hc("ls")[0] is not None


def app_up():
    return app("status")[0] is not None


def hc_available():
    """hc + the app window are both there (the app is what shows hc terminals)."""
    return bool(hc_bin() and app_bin()) and hc_up() and app_up()


def ensure_hc():
    """Make sure the core and the app window are up; returns True if hx had to start the core."""
    if not hc_bin() or not app_bin():
        die("herdr desktop app not found (hc / herdr-app) — install it from https://herdr.dev, "
            "or set \"mux\": \"herdr\" in ~/.hx/config.json")
    started = False
    if not hc_up():
        hc("server", "start", timeout=30)
        started = True
        for _ in range(25):
            time.sleep(0.2)
            if hc_up():
                break
    if not hc_up():
        die("could not reach herdr-core (hc server start failed)")
    if not app_up():
        die("the herdr app window is not open — start herdr-app first (hx shows the leader and workers there)")
    return started


def hc_terminals():
    res, _ = hc("ls")
    return (res or {}).get("terminals", []) if isinstance(res, dict) else []


def hc_live():
    """{address: terminal} of the live hc terminals."""
    return {t["address"]: t for t in hc_terminals() if t.get("state") == "live"}


def hc_term(addr):
    res, _ = hc("get", addr)
    return res if isinstance(res, dict) and res.get("address") else None


def hc_term_state(addr):
    """Is the terminal still there? → ("live" | "ended" | "unknown", record). A lookup that fails (hc too slow
    on a loaded machine, daemon restarting) is "unknown", never "ended": only an answer from hc ends a run."""
    res, err = hc("get", addr)
    if isinstance(res, dict) and res.get("address"):
        return ("live" if res.get("state") == "live" else "ended"), res
    return ("ended" if "not_found" in err else "unknown"), {}


def hc_procs(addr):
    t = hc_term(addr)
    fg = (t or {}).get("foreground") or {}
    return " ".join(fg.get("argv") or [])


def hc_is_claude(addr):
    t = hc_live().get(addr) or {}
    return str(t.get("agent", "")).lower().startswith(("claude", "antigravity", "agy", "gemini"))


def hc_send(addr, text):
    res, _ = hc("send", addr, text)
    return res is not None


def hc_rid(repo):
    import hashlib
    return hashlib.md5(str(repo.root).lower().encode()).hexdigest()[:8]


def hc_name(repo, suffix):
    """Terminal name (unique among live terminals, a-z 0-9 - _, ≤32): <repo>-leader, <repo>-t-003."""
    slug = re.sub(r"[^a-z0-9_-]+", "-", repo.root.name.lower()).strip("-")[:18] or "repo"
    name = f"{slug}-{suffix}"
    t = hc_term(name)
    if t and t.get("state") == "live" and (t.get("labels") or {}).get("hx.repo") != hc_rid(repo):
        name = f"{slug}-{hc_rid(repo)[:4]}-{suffix}"  # another repo with the same folder name is using it
    return name[:32]


def app_spaces():
    res, _ = app("ls")
    return (res or {}).get("spaces", []) if isinstance(res, dict) else []


def app_find_tab(term):
    """(space, tab) that currently shows the hc terminal."""
    for s in app_spaces():
        for t in s.get("tabs", []):
            if any(x.get("terminal") == term for x in t.get("terminals", [])):
                return s, t
    return None, None


def hc_rename_tab(term, name):
    for _ in range(15):  # the tab shows up a moment after the terminal starts
        _, tab = app_find_tab(term)
        if tab:
            app("do", "tab.rename", "--id", tab["id"], "--name", name)
            return tab["id"]
        time.sleep(0.2)
    return None


def hc_spawn(repo, space, suffix, cwd, role, task=None):
    """Start a shell terminal as a tab of `space`. It has no parent and outlives whoever called hx."""
    args = ["run", "--bg", "--no-parent", "--outlive-parent", "--no-notify", "--name", hc_name(repo, suffix),
            "--cwd", str(cwd), "--label", f"herdr.space={space}", "--label", f"hx.repo={hc_rid(repo)}",
            "--label", f"hx.role={role}"]
    if task:
        args += ["--label", f"hx.task={task}"]
    res, err = hc(*args)
    if not res or not res.get("address"):
        return None, err
    return res["address"], ""


def hc_kill(addr):
    """End a terminal and forget its record (its tab closes with it)."""
    hc("kill", addr)
    hc("rm", addr)


def hc_kill_agent(repo, tid):
    """End the task's interactive agy terminal, if one is running."""
    t = hc_term(hc_name(repo, f"{tid.lower()}-agy"))
    if t and t.get("state") == "live" and (t.get("labels") or {}).get("hx.repo") == hc_rid(repo):
        hc_kill(t["address"])


def hc_task_terminals(repo, terms=None):
    """[(address, name, task id)] of this repo's task terminals (`<repo>-t-003`, `<repo>-t-003-agy`, also the
    `<repo>-<rid4>-t-003` form), whatever their state. A terminal labelled for another repo is not ours."""
    slug = re.sub(r"[^a-z0-9_-]+", "-", repo.root.name.lower()).strip("-")[:18] or "repo"
    rid = hc_rid(repo)
    pat = re.compile(rf"^{re.escape(slug)}(?:-{rid[:4]})?-(t-\d+)(?:-agy)?$")
    found = []
    for t in (hc_terminals() if terms is None else terms):
        m = pat.match(str(t.get("name") or ""))
        if not m or not t.get("address"):
            continue
        labels = t.get("labels")
        if labels is None:
            labels = (hc_term(t["address"]) or {}).get("labels") or {}
        if labels.get("hx.repo") not in (None, rid) or labels.get("hx.role") == "leader":
            continue
        found.append((t["address"], t["name"], m.group(1).upper()))
    return found


def task_runner_alive(repo, tid):
    """A worker slot still has a live `hx run` for the task."""
    for p in repo.workers.glob("w*.json"):
        w = read_json(p, {})
        if w.get("task") == tid and pid_alive(w.get("pid"), w.get("pstart")):
            return True
    return False


def hc_close_task_terminals(repo, tid=None, terms=None, log=None, unknown=False):
    """Close (hc kill + hc rm) the worker/agent terminals of finished tasks so their tabs go away.
    tid: only that task's terminals; else every task terminal of the repo. Only tasks that are merged/
    cancelled/closed (or, with unknown=True, have no task file) — never one with a live runner, never the leader."""
    cfg = load_config()
    if not cfg.get("close_task_terminals", True) or not hc_bin():
        return []
    leader = read_json(repo.session, {}).get("leader_pane")
    closed = []
    try:
        found = hc_task_terminals(repo, terms)
    except Exception:
        return []
    for addr, name, t_id in found:
        if tid and t_id != tid.upper():
            continue
        if addr == leader or str(leader or "").endswith("/" + addr):
            continue
        p = repo.tpath(t_id)
        st = read_json(p, {}).get("status") if p.exists() else None
        if st not in DONE and not (unknown and st is None):
            continue
        if task_runner_alive(repo, t_id):
            continue
        try:
            hc_kill(addr)
            closed.append(name)
        except Exception:
            pass
    if closed and log:
        log(f"closed {len(closed)} finished task terminal(s): {', '.join(closed)}")
    return closed


def finish_task_terminals(repo, tid):
    """A task just became merged/cancelled/closed: its worker + agent terminals are no longer needed."""
    try:
        hc_close_task_terminals(repo, tid)
    except Exception:
        pass


def hc_find_leader(repo):
    """The live leader terminal of this repo, if any."""
    for t in hc_terminals():
        if t.get("state") == "live" and t.get("name", "").endswith("leader"):
            full = hc_term(t["address"]) or {}
            lab = full.get("labels") or {}
            if lab.get("hx.repo") == hc_rid(repo) and lab.get("hx.role") == "leader":
                return t["address"]
    return None


def hc_find_workspaces(repo):
    """Same shape as find_hx_workspaces: spaces named `hx · <repo>` that still hold this repo's leader."""
    leader = hc_find_leader(repo)
    found = []
    for s in app_spaces():
        if s.get("name") != ws_label(repo):
            continue
        panes = {}
        if leader and any(x.get("terminal") == leader for t in s.get("tabs", []) for x in t.get("terminals", [])):
            panes["leader"] = leader
        found.append({"id": s["id"], "panes": panes, "mux": "hc"})
    return found


def hc_new_workspace(repo):
    """Open the space `hx · <repo>` in the app with the leader terminal as its first tab → (space, leader)."""
    res, err = app("do", "space.new", "--name", ws_label(repo), "--folder", str(repo.root), "--focus", "true")
    if not res or not res.get("space"):
        die(f"could not create the app space: {err}")
    space, first_tab = res["space"], res.get("tab")
    leader, err = hc_spawn(repo, space, "leader", repo.root, "leader")
    if not leader:
        app("do", "space.close", "--id", space, "--confirmed", "true")
        die(f"could not start the leader terminal: {err}")
    hc_rename_tab(leader, "leader")
    if first_tab:  # the space came with a bare shell tab; the leader replaces it
        app("do", "tab.close", "--id", first_tab, "--confirmed", "true")
    return space, leader


def hc_close_workspace(repo, sess):
    """End the leader + task terminals and close the space (records are removed too)."""
    for tid in list(task_ws_map(repo)):
        hc_kill_agent(repo, tid)
    addrs = [e.get("pane") for e in task_ws_map(repo).values() if is_hc(e.get("pane"))]
    if is_hc(sess.get("leader_pane")):
        addrs.append(sess["leader_pane"])
    if sess.get("workspace"):
        app("do", "space.close", "--id", sess["workspace"], "--confirmed", "true")
    for a in addrs:
        hc_kill(a)


# ───────────────────────────── repo / tasks ─────────────────────────────

_TASKS = {}  # folder -> {file name: ((mtime, size), task)}, see Repo.all


class Repo:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.dir = self.root / ".hx"
        self.tasks = self.dir / "tasks"
        self.logs = self.dir / "logs"
        self.wt = self.dir / "wt"
        self.workers = self.dir / "workers"
        self.lock = self.dir / "lock"
        self.session = self.dir / "session.json"
        self.settings_path = self.dir / "settings.json"
        self.epics = self.dir / "epics"

    @property
    def mode(self):
        """team = approve opens a PR (default) · solo = approve merges + pushes directly."""
        return read_json(self.settings_path, {}).get("mode", "team")

    def ensure(self):
        for d in (self.tasks, self.logs, self.wt, self.workers, self.epics):
            d.mkdir(parents=True, exist_ok=True)
        common = git(self.root, "rev-parse", "--git-common-dir").stdout.strip()
        excl = (self.root / common if not os.path.isabs(common) else Path(common)) / "info" / "exclude"
        excl.parent.mkdir(parents=True, exist_ok=True)
        cur = excl.read_text() if excl.exists() else ""
        if ".hx/" not in cur.split():
            with open(excl, "a") as f:
                f.write(("" if cur.endswith("\n") or not cur else "\n") + ".hx/\n")
        return self

    # task io
    def tpath(self, tid):
        return self.tasks / f"{tid}.json"

    def load(self, tid):
        tid = norm_tid(tid)
        t = read_json(self.tpath(tid))
        if not t:
            die(f"task {tid} not found")
        return t

    def save(self, t):
        t["updated"] = now()
        write_json(self.tpath(t["id"]), t)

    def all(self):
        """Every task, in the order of the file names. The dispatcher asks several times every few seconds and a
        repo has hundreds of finished tasks: only files that changed are opened (each opening costs a virus scan
        on Windows). The caller gets its own copies."""
        out, files = [], {}
        try:
            with os.scandir(self.tasks) as entries:
                for e in entries:
                    if e.name.startswith("T-") and e.name.endswith(".json"):
                        st = e.stat()
                        files[e.name] = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return out
        cache = _TASKS.setdefault(str(self.tasks), {})
        for name in set(cache) - set(files):
            cache.pop(name, None)
        for name in sorted(files):
            known = cache.get(name)
            if known and known[0] == files[name]:
                out.append(marshal.loads(known[1]))
                continue
            t = read_json(self.tasks / name)
            if t:
                # a file written a moment ago may change again within one tick of the clock: read it again next time
                if time.time_ns() - files[name][0] > 2_000_000_000:
                    cache[name] = (files[name], marshal.dumps(t))
                out.append(t)
        return out

    def next_id(self):
        n = 0
        for p in self.tasks.glob("T-*.json"):
            try:
                n = max(n, int(p.stem[2:]))
            except ValueError:
                pass
        return f"T-{n + 1:03d}"

    def current_branch(self):
        return git(self.root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def norm_tid(tid):
    tid = str(tid).upper()
    if tid.isdigit():
        tid = f"T-{int(tid):03d}"
    if not tid.startswith("T-"):
        tid = "T-" + tid
    return tid


def find_repo(arg=None, create=True):
    start = Path(arg or os.environ.get("HX_REPO") or os.getcwd()).expanduser().resolve()
    # if we are inside a task worktree, jump to the owning repo
    parts = start.parts
    if ".hx" in parts:
        start = Path(*parts[:parts.index(".hx")])
    r = run(["git", "-C", str(start), "rev-parse", "--show-toplevel"], check=False)
    if r.returncode != 0:
        die(f"{start} is not inside a git repository (run `git init` first)")
    repo = Repo(r.stdout.strip())
    if create:
        repo.ensure()
    return repo


def deps_ok(repo, t):
    for d in t.get("depends_on") or []:
        dt = read_json(repo.tpath(d))
        if not dt or dt["status"] != "merged":
            return False
    return True


# ───────────────────────────── github ─────────────────────────────

LABELS = {"hx:epic": ("5319e7", "hx long-term plan"), "hx:task": ("0e8a16", "hx worker task")}


def gh(repo, *args, check=True):
    if not shutil.which("gh"):
        die("gh is not installed (brew install gh)")
    return run(["gh", *args], cwd=repo.root, check=check)


def gh_ok(repo):
    if not shutil.which("gh"):
        return False, "gh not installed — brew install gh"
    if run(["gh", "auth", "status"], check=False).returncode != 0:
        return False, "gh not signed in — run `gh auth login`"
    if run(["gh", "repo", "view", "--json", "nameWithOwner"], cwd=repo.root, check=False).returncode != 0:
        return False, "repo has no GitHub remote — `gh repo create` or `git remote add origin …`"
    return True, ""


def require_gh(repo, why="this"):
    ok, reason = gh_ok(repo)
    if not ok:
        die(f"GitHub is required for {why}: {reason}")


def ensure_labels(repo):
    marker = repo.dir / "labels_ok"
    if marker.exists():
        return
    for name, (color, desc) in LABELS.items():
        gh(repo, "label", "create", name, "--color", color, "--description", desc, "--force", check=False)
    marker.write_text(ts())


def gh_number(out, kind):
    m = re.findall(rf"https://\S+/{kind}/(\d+)", out or "")
    if not m:
        die(f"could not parse gh output:\n{out}")
    url = re.findall(rf"https://\S+/{kind}/\d+", out)[-1]
    return int(m[-1]), url


def issue_create(repo, title, body, label):
    ensure_labels(repo)
    r = gh(repo, "issue", "create", "--title", title, "--body", body or "-", "--label", label)
    return gh_number(r.stdout, "issues")


def link_sub_issue(repo, parent, child):
    """Attach child as a GitHub sub-issue of parent; fall back to a task-list line in the parent body."""
    cid = gh(repo, "api", f"repos/{{owner}}/{{repo}}/issues/{child}", "--jq", ".id", check=False).stdout.strip()
    if cid.isdigit():
        r = gh(repo, "api", "-X", "POST", f"repos/{{owner}}/{{repo}}/issues/{parent}/sub_issues",
               "-F", f"sub_issue_id={cid}", check=False)
        if r.returncode == 0:
            return
    body = gh(repo, "issue", "view", str(parent), "--json", "body", "--jq", ".body", check=False).stdout
    gh(repo, "issue", "edit", str(parent), "--body", body.rstrip() + f"\n- [ ] #{child}", check=False)


def has_remote(repo, cfg):
    return git(repo.root, "remote", "get-url", cfg.get("push_remote", "origin"), check=False).returncode == 0


def resolve_base(repo, cfg, t):
    """team mode branches from the freshly fetched remote base (merged PRs live there)."""
    remote = cfg.get("push_remote", "origin")
    if repo.mode == "team" and has_remote(repo, cfg):
        git(repo.root, "fetch", "-q", remote, t["base"], check=False)
        ref = f"{remote}/{t['base']}"
        if git(repo.root, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0:
            return ref
    return t["base"]


def sync_prs(repo, cfg=None, force=False):
    """Detect PRs merged/closed on GitHub → mark tasks merged (unblocks dependents)."""
    if not shutil.which("gh"):
        return []
    cfg = cfg or load_config()
    changed = []
    with flock(repo.lock):
        stamp = repo.dir / "last_sync"
        if not force and stamp.exists() and now() - stamp.stat().st_mtime < cfg["pr_sync_sec"]:
            return []
        stamp.write_text(ts())
        for t in repo.all():
            if t["status"] != "pr" or not t.get("pr"):
                continue
            r = gh(repo, "pr", "view", str(t["pr"]), "--json", "state", check=False)
            if r.returncode != 0:
                continue
            try:
                state = json.loads(r.stdout)["state"]
            except (ValueError, KeyError):
                continue
            if state == "MERGED":
                t["status"] = "merged"
                t["merged_at"] = now()
            elif state == "CLOSED":
                t["status"] = "closed"
            else:
                continue
            repo.save(t)
            remove_worktree(repo, t, delete_branch=True)
            changed.append(t)
    if changed:
        cfg = cfg or load_config()
        for t in changed:
            unblocked = [x["id"] for x in repo.all() if x["status"] == "queued"
                         and t["id"] in (x.get("depends_on") or []) and deps_ok(repo, x)]
            extra = f" → unblocked {', '.join(unblocked)}" if unblocked else ""
            notify_leader(repo, cfg, f"PR #{t['pr']} ({t['id']}) {t['status']}{extra}")
    return changed


# ───────────────────────────── accounts ─────────────────────────────

def acc_dir(name):
    return HX_HOME / "accounts" / name


def acc_home(name):
    return acc_dir(name) / "home"


def prepare_home(cfg, name):
    home = acc_home(name)
    home.mkdir(parents=True, exist_ok=True)
    for rel in cfg.get("home_links", []):
        src, dst = REAL_HOME / rel, home / rel
        if src.exists() and not dst.exists() and not dst.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                dst.symlink_to(src, target_is_directory=src.is_dir())
            except OSError:  # Windows without symlink rights: junction for dirs, copy for files
                if src.is_dir():
                    run(["cmd", "/d", "/c", "mklink", "/J", str(dst), str(src)], check=False)
                else:
                    shutil.copy2(src, dst)
    return home


KEYCHAIN_PW = "hx-local"  # local-only keychain per account HOME; the OAuth files sit next to it anyway


def ensure_keychain(home):
    """agy runs with a fake HOME, where macOS finds no keychain and pops up "Keychain Not Found".
    Give each account HOME its own keychain. It is named hx.keychain-db because a file named
    login.keychain-db is tied to the macOS login password and can't be unlocked with -p; the
    login.keychain-db symlink makes macOS pick it up as the default keychain."""
    d = home / "Library" / "Keychains"
    kc = d / "hx.keychain-db"
    env = dict(os.environ, HOME=str(home))
    if not kc.exists():
        d.mkdir(parents=True, exist_ok=True)
        run(["security", "create-keychain", "-p", KEYCHAIN_PW, str(kc)], env=env, check=False)
        run(["security", "set-keychain-settings", str(kc)], env=env, check=False)  # no auto-lock
        link = d / "login.keychain-db"
        if not link.exists() and not link.is_symlink():
            link.symlink_to("hx.keychain-db")
    # keychains lock after reboot; unlock before every agy run (cheap no-op when already unlocked)
    run(["security", "unlock-keychain", "-p", KEYCHAIN_PW, str(kc)], env=env, check=False)


# Variables that bind a process to one account. A process started from an account-bound session (the fallback
# leader runs under its account) inherits them, and every child would silently use that account's sign-in.
ACCOUNT_VARS = ("HX_ACCOUNT", "HX_REAL_HOME", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "CODEX_HOME",
                "PI_CODING_AGENT_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")
# what agy_env sets on top (HOME-style overrides, the fake SSH session, gh's config)
AGY_VARS = ("HOME", "USERPROFILE", "APPDATA", "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "GH_CONFIG_DIR")
FAKE_SSH = {"SSH_CONNECTION": "127.0.0.1 0 127.0.0.1 22", "SSH_CLIENT": "127.0.0.1 0 22", "SSH_TTY": "/dev/pts/0"}


def _under_accounts(v):
    root = os.path.normcase(os.path.abspath(str(HX_HOME / "accounts")))
    try:
        p = os.path.normcase(os.path.abspath(str(v)))
    except (TypeError, ValueError):
        return False
    return p == root or p.startswith(root + os.sep)


def clean_env(base=None, drop_key=True):
    """`base` (os.environ) without any account binding: the account vars are dropped, an account HOME is put back
    to the real one. drop_key=False keeps ANTHROPIC_API_KEY (the base for building an account's own env)."""
    env = dict(os.environ if base is None else base)
    for k in ("HX_ACCOUNT", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "PI_CODING_AGENT_DIR") + \
            (("ANTHROPIC_API_KEY",) if drop_key else ()):
        env.pop(k, None)
    for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "GH_CONFIG_DIR"):
        if k in env and _under_accounts(env[k]):
            env.pop(k)
    for k, v in FAKE_SSH.items():
        if env.get(k) == v:
            env.pop(k)
    if _under_accounts(env.get("HOME", "")):
        env["HOME"] = str(REAL_HOME)
    if WIN:
        if _under_accounts(env.get("USERPROFILE", "")):
            env["USERPROFILE"] = str(REAL_HOME)
        if _under_accounts(env.get("APPDATA", "")):
            env["APPDATA"] = str(REAL_HOME / "AppData" / "Roaming")
    return env


def agy_env(cfg, name):
    env = clean_env(drop_key=False)
    home = prepare_home(cfg, name)
    if MAC:
        ensure_keychain(home)
    env["HOME"] = str(home)
    if WIN:  # agy keeps its sign-in under the user profile / roaming app data
        env["USERPROFILE"] = str(home)
        env["APPDATA"] = str(home / "AppData" / "Roaming")
        (home / "AppData" / "Roaming").mkdir(parents=True, exist_ok=True)
        # agy stores its token in ONE Windows Credential Manager entry (gemini:antigravity) shared by every
        # HOME, so a second account would silently reuse the first one's sign-in. agy skips the OS keyring
        # when it thinks it runs over SSH and uses file storage under this account's HOME instead.
        env.setdefault("SSH_CONNECTION", "127.0.0.1 0 127.0.0.1 22")
        env.setdefault("SSH_CLIENT", "127.0.0.1 0 22")
        env.setdefault("SSH_TTY", "/dev/pts/0")
    env["HX_REAL_HOME"] = str(REAL_HOME)
    env["HX_ACCOUNT"] = name
    # the account HOME has no GitHub sign-in: keep gh on the real one (a Gemini leader runs `hx approve` from here)
    if "GH_CONFIG_DIR" not in env:
        for g in (REAL_HOME / "AppData" / "Roaming" / "GitHub CLI", REAL_HOME / ".config" / "gh"):
            if (g / "hosts.yml").exists():
                env["GH_CONFIG_DIR"] = str(g)
                break
    return env


# ───────────────────────────── agents ─────────────────────────────
# An account belongs to one agent CLI. Its sign-in lives in ~/.hx/accounts/<name>/ (a separate HOME for agy,
# a separate config dir for the others), so several accounts of the same service work side by side.

AGENTS = {
    "antigravity": {"bin": "agy", "title": "Antigravity CLI (agy)", "login": "Google account",
                    "install": "install the Antigravity CLI (agy) from https://antigravity.google"},
    "claude": {"bin": "claude", "title": "Claude Code", "login": "Claude Pro/Max subscription or Console",
               "install": "curl -fsSL https://claude.ai/install.sh | bash"},
    "codex": {"bin": "codex", "title": "OpenAI Codex CLI", "login": "ChatGPT account or API key",
              "install": "npm install -g @openai/codex"},
    "opencode": {"bin": "opencode", "title": "OpenCode", "login": "any provider (Anthropic, OpenAI, ...)",
                 "install": "npm install -g opencode-ai"},
    "pi": {"bin": "pi", "title": "pi coding agent", "login": "subscription OAuth or API key (/login)",
           "install": "npm install -g @earendil-works/pi-coding-agent"},
}
KIND_ALIASES = {"agy": "antigravity", "ag": "antigravity", "gemini": "antigravity", "cc": "claude",
                "claude-code": "claude", "oc": "opencode"}
# what `hx auth add` offers to put into the tiers for a new account ("default" = the CLI's own default model)
AGENT_TIER_MODELS = {
    "claude": {"hard": "opus", "normal": "sonnet", "easy": "haiku"},
    "codex": {"hard": "default", "normal": "default"},
    "opencode": {"normal": "default"},
    "pi": {"normal": "default"},
}
# the cheapest model for `hx auth test`
AGENT_TEST_MODEL = {"antigravity": "gemini-helium-low", "claude": "haiku"}
# sign-in problems of the non-agy CLIs (agy's are in config account_error_patterns)
AGENT_AUTH_ERRORS = ["not logged in", "please run /login", "authentication_error", "invalid api key",
                     "invalid x-api-key", "login required", "no models available"]
# `hx auth add` starts from the service you have an account with (like `opencode auth login` or pi's /login)
# and runs it through the first installed CLI in "via". "pi" = pi's provider id.
PROVIDERS = [
    {"id": "antigravity", "title": "Google · Antigravity", "note": "Google account — Gemini 4, Claude 4.6, GPT-OSS",
     "via": ["antigravity"], "auth": "oauth"},
    {"id": "anthropic", "title": "Anthropic · Claude Pro/Max", "note": "subscription sign-in",
     "via": ["claude", "pi"], "auth": "oauth", "pi": "anthropic"},
    {"id": "anthropic-key", "title": "Anthropic · API key", "note": "console.anthropic.com key",
     "via": ["claude", "pi"], "auth": "key", "pi": "anthropic"},
    {"id": "openai-codex", "title": "OpenAI · ChatGPT Plus/Pro", "note": "subscription sign-in (Codex)",
     "via": ["codex", "pi"], "auth": "oauth", "pi": "openai-codex"},
    {"id": "openai-key", "title": "OpenAI · API key", "note": "platform.openai.com key",
     "via": ["codex", "pi"], "auth": "key", "pi": "openai"},
    {"id": "github-copilot", "title": "GitHub Copilot", "note": "subscription sign-in",
     "via": ["pi"], "auth": "oauth", "pi": "github-copilot"},
    {"id": "xai", "title": "xAI · Grok subscription", "note": "subscription sign-in",
     "via": ["pi"], "auth": "oauth", "pi": "xai"},
    {"id": "kimi-coding", "title": "Kimi Code", "note": "subscription sign-in",
     "via": ["pi"], "auth": "oauth", "pi": "kimi-coding"},
    {"id": "openrouter", "title": "OpenRouter", "note": "sign-in", "via": ["pi"], "auth": "oauth", "pi": "openrouter"},
    {"id": "api-key", "title": "Other API key", "note": "Gemini API, DeepSeek, Mistral, Groq, …",
     "via": ["pi"], "auth": "key"},
    {"id": "opencode", "title": "Other providers via OpenCode", "note": "OpenCode's own provider list",
     "via": ["opencode"], "auth": "oauth"},
]
# API-key providers pi knows (its provider id, name)
PI_KEY_PROVIDERS = [
    ("google", "Google Gemini API"), ("deepseek", "DeepSeek"), ("mistral", "Mistral"), ("groq", "Groq"),
    ("xai", "xAI"), ("openrouter", "OpenRouter"), ("cerebras", "Cerebras"), ("fireworks", "Fireworks"),
    ("together", "Together AI"), ("moonshotai", "Moonshot (Kimi)"), ("zai", "Z.ai coding plan"),
    ("minimax", "MiniMax"), ("huggingface", "Hugging Face"), ("vercel-ai-gateway", "Vercel AI Gateway"),
    ("nvidia", "NVIDIA NIM"), ("anthropic", "Anthropic"), ("openai", "OpenAI"),
]


def norm_kind(kind):
    k = (kind or "antigravity").strip().lower()
    return KIND_ALIASES.get(k, k)


def acc_kind(name):
    p = acc_dir(name) / "kind"
    return norm_kind(p.read_text()) if p.exists() else "antigravity"


def acc_label(name):
    p = acc_dir(name) / "label"
    return p.read_text().strip() if p.exists() else ""


def acc_meta(name, key):
    """provider (PROVIDERS id) · pi_provider · auth (oauth | key), written by `hx auth add`."""
    p = acc_dir(name) / key
    return p.read_text().strip() if p.exists() else ""


def acc_key_path(name):
    return acc_dir(name) / "api_key"


def write_secret(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def parse_model(model):
    """'claude:opus' → ('claude', 'opus'); a plain ID is an Antigravity model."""
    if ":" in model:
        k, rest = model.split(":", 1)
        if norm_kind(k) in AGENTS:
            return norm_kind(k), rest
    return "antigravity", model


def claude_model(cfg, m):
    """'opus' → 'claude-opus-5-6' (config claude_aliases); full IDs and other names pass through."""
    return (cfg.get("claude_aliases") or {}).get(m, m)


def agent_bin(cfg, kind):
    if kind == "antigravity":
        return cfg["agy_path"]
    b = cfg.get("agent_paths", {}).get(kind) or shutil.which(AGENTS[kind]["bin"])
    if b:
        return b
    for d in (REAL_HOME / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), REAL_HOME / ".pi/agent/bin"):
        if (d / AGENTS[kind]["bin"]).exists():
            return str(d / AGENTS[kind]["bin"])
    return AGENTS[kind]["bin"]


def agent_installed(cfg, kind):
    b = agent_bin(cfg, kind)
    return bool(shutil.which(b) or Path(b).exists())


def account_env(cfg, name):
    """Environment that points the account's agent CLI at the account's own sign-in."""
    kind = acc_kind(name)
    if kind == "antigravity":
        return agy_env(cfg, name)
    env = dict(clean_env(drop_key=False), HX_REAL_HOME=str(REAL_HOME), HX_ACCOUNT=name)
    d = acc_dir(name) / kind
    d.mkdir(parents=True, exist_ok=True)
    if kind == "claude":
        env["CLAUDE_CONFIG_DIR"] = str(d)
        env.pop("CLAUDECODE", None)  # set when hx itself was started from a Claude Code session
        if acc_key_path(name).exists():
            env["ANTHROPIC_API_KEY"] = acc_key_path(name).read_text().strip()
    elif kind == "codex":
        env["CODEX_HOME"] = str(d)
    elif kind == "opencode":
        for var, sub in (("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"),
                         ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache")):
            (d / sub).mkdir(exist_ok=True)
            env[var] = str(d / sub)
    elif kind == "pi":
        env["PI_CODING_AGENT_DIR"] = str(d)
        env["HX_ONE_REQUEST_HOSTS"] = ",".join(cfg.get("pi_one_request_hosts") or [])
    return env


def pi_ext_args():
    f = SRC_DIR / "pi" / "one-request.ts"
    return ["-e", str(f)] if f.exists() else []


def agent_cmd(cfg, model, prompt, wt):
    """Non-interactive run of `model` ('kind:model') on `prompt` inside worktree `wt`."""
    kind, m = parse_model(model)
    b = agent_bin(cfg, kind)
    opt = [] if m in ("", "default") else [m]
    if kind == "antigravity":
        # --add-dir is required: without it agy works in its own scratch dir instead of the worktree
        return [b, "-p", prompt, "--model", m, "--dangerously-skip-permissions",
                "--print-timeout", cfg["task_timeout"], "--add-dir", str(wt)]
    if kind == "claude":
        # claude:sonnet@medium → --model sonnet --effort medium
        m, _, effort = m.partition("@")
        m = claude_model(cfg, m)
        return [b, "-p", prompt, "--dangerously-skip-permissions", "--add-dir", str(wt)] + \
               (["--model", m] if m not in ("", "default") else []) + (["--effort", effort] if effort else [])
    if kind == "codex":
        return [b, "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-C", str(wt)] + \
               (["-m", m] if opt else []) + [prompt]
    if kind == "opencode":
        return [b, "run"] + (["--model", m] if opt else []) + [prompt]
    if kind == "pi":
        return [b, "-p", "--no-session"] + pi_ext_args() + (["--model", m] if opt else []) + [prompt]
    die(f"unknown agent '{kind}'")


def type_into(argv, env, text, cwd=None, delay=2.5):
    """Run an interactive CLI in this terminal and type `text` into it once it is up (pi's /login <provider>)."""
    if WIN:
        print(f"type {C['B']}{text.strip()}{C['0']} when it is up")
        return subprocess.call(argv, env=env, cwd=cwd)
    import pty
    import struct
    import termios
    size = shutil.get_terminal_size()
    t0, state = time.time(), {"fd": None, "last": time.time()}

    def typist():
        # once the CLI has drawn its screen and gone quiet for a moment, type the text
        while time.time() - t0 < 30:
            time.sleep(0.2)
            if state["fd"] is not None and time.time() - t0 > delay and time.time() - state["last"] > 0.8:
                try:
                    os.write(state["fd"], text.encode())
                except OSError:
                    pass
                return

    def master_read(fd):
        if state["fd"] is None:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", size.lines, size.columns, 0, 0))
            state["fd"] = fd
            threading.Thread(target=typist, daemon=True).start()
        data = os.read(fd, 4096)
        state["last"] = time.time()
        return data
    saved, here = dict(os.environ), os.getcwd()
    try:
        os.environ.clear()
        os.environ.update(env)
        if cwd:
            os.chdir(cwd)
        return pty.spawn(argv, master_read)
    finally:
        os.environ.clear()
        os.environ.update(saved)
        os.chdir(here)


def ask_secret(prompt):
    import getpass
    try:
        v = getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        die("cancelled")
    if not v:
        die("no key entered")
    return v


def agent_login(cfg, name, key=None):
    """Sign-in for the account: OAuth in the CLI's own flow, or store an API key where that CLI reads it."""
    kind, auth, pprov = acc_kind(name), acc_meta(name, "auth") or "oauth", acc_meta(name, "pi_provider")
    env, b = account_env(cfg, name), agent_bin(cfg, kind)
    if auth == "key":
        key = key or ask_secret("API key (input hidden): ")
        if kind == "claude":
            write_secret(acc_key_path(name), key)
        elif kind == "codex":
            r = subprocess.run([b, "login", "--with-api-key"], input=key, text=True, env=env)
            return r.returncode
        elif kind == "pi":
            p = acc_dir(name) / "pi" / "auth.json"
            data = read_json(p, {}) or {}
            data[pprov] = {"type": "api_key", "key": key}
            write_secret(p, json.dumps(data, indent=2))
        return 0
    if kind == "antigravity":
        print("agy opens the Google sign-in. Use the account you want for this slot.")
        print(f"After it shows the prompt, exit with {C['B']}/exit{C['0']} or Ctrl+C twice.\n")
        return subprocess.call([b], env=env, cwd=str(acc_home(name)))
    if kind == "claude":
        label = acc_label(name)
        return subprocess.call([b, "auth", "login", "--claudeai"] + (["--email", label] if "@" in label else []), env=env)
    if kind == "codex":
        return subprocess.call([b, "login"], env=env)
    if kind == "opencode":
        return subprocess.call([b, "auth", "login"], env=env)
    if kind == "pi":
        print(f"pi opens on its sign-in for {C['B']}{pprov}{C['0']}. Finish it in the browser, then type "
              f"{C['B']}/exit{C['0']} (if the sign-in doesn't appear, type /login {pprov}).\n")
        return type_into([b], env, f"/login {pprov}\r", cwd=str(acc_dir(name)))
    die(f"unknown agent '{kind}'")


def agent_signed_in(cfg, name, timeout=40):
    """Ask the CLI whether the account is signed in (no model request)."""
    kind = acc_kind(name)
    env, b = account_env(cfg, name), agent_bin(cfg, kind)
    try:
        if kind == "antigravity":
            r = subprocess.run([b, "models"], env=env, cwd=str(acc_home(name)), stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=timeout)
            return r.returncode == 0 and "sign in" not in (r.stdout + r.stderr).lower()
        if kind == "claude":
            if acc_key_path(name).exists():
                return True  # API key: `hx auth test` makes the real check
            r = subprocess.run([b, "auth", "status"], env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=timeout)
            return bool(re.search(r'"loggedIn":\s*true', r.stdout))
        if kind == "codex":
            r = subprocess.run([b, "login", "status"], env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=timeout)
            return r.returncode == 0 and "not logged in" not in (r.stdout + r.stderr).lower()
        if kind == "opencode":
            p = acc_dir(name) / "opencode" / "data" / "opencode" / "auth.json"
            return p.exists() and len(read_json(p, {}) or {}) > 0
        if kind == "pi":
            prov = acc_meta(name, "pi_provider")
            cmd = [b, "auth", "check", "--json"] + (["--provider", prov] if prov else [])
            if not prov:  # set up by hand: any provider pi can list a model for
                cmd = [b, "--list-models", "--offline"]
            r = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
            out = (r.stdout + r.stderr).lower()
            return r.returncode == 0 and "no models available" not in out and '"not_ready"' not in out
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return False


def model_family(model):
    kind, mid = parse_model(model)
    if kind != "antigravity":
        m = mid.lower().split("@")[0]
        fam = next((f for f in ("fable", "opus", "sonnet", "haiku") if f in m), m)
        return f"{kind}:{fam}"
    m = mid.lower()
    for x in ("neon", "argon", "carbon", "helium"):  # each Gemini model has its own quota
        if "gemini" in m and x in m:
            return f"gemini-{x}"
    if "gemini" in m and "pro" in m:
        return "gemini-pro"
    if "gemini" in m and "hydrogen" in m:
        return "gemini-hydrogen"
    if "gemini" in m and "flash" in m:
        return "gemini-flash"
    if m.startswith("claude"):
        return "claude-opus" if "opus" in m else "claude-sonnet" if "sonnet" in m else "claude"
    if "gpt-oss" in m:
        return "gpt-oss"
    return m


def over_ssh_mac():
    """macOS keychains are tied to the GUI login session; an SSH session can't read them."""
    return MAC and bool(os.environ.get("SSH_CONNECTION"))


def check_auth(cfg, name, timeout=40):
    """True if the account is signed in; keeps the `authed` marker the balancer reads up to date."""
    ok = agent_signed_in(cfg, name, timeout)
    marker = acc_dir(name) / "authed"
    if not ok and over_ssh_mac() and marker.exists():
        return True  # keychain-stored sign-ins can't be read from an SSH session; keep the last local result
    if ok and (acc_dir(name) / "blocked").exists():
        return False  # models works but real requests were refused; `hx auth test` clears this
    if ok:
        marker.write_text(ts())
    elif marker.exists():
        marker.unlink()
    return ok


def acc_state_load():
    return read_json(ACC_STATE, {})


def acc_entry(st, name):
    e = st.setdefault(name, {})
    e.setdefault("runs", 0)
    e.setdefault("seconds", 0.0)
    e.setdefault("by_family", {})
    e.setdefault("cooldown", {})
    e.setdefault("inflight", [])
    e.setdefault("last_used", 0)
    e["inflight"] = [x for x in e["inflight"] if pid_alive(x.get("pid"), x.get("pstart"))]
    return e


def acc_plan(cfg, name):
    """(plan name, {"rank", "models"}) — no plan: everything, rank 0."""
    plan = acc_meta(name, "plan")
    return plan, cfg.get("plans", {}).get(plan) or {"rank": 0, "models": ["*"]}


def plan_allows(cfg, name, model):
    kind, mid = parse_model(model)
    plan, spec = acc_plan(cfg, name)
    if model_family(model) == "claude:fable" and not (plan and plan in cfg.get("plans", {})):
        return False  # Fable only on an account whose plan says so (`hx auth plan accN max`), never by default
    pats = spec.get("models") or ["*"]
    # match the normalized form, so `cc:opus` is checked as `claude:opus`
    return any(fnmatch.fnmatchcase(mid if kind == "antigravity" else f"{kind}:{mid}", p) for p in pats)


def account_runs(name, model, cfg=None):
    """The account's CLI and plan cover the model (agy offers it, for pi the provider matches)."""
    kind, mid = parse_model(model)
    if acc_kind(name) != kind or not account_offers(name, model):
        return False
    if not plan_allows(cfg or load_config(), name, model):
        return False
    prov = acc_meta(name, "pi_provider")
    if kind == "pi" and prov and "/" in mid:
        return mid.split("/", 1)[0] == prov
    return True


def account_slots(cfg, name):
    sl = cfg.get("account_slots") or {}
    return int(sl.get(name) or sl.get(acc_kind(name)) or sl.get("*") or 0)  # 0 = no limit


def over_reserve(cfg, name):
    """The account is past the share kept for the leader (config: reserve)."""
    lim = (cfg.get("reserve") or {}).get(name)
    if not lim or acc_kind(name) != "claude":
        return False
    try:
        u = claude_usage(name) or {}
    except Exception:
        return False
    return any((u.get(w) or {}).get("pct", 0) >= lim[w] for w in ("h5", "week") if w in lim)


def agy_quota_wait(name, model):
    """Epoch until which an Antigravity account's quota for this model is used up (0 = usable or unknown).
    Gemini models count against `gem`, Claude / GPT-OSS against `tp`, each with a 5h and a weekly cap."""
    if acc_kind(name) != "antigravity":
        return 0
    try:
        u = agy_usage(name) or {}
    except Exception:
        return 0
    g = u.get("gem" if "gemini" in model.lower() else "tp") or {}
    wait = 0
    for pct, at in ((g.get("h5"), g.get("resets_at")), (g.get("week"), g.get("week_resets_at"))):
        if pct is not None and pct >= 99.5:
            try:
                wait = max(wait, parse_ts(at)) if at else max(wait, now() + 1800)
            except (ValueError, TypeError):
                wait = max(wait, now() + 1800)
    return wait if wait > now() else 0


def claude_quota_wait(name):
    """Epoch until which a Claude account is out of quota (0 = usable or unknown): its 5h or weekly window is
    used up (>= 99.5%). The caps are the account's, shared by every Claude model, so this holds for all of them."""
    if acc_kind(name) != "claude":
        return 0
    try:
        u = claude_usage(name) or {}
    except Exception:
        return 0
    wait = 0
    for w in ("h5", "week"):
        x = u.get(w) or {}
        if (x.get("pct") or 0) >= 99.5:
            try:
                wait = max(wait, parse_ts(x["resets_at"]) if x.get("resets_at") else now() + 1800)
            except (ValueError, TypeError):
                wait = max(wait, now() + 1800)
    return wait if wait > now() else 0


def quota_wait(name, model):
    """Until when the account's quota for this model is used up (0 = usable or unknown)."""
    return claude_quota_wait(name) if acc_kind(name) == "claude" else agy_quota_wait(name, model)


def acquire_account(cfg, model, exclude=(), repo=None, peek=False):
    """Pick the least-used signed-in account of the model's agent for this model family.
    Returns (name, wait_until, busy): busy = some account has quota for the model but no free slot right now,
    so the caller should wait for it instead of falling back to another model.
    peek: only look, take no slot."""
    fam = model_family(model)
    if is_agy_agent(cfg.get("leader_agent")) and "gemini" in model.lower() and cfg.get("leader_account") \
            and (repo is None or leader_mode(repo, cfg)["mode"] == "primary"):
        exclude = tuple(exclude) + (cfg["leader_account"],)  # the Gemini quota of that account is the leader's
    reserved = {a for a in (cfg.get("reserve") or {}) if a in cfg["accounts"] and over_reserve(cfg, a)}
    # accounts whose quota for this model is already used up: skip them instead of failing a run to find out
    spent = {a: w for a in cfg["accounts"] if a not in exclude and account_runs(a, model, cfg)
             and (acc_dir(a) / "authed").exists() and (w := quota_wait(a, model))}
    with flock(ACC_LOCK):
        st = acc_state_load()
        best, best_key, earliest, busy = None, None, None, False
        for a in cfg["accounts"]:
            if a in exclude or not account_runs(a, model, cfg) or not (acc_dir(a) / "authed").exists():
                continue
            e = acc_entry(st, a)
            if a in reserved:
                # the rest of its quota is the leader's: counts as used up, try again in a few minutes
                soon = now() + 300
                earliest = soon if earliest is None else min(earliest, soon)
                continue
            cd = max(e["cooldown"].get(fam, 0), spent.get(a, 0))
            if cd > now():
                earliest = cd if earliest is None else min(earliest, cd)
                continue
            cap = account_slots(cfg, a)
            if cap and len(e["inflight"]) >= cap:
                # has quota, just no free slot: a running task will free one soon
                busy = True
                soon = now() + 60
                earliest = soon if earliest is None else min(earliest, soon)
                continue
            # cheapest plan first (paid quota stays for what only it can run), then the least busy / used
            key = (acc_plan(cfg, a)[1].get("rank", 0), len(e["inflight"]), e["by_family"].get(fam, 0),
                   e["runs"], e["last_used"])
            if best_key is None or key < best_key:
                best, best_key = a, key
        if best and not peek:
            e = acc_entry(st, best)
            e["inflight"].append({"pid": os.getpid(), "pstart": my_start(), "model": model})
            e["last_used"] = now()
            write_json(ACC_STATE, st)
        return best, earliest, busy


def release_account(name, model, seconds, quota_hit, cfg):
    fam = model_family(model)
    with flock(ACC_LOCK):
        st = acc_state_load()
        e = acc_entry(st, name)
        pid = os.getpid()
        for i, x in enumerate(e["inflight"]):
            if x.get("pid") == pid:
                e["inflight"].pop(i)
                break
        e["runs"] += 1
        e["seconds"] += seconds
        e["by_family"][fam] = e["by_family"].get(fam, 0) + 1
        if quota_hit:
            until = now() + cfg["quota_cooldown_min"] * 60
            if parse_model(model)[0] == "claude":
                # a Claude account's caps are shared by all its models: one hit stops them all (opus, sonnet, ...)
                for f in set(e["cooldown"]) | {model_family(m) for m in ("claude:opus", "claude:sonnet", "claude:haiku", "claude:fable")}:
                    if f.startswith("claude:"):
                        e["cooldown"][f] = until
            else:
                e["cooldown"][fam] = until
        write_json(ACC_STATE, st)


def account_models(cfg, max_age=6 * 3600):
    """{account: [model IDs]} that agy offers each Antigravity account (cached). Paid plans get more models."""
    cache = STATE_DIR / "models.json"
    c = read_json(cache, {})
    want = [a for a in cfg["accounts"] if acc_kind(a) == "antigravity" and (acc_dir(a) / "authed").exists()]
    have = c.get("accounts") or {}
    if have and now() - c.get("ts", 0) < max_age and all(a in have for a in want):
        return {a: have[a] for a in want}
    out = {}
    for a in want:
        try:
            r = subprocess.run([cfg["agy_path"], "models"], env=agy_env(cfg, a), stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=60)
            ids = [l.split("\t")[0].strip() for l in r.stdout.splitlines() if "\t" in l]
        except subprocess.TimeoutExpired:
            ids = []
        if ids:
            out[a] = ids
        elif a in have:
            out[a] = have[a]  # keep the last known list rather than treating the account as empty
    if out:
        write_json(cache, {"ts": now(), "accounts": out})
    return out


def available_models(cfg, max_age=6 * 3600):
    """Model IDs at least one Antigravity account offers. None if unknown — then nothing is filtered."""
    per = account_models(cfg, max_age)
    return set(m for ids in per.values() for m in ids) if per else None


def account_offers(name, model):
    """False only when we know this Antigravity account's plan doesn't include the model."""
    kind, mid = parse_model(model)
    if kind != "antigravity":
        return True
    ids = (read_json(STATE_DIR / "models.json", {}).get("accounts") or {}).get(name)
    return ids is None or mid in ids


def model_usable(cfg, model, avail=None, ready=None):
    """A signed-in account can run the model (and agy offers it, for Antigravity models)."""
    kind, mid = parse_model(model)
    if ready is not None and not any(account_runs(a, model, cfg) for a in ready):
        return False
    return kind != "antigravity" or avail is None or mid in avail


def ready_kinds(cfg):
    """Signed-in accounts."""
    return [a for a in cfg["accounts"] if (acc_dir(a) / "authed").exists()]


def tier_chain(cfg, tier):
    """Tier models in priority order, minus ones no signed-in account can run right now."""
    models = cfg["tiers"].get(tier)
    if not models:
        die(f"unknown tier '{tier}' (have: {', '.join(cfg['tiers'])})")
    avail, kinds = available_models(cfg), ready_kinds(cfg)
    usable = [m for m in models if model_usable(cfg, m, avail, kinds)]
    return usable or models


def pick_model(cfg, tier):
    """First model of the tier (priority order); later ones are used only as quota fallbacks."""
    return tier_chain(cfg, tier)[0]


# ───────────────────────────── worker ─────────────────────────────

WORKER_PROMPT = """You are {worker}, a software engineer on a team. Your lead (a senior reviewer) assigned you the task below.

Rules:
- Your working directory is {wt} — a git worktree on branch `{branch}`. Only modify files inside it.
- Never change the machine outside it: no files in ~/.local/bin, shell rc files, global installs or PATH shims.
  If you need a virtualenv, create it under $TMPDIR, not in the worktree or ~/.local/bin.
- Do NOT run git commit / push / checkout / rebase / reset. The harness commits your changes for you.
- Complete the task fully. Build and run relevant tests if the project has them.
- Keep changes focused on the task; do not reformat unrelated code.
- When done, reply with a short report: (1) what you changed (files), (2) how you verified it, (3) open issues or doubts.

# Task {id}: {title}{issue}

{spec}
"""


def next_fallback(cfg, t, used):
    """Next model when every account is out of quota: the tier's next model (priority order), then fallbacks."""
    avail, kinds = available_models(cfg), ready_kinds(cfg)
    chain = tier_chain(cfg, t["tier"])
    chain += [m for m in cfg.get("fallback_models", []) if m not in chain and model_usable(cfg, m, avail, kinds)]
    for m in chain:
        if m not in used:
            return m
    return None


def build_env_note(cfg):
    """What the worker must know about the limits its environment sets on builds."""
    e = cfg.get("worker_env") or {}
    if not e:
        return ""
    return ("\n# Machine limits\nThis machine is shared. Your environment already sets "
            + ", ".join(f"{k}={v}" for k, v in e.items())
            + ". Keep these values, also where the task names others. For a speed measurement you may lift a thread "
              "limit for that one command. Put cargo builds outside your worktree (probes, copies, mutants) in ONE "
              "shared CARGO_TARGET_DIR in your scratch folder, never one per copy, and delete it when you are done.\n")


def build_prompt(t, worker, wt, conflict):
    p = WORKER_PROMPT.format(worker=worker, wt=wt, branch=t["branch"], id=t["id"],
                             title=t["title"], spec=t.get("spec") or "(no further details)",
                             issue=f" (GitHub issue #{t['issue']})" if t.get("issue") else "")
    if t.get("feedback"):
        p += "\n# Review feedback from your lead — this is a revision. Address EVERY point.\n"
        for i, fb in enumerate(t["feedback"], 1):
            p += f"\n## Round {i}\n{fb['text']}\n"
        p += "\nThe code from your previous attempt is already in the working directory.\n"
    if conflict:
        p += ("\n# IMPORTANT: merge conflict\nThe base branch was merged into your branch and has conflicts. "
              "Resolve all conflict markers (<<<<<<< ======= >>>>>>>) first, keeping both sides' intent.\n")
    return p + build_env_note(load_config())


def set_worker_state(repo, worker, **kw):
    p = repo.workers / f"{worker}.json"
    d = read_json(p, {})
    d.update(kw, pid=os.getpid(), pstart=my_start(), ts=now())
    write_json(p, d)


def must_wait(repo, cfg, t, seen):
    """The task would only be handed back after its start: no account of its model has a free slot, or the model is
    fixed and out of quota. Starting it anyway would hold a pane and use up the start gap. `seen` caches a round."""
    model = t.get("model") or pick_model(cfg, t["tier"])
    if model not in seen:
        seen[model] = acquire_account(cfg, model, repo=repo, peek=True)
    account, wait_until, busy = seen[model]
    return not account and (busy or bool(wait_until and t.get("model")))


def claim_task(repo, worker, only_tier=None, skip=()):
    with flock(repo.lock):
        cands = []
        for t in repo.all():
            if t["status"] != "queued" or not deps_ok(repo, t):
                continue
            if t["id"] in skip or (only_tier and t.get("tier") != only_tier):
                continue
            if t.get("worker") and t["worker"] != worker:
                continue
            pref = t.get("prefer_worker")
            # give the previous worker 60s to pick up its own revision
            if pref and pref != worker and now() - t.get("requeued_at", 0) < 60:
                continue
            cands.append((0 if pref == worker else 1, t.get("priority", 0) * -1, t["id"], t))
        if not cands:
            return None
        cands.sort(key=lambda x: x[:3])
        t = cands[0][3]
        t["status"] = "running"
        t["running_worker"] = worker
        repo.save(t)
        return t


def ensure_worktree(repo, t, cfg):
    wt = repo.wt / t["id"]
    t["base_ref"] = base_ref = resolve_base(repo, cfg, t)
    conflict = False
    if not (wt / ".git").exists():
        exists = git(repo.root, "rev-parse", "--verify", "--quiet", t["branch"], check=False).returncode == 0
        if exists:
            git(repo.root, "worktree", "add", str(wt), t["branch"])
        else:
            git(repo.root, "worktree", "add", "-b", t["branch"], str(wt), base_ref)
    else:
        # bring in latest base so revisions don't drift
        r = git(wt, "merge", "--no-edit", base_ref, check=False)
        if r.returncode != 0:
            conflict = "CONFLICT" in (r.stdout or "")
            if not conflict:
                git(wt, "merge", "--abort", check=False)
    return wt, conflict


def notify_leader(repo, cfg, msg):
    print(f"{C['m']}» {msg}{C['0']}")
    sess = read_json(repo.session, {})
    if sess.get("mux") not in ("herdr", "hc"):
        return
    if sess["mux"] == "herdr":  # the app has no notification API; the leader still gets the message below
        herdr("notification", "show", "hx", "--body", msg)
    if cfg.get("notify_leader") and sess.get("leader_pane"):
        deliver_leader(repo, f"[hx] {msg}")


LEADER_UNKNOWN_HOLD = 300  # seconds queued messages wait on an "unknown" leader state before being sent anyway


def deliver_leader(repo, msg=None, first=False):
    """Send queued [hx] messages to the leader, only between its turns. Submitting into a running turn
    interrupts it — Claude Code then reports the in-flight tool call as rejected by the user ("[Request
    interrupted by user]") although the command keeps running, and the leader stops. So while the leader is
    working (or waits at an approval dialog) messages stay queued; the dispatcher and idle workers retry every
    poll, and the queued [hx] notices go out as one message once the leader is idle. first: put msg ahead."""
    qpath = repo.dir / "leader_queue.json"
    if msg is None and not qpath.exists():
        return
    pane = read_json(repo.session, {}).get("leader_pane")
    with flock(repo.dir / "leader_queue.lock"):
        q = read_json(qpath, [])
        if msg:
            q.insert(0, msg) if first else q.append(msg)
        since = repo.dir / "leader_queue.since"
        if q and not since.exists():
            since.write_text(str(now()))
        while q and pane:
            status = pane_agent_status(pane)
            try:
                waited = now() - float(since.read_text().strip() or 0)
            except (OSError, ValueError):
                waited = 0
            if not (status in ("idle", "done", None) or (status == "unknown" and waited > LEADER_UNKNOWN_HOLD)):
                break
            # [hx] notices are batched into one message; anything else (goal, fallback briefing) goes on its own
            n = 1 if not q[0].startswith("[hx]") else \
                next((i for i, m in enumerate(q) if not m.startswith("[hx]")), len(q))
            text = q[0] if n == 1 else \
                "[hx] notifications (queued while you worked; not from the user):\n" + "\n".join(q[:n])
            if not send_to_pane(pane, text):
                break
            del q[:n]
            since.write_text(str(now()))
            if q:  # the agent is working on what was just sent: the rest waits for the next idle poll
                break
        if q and pane:
            write_json(qpath, q[-50:])
        else:
            qpath.unlink(missing_ok=True)
            since.unlink(missing_ok=True)


def duration_sec(s):
    m = re.fullmatch(r"\s*(\d+)\s*([smh]?)\s*", str(s))
    if not m:
        return 3600
    return int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


class PiView:
    """Turns the event stream of `pi --mode json` into lines that show what the worker is doing. Plain `pi -p`
    prints nothing until it is done, so its terminal looked dead for hours."""

    def __init__(self):
        self.result = ""    # text of the last assistant message: the reply to hx
        self.error = ""     # set if the last assistant message ended with an error
        self.other = []     # lines that are not events (stderr), kept for the quota / login checks

    def output(self):
        return "\n".join(x for x in ("".join(self.other).strip(), self.result, self.error) if x)

    def feed(self, line):
        """What to show for one line of output ("" = nothing)."""
        try:
            e = json.loads(line)
            kind = e["type"]
        except (ValueError, TypeError, KeyError):
            self.other.append(line)
            return line
        if kind == "tool_execution_start":
            return self.tool(e.get("toolName"), e.get("args"))
        if kind == "tool_execution_end" and e.get("isError"):
            return f"    ✗ {self.brief(self.text(e.get('result')), 300)}\n"
        if kind == "message_end":
            m = e.get("message") or {}
            if m.get("role") != "assistant":
                return ""
            text = self.text(m).strip()
            self.error = ""
            if m.get("stopReason") in ("error", "aborted"):
                self.error = f"pi: {m['stopReason']}: {m.get('errorMessage') or 'no message'}"
            if text:
                self.result = text
            return "".join(f"\n{x}\n" for x in (text, self.error) if x)
        if kind == "compaction_start":
            return "  … summarising the conversation\n"
        if kind == "auto_retry_start":
            return f"  … retry: {self.brief(e.get('errorMessage'), 200)}\n"
        return ""

    def tool(self, name, args):
        args = args if isinstance(args, dict) else {}
        what = next((args[k] for k in ("command", "path", "file_path", "pattern", "url") if args.get(k)), args)
        return f"  • {name} {self.brief(what, 160)}\n"

    @staticmethod
    def brief(x, limit):
        x = " ".join(str(x or "").split())
        return x if len(x) <= limit else x[:limit - 1] + "…"

    @staticmethod
    def text(m):
        content = m.get("content") if isinstance(m, dict) else m
        if isinstance(content, list):
            return "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text")
        return str(content or "")


def run_agent(cfg, repo, t, worker, wt, prompt, model, account, attempt_no, log_path):
    if agy_interactive(cfg, repo, model):
        res = run_agent_interactive(cfg, repo, t, worker, wt, prompt, model, account, attempt_no, log_path)
        if res is not None:
            return res
    cmd = agent_cmd(cfg, model, prompt, wt)
    env = worker_env(cfg, repo, account_env(cfg, account))
    # Windows .cmd shims (npm's claude.CMD, codex.CMD) cut a multi-line argument at its first newline, so the
    # worker only saw the first line of its task. Those CLIs read the prompt from stdin instead.
    stdin_text = None
    view = None
    if WIN and str(cmd[0]).lower().endswith((".cmd", ".bat")) and parse_model(model)[0] in ("claude", "codex")             and prompt in cmd:
        stdin_text = prompt
        if parse_model(model)[0] == "claude":
            cmd.remove(prompt)        # `claude -p` reads the prompt from stdin
        else:
            cmd[cmd.index(prompt)] = "-"  # `codex exec -` does
    elif parse_model(model)[0] == "pi" and prompt in cmd:
        # pi.cmd (npm shim) cut the multi-line argument at its first newline too: the worker only got the "You are
        # wN ..." line. `pi -p` reads the task from stdin when no message is given. Keep a copy of the prompt per
        # attempt (also for failed attempts) so a bad run can be replayed.
        stdin_text = prompt
        cmd.remove(prompt)
        cmd += ["--mode", "json"]  # events as they happen instead of only the last reply
        view = PiView()
        try:
            pf = repo.dir / "prompts" / f"{t['id']}-a{attempt_no}.md"
            pf.parent.mkdir(parents=True, exist_ok=True)
            pf.write_text(prompt, encoding="utf-8")
        except OSError:
            pass

    limit = duration_sec(cfg["task_timeout"]) + 120  # agy enforces its own; this covers the other CLIs
    start = now()
    with open(log_path, "a", encoding="utf-8", errors="replace") as log:
        log.write(f"\n===== {ts()} attempt {attempt_no} | {worker} | {model} | {account} =====\n")
        log.flush()
        proc = subprocess.Popen(cmd, cwd=str(wt), env=env, stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                encoding="utf-8" if stdin_text else None, errors="replace" if stdin_text else None,
                                start_new_session=not WIN)  # own process group: kill_tree reaches its children
        job = tree_job(proc)
        if stdin_text:
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.close()
            except OSError:
                pass
        out_lines = []
        cancelled = {"v": False}
        read_done = threading.Event()
        gave_up = threading.Event()  # killed, but something outside the tree still holds the pipe open

        def stop():
            # the agent's children (node behind a .cmd shim, test / dev servers) hold stdout open too: kill them all
            kill_tree(proc, job)
            if not read_done.wait(10):
                kill_tree(proc, job, hard=True)
                if not read_done.wait(20):
                    gave_up.set()

        def watch():
            exited = None
            while not read_done.is_set():
                if proc.poll() is None:
                    cur = read_json(repo.tpath(t["id"]), {})
                    if cur.get("status") == "cancelled":
                        cancelled["v"] = True
                        stop()
                        return
                    if now() - start > limit:
                        log.write(f"\n===== hx: timeout after {cfg['task_timeout']} =====\n")
                        stop()
                        return
                else:
                    # the agent is done but something it started still holds the output pipe open
                    exited = exited or now()
                    if now() - exited > 30:
                        log.write("\n===== hx: agent exited; killing processes it left running =====\n")
                        kill_tree(proc, job, hard=True)
                        if not read_done.wait(20):
                            gave_up.set()
                        return
                time.sleep(2)

        def pump():
            try:
                for line in proc.stdout:
                    if view:
                        try:
                            line = view.feed(line)
                        except (AttributeError, TypeError, KeyError):
                            continue  # an event of another shape than documented must not end the run
                        if not line:
                            continue
                    sys.stdout.write(line)
                    sys.stdout.flush()
                    log.write(line)
                    log.flush()
                    if not view:
                        out_lines.append(line)
            except (OSError, ValueError):
                pass
            finally:
                read_done.set()

        threading.Thread(target=watch, daemon=True).start()
        threading.Thread(target=pump, daemon=True).start()
        try:
            # read in a thread: a pipe held open by an escaped process must not keep this run (and its slot) forever
            while not read_done.wait(1):
                if gave_up.is_set():
                    log.write("\n===== hx: output still held open after the kill; leaving it =====\n")
                    break
            try:
                rc = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                rc = 1
        except BaseException:
            kill_tree(proc, job)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            kill_tree(proc, job, hard=True)
            with flock(repo.lock):
                cur = read_json(repo.tpath(t["id"]), {})
                if cur.get("status") == "running":
                    cur["status"] = "queued"
                    cur.pop("running_worker", None)
                    repo.save(cur)
            raise
        if view:
            out_lines.append(view.output())
            if view.error and not rc:
                rc = 1
        log.write(f"\n===== exit {rc} after {int(now() - start)}s =====\n")
    return rc, "".join(out_lines), now() - start, cancelled["v"]


def tree_job(proc):
    """Windows: put the agent in a Job Object so kill_tree reaches every process it starts (None elsewhere)."""
    if not WIN:
        return None
    try:
        k = ctypes.windll.kernel32
        k.CreateJobObjectW.restype = ctypes.c_void_p
        job = k.CreateJobObjectW(None, None)
        if job and k.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(proc._handle))):
            return job
        if job:
            k.CloseHandle(ctypes.c_void_p(job))
    except (AttributeError, OSError):
        pass
    return None


def kill_tree(proc, job=None, hard=False):
    """Stop the agent and everything it started (terminate() alone leaves the children holding the pipe)."""
    try:
        if WIN:
            if job:
                ctypes.windll.kernel32.TerminateJobObject(ctypes.c_void_p(job), 1)
            else:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=30,
                               creationflags=NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGKILL if hard else signal.SIGTERM)  # start_new_session: pgid == pid
        return
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill() if hard else proc.terminate()
    except OSError:
        pass


def agy_interactive(cfg, repo, model):
    """True if this run should use an interactive agent (agy / claude / pi) in a child hc terminal
    (see run_agent_interactive)."""
    key = {"antigravity": "agy_interactive", "claude": "claude_interactive",
           "pi": "pi_interactive"}.get(parse_model(model)[0])
    if not key:
        return False
    on = read_json(repo.settings_path, {}).get(key, cfg.get(key))
    if not on or str(on).lower() in ("0", "false", "no", "off"):
        return False
    return bool(os.environ.get("HC_TERMINAL_ID") and read_json(repo.session, {}).get("mux") == "hc" and hc_bin())


def _launcher_script(env, wt, agy, argv, path, low_priority=False, affinity=0):
    """A shell script that sets the account's environment and runs agy → argv to start it with `hc run`.
    (hc starts programs in the core's environment, so the per-account HOME etc. travel in the script.)
    The account vars are always written (and unset when the account has none): the core's environment is not
    this process's, so "same as os.environ" says nothing about what the agent would get."""
    always = ACCOUNT_VARS + AGY_VARS
    keys = {k: v for k, v in env.items() if re.fullmatch(r"\w+", k)
            and (k in always or os.environ.get(k) != v or k.lower() == "path")}
    unset = [k for k in always if k not in env]
    if WIN:
        q = lambda x: "'" + str(x).replace("'", "''") + "'"
        lines = [f"Remove-Item Env:{k} -ErrorAction SilentlyContinue" for k in unset]
        lines += [f"$env:{k} = {q(v)}" for k, v in keys.items()]
        if low_priority:  # started by the terminal's core, so it does not inherit this process's priority
            lines.append("try { (Get-Process -Id $PID).PriorityClass = 'BelowNormal' } catch {}")
        if affinity:  # everything that the agent starts inherits it
            lines.append(f"try {{ (Get-Process -Id $PID).ProcessorAffinity = [IntPtr]{affinity} }} catch {{}}")
        lines += [f"Set-Location -LiteralPath {q(wt)}", "& " + " ".join([q(agy)] + [q(a) for a in argv]),
                  "exit $LASTEXITCODE"]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")  # BOM: Windows PowerShell reads UTF-8 with it
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
    lines = [f"unset {k}" for k in unset] + [f"export {k}={shlex.quote(v)}" for k, v in keys.items()]
    if low_priority:
        lines.append("renice -n 5 -p $$ >/dev/null 2>&1 || true")
    lines += [f"cd {shlex.quote(str(wt))}", "exec " + " ".join(shlex.quote(x) for x in [agy] + argv)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ["sh", str(path)]


def claude_seed_config(account, *dirs):
    """An interactive claude asks first-run questions (theme, trust this folder, accept bypass-permissions) that
    `claude -p` never does. Answer them in the account's own config dir so the worker doesn't sit at a dialog."""
    d = acc_dir(account) / "claude"
    with flock(d / ".hx-seed.lock"):
        p = d / ".claude.json"
        data = read_json(p, {}) or {}
        data.setdefault("theme", "dark")
        data["hasCompletedOnboarding"] = True
        data["bypassPermissionsModeAccepted"] = True
        projects = data.setdefault("projects", {})
        for d_ in dirs:
            for key in {str(d_), str(d_).replace("\\", "/")}:
                projects.setdefault(key, {}).update(hasTrustDialogAccepted=True, hasCompletedProjectOnboarding=True)
        write_json(p, data)
        sp = d / "settings.json"
        st = read_json(sp, {}) or {}
        if not st.get("skipDangerousModePermissionPrompt"):
            st["skipDangerousModePermissionPrompt"] = True
            write_json(sp, st)


def at_bypass_accept_screen(screen):
    """claude's "Bypass Permissions mode … Yes, I accept" screen: it waits for a human forever."""
    s = (screen or "").lower()
    return "bypass permissions mode" in s and "yes, i accept" in s


HC_LOST_HOLD = 600  # seconds hc may fail to answer before an interactive run is given up


def run_agent_interactive(cfg, repo, t, worker, wt, prompt, model, account, attempt_no, log_path):
    """Run an Antigravity worker as an interactive `agy` in a child terminal of this task's terminal.
    The herdr app recognises interactive agy (not `agy -p`) as an agent, so it is listed as a sub-agent of the
    task tab. Done = the agent's turn ends; its report is read from a file it is told to write (else the screen).
    Returns None if the terminal can't be started (the caller then falls back to `agy -p`)."""
    tid = t["id"]
    kind, m = parse_model(model)
    report = repo.dir / "reports" / f"{tid}-a{attempt_no}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    full = (prompt + f"\n\nWhen you are completely done, write your final report (in the format asked above) to "
            f"this file: {report}\nThen stop and wait. Do not ask questions; nobody will answer.")
    if kind in ("claude", "pi") or WIN:
        # Windows .cmd shims cut a multi-line argument at its first newline, and Windows PowerShell splits an
        # argument at the double quotes in it (agy: `unexpected argument`): give them the task as a file and a
        # one-line instruction
        pfile = repo.dir / "prompts" / f"{tid}-a{attempt_no}.md"
        pfile.parent.mkdir(parents=True, exist_ok=True)
        pfile.write_text(full, encoding="utf-8")
        ask = (f"Read the file {pfile} and carry out the task it describes exactly, including where it says to "
               f"write the final report.")
    if kind == "pi":
        # --no-approve: what `pi -p` does too, and no "trust this project?" dialog
        argv = ["--no-session", "--no-approve"] + pi_ext_args() + (["--model", m] if m not in ("", "default") else []) + [ask]
    elif kind == "claude":
        try:
            claude_seed_config(account, wt, repo.root)
        except OSError as e:
            print(f"[{ts()}] could not prepare the claude config ({e}) — using `claude -p`")
            return None
        mm, _, effort = m.partition("@")
        mm = claude_model(cfg, mm)
        # no --add-dir: it asks "do you trust this directory?" for every new one, and bypass mode doesn't need it
        argv = ["--dangerously-skip-permissions"] \
            + (["--model", mm] if mm not in ("", "default") else []) + (["--effort", effort] if effort else []) \
            + [ask]
    else:
        argv = (["--model", m] if m not in ("", "default") else []) + ["--dangerously-skip-permissions",
                "--add-dir", str(wt)] + (["--add-dir", str(pfile.parent), "-i", ask] if WIN else ["-i", full])
    script = repo.dir / "agent" / f"{tid}-a{attempt_no}"
    script.parent.mkdir(parents=True, exist_ok=True)
    launcher = _launcher_script(worker_env(cfg, repo, account_env(cfg, account)), wt, agent_bin(cfg, kind), argv,
                                script.with_suffix(".ps1" if WIN else ".sh"),
                                low_priority=cfg.get("worker_low_priority", True), affinity=worker_affinity(cfg))
    # The app nests a terminal that has no window label (no herdr.space) under its parent agent in the Agents
    # list. Parent = the leader, so the worker shows up beneath it; --outlive-parent keeps the run going if the
    # leader's program restarts. Without a hc leader it stays a child of this task's terminal.
    leader = read_json(repo.session, {}).get("leader_pane")
    place = ["--parent", leader, "--outlive-parent"] if is_hc(leader) else []
    res, err = hc("run", "--bg", "--no-notify", "--name", hc_name(repo, f"{tid.lower()}-agy"), "--cwd", str(wt),
                  "--label", f"hx.repo={hc_rid(repo)}", "--label", "hx.role=agent", "--label", f"hx.task={tid}",
                  *place, *launcher)
    addr = (res or {}).get("address")
    if not addr:
        print(f"[{ts()}] could not start an interactive {kind} terminal ({err[:160]}) — using the print mode")
        return None
    limit = duration_sec(cfg["task_timeout"]) + 120
    start, seen_working, done_at, blocked_at = now(), False, None, None
    status, cancelled, timed_out, rc, why = None, False, False, 0, ""
    at_accept, last_peek, lost_at, error_at = False, 0, None, None
    asked = 0  # how often pi was asked for the report it did not write
    with open(log_path, "a") as log:
        log.write(f"\n===== {ts()} attempt {attempt_no} | {worker} | {model} | {account} | interactive {addr} =====\n")
        print(f"▶ interactive {kind} in terminal {addr} (listed under the leader in the app); report → {report.name}")
        while True:
            time.sleep(2)
            if read_json(repo.tpath(tid), {}).get("status") == "cancelled":
                cancelled = True
                break
            if now() - start > limit:
                timed_out = True
                log.write(f"\n===== hx: timeout after {cfg['task_timeout']} =====\n")
                break
            info = next((x for x in hc_terminals() if x.get("address") == addr), None)
            if not info or info.get("state") != "live":
                state, full_info = hc_term_state(addr)
                if state == "ended":
                    rc = full_info.get("exit_code") or 1
                    why = f"{kind} exited before finishing"
                    break
                # `hc ls` failed or was incomplete: the agent is probably still working, so do not kill it
                if state == "live":
                    lost_at = None
                else:
                    lost_at = lost_at or now()
                    if now() - lost_at > HC_LOST_HOLD:
                        rc, why = 1, f"hc did not answer for {HC_LOST_HOLD // 60}m (terminal {addr})"
                        break
                continue
            lost_at = None
            status = info.get("status")
            # fail fast at the bypass-permissions accept screen (it never goes away by itself); never press a key
            # there — accepting is the user's decision
            if kind == "claude" and not seen_working and now() - last_peek >= 10:
                last_peek = now()
                if at_bypass_accept_screen(hc_text("read", "--lines", "60", addr)):
                    at_accept = True
                    rc, why = 1, (f"claude is at the bypass-permissions accept screen (account {account}): accept it "
                                  f"once with CLAUDE_CONFIG_DIR={acc_dir(account) / 'claude'} claude "
                                  f"--dangerously-skip-permissions")
                    break
            if status != "error":
                error_at = None
            if status == "working":
                seen_working, done_at, blocked_at = True, None, None
            elif status in ("done", "idle") and (seen_working or info.get("turn", 0) >= 1):
                done_at = done_at or now()
                if now() - done_at >= (3 if report.exists() else 8):
                    # pi often ends with its report on the screen only, or stops in the middle: ask for the file
                    if kind == "pi" and not report.exists() and asked < 2:
                        asked += 1
                        log.write(f"\n===== {ts()} no report file yet, asked for it ({asked}) =====\n")
                        hc_send(addr, f"Your report file is missing. If the task is not finished, finish it first. "
                                      f"Then write the final report to {report} and stop.")
                        done_at = now() + 30  # time to start working again
                        continue
                    break
            elif status == "blocked":
                blocked_at = blocked_at or now()
                if now() - blocked_at > 120:
                    rc, why = 1, f"{kind} is waiting at a dialog (see its terminal)"
                    break
            elif status == "error":
                error_at = error_at or now()
                if kind == "pi" and now() - error_at < 60:
                    continue  # pi retries a passing API error by itself
                rc, why = 1, f"{kind} reported an error"
                break
            elif status is None and report.exists() and now() - report.stat().st_mtime > 180:
                break  # hc did not recognise the agent, so no state ever comes: a settled report means it is done
        screen = hc_text("read", "--lines", "300", addr)
        if kind == "pi" and not (why or cancelled or timed_out or report.exists()):
            # pi also goes back to its prompt after an API error or an answer cut off at the output limit
            rc, why = 1, "pi ended its turn without writing the report"
        if report.exists():
            out = report.read_text(encoding="utf-8", errors="replace")
        else:
            out = screen
        # end agy: ctrl+c twice, then make sure the terminal is gone (its record too). At the accept screen no key
        # is pressed at all: the terminal is just killed.
        if not at_accept:
            hc("keys", addr, "ctrl+c")
            time.sleep(1)
            hc("keys", addr, "ctrl+c")
            for _ in range(10):
                time.sleep(1)
                cur = hc_term(addr) or {}
                if cur.get("state") != "live":
                    break
        hc_kill(addr)
        if why:
            out = f"{why}\n\n{screen}"
            sys.stdout.write(out[-3000:] + "\n")
        elif not cancelled and not timed_out and not report.exists():
            tail = screen[-4000:].lower()
            pats = cfg.get("quota_patterns", []) + cfg.get("account_error_patterns", []) + AGENT_AUTH_ERRORS
            if any(p.lower() in tail for p in pats):
                rc = 1  # classify_error maps the screen text to quota / account
        if timed_out or cancelled:
            rc = rc or 1
        sys.stdout.write(out[-3000:] + "\n")
        log.write(out + f"\n===== exit {rc} after {int(now() - start)}s =====\n")
    return rc, out, now() - start, cancelled


def classify_error(cfg, rc, out):
    """None on success, else 'account' | 'quota' | 'capacity' | 'other'.
    agy prints a final `AGY_ERROR: {json}` line (status, error_code, retryable) on failure."""
    if rc == 0:
        return None
    lines = out.splitlines()
    tail = "\n".join(lines[-40:]).lower()
    info = {}
    for line in reversed(lines):
        if line.startswith("AGY_ERROR:"):
            try:
                info = json.loads(line[len("AGY_ERROR:"):].strip())
            except ValueError:
                pass
            break
    if any(p in tail for p in cfg.get("account_error_patterns", []) + AGENT_AUTH_ERRORS):
        return "account"
    code, status = info.get("error_code"), str(info.get("status", "")).upper()
    if code == 429 or status == "RESOURCE_EXHAUSTED" or any(p.lower() in tail for p in cfg["quota_patterns"]) \
            or "out of usage credits" in tail or "hit your limit" in tail:
        return "quota"
    if info.get("retryable") or code in (500, 502, 503, 504) or status in ("UNAVAILABLE", "DEADLINE_EXCEEDED"):
        return "capacity"
    return "other"


def block_account(name, reason):
    m = acc_dir(name) / "authed"
    if m.exists():
        m.unlink()
    (acc_dir(name) / "blocked").write_text(f"{ts()} {reason}")


def process_task(repo, cfg, worker, t):
    wt, conflict = ensure_worktree(repo, t, cfg)
    model = t.get("model") or pick_model(cfg, t["tier"])
    t["current_model"] = model
    repo.save(t)
    attempt_no = len(t.get("attempts", [])) + 1
    prompt = build_prompt(t, worker, wt, conflict)
    log_path = repo.logs / f"{t['id']}.log"
    tried = []
    used_models = [model]
    capacity_tries = 0
    while True:
        account, wait_until, busy = acquire_account(cfg, model, exclude=tried, repo=repo)
        if not account and not busy and (wait_until or tried) and not t.get("model"):
            # out of quota for this model on every account → fall back (explicit -m models never switch)
            nxt = next_fallback(cfg, t, used_models)
            if nxt:
                print(f"{C['y']}no quota left for {model} on any account → falling back to {nxt}{C['0']}")
                model = nxt
                used_models.append(nxt)
                tried = []
                cur = repo.load(t["id"])
                cur["current_model"] = model
                repo.save(cur)
                continue
        if not account:
            if wait_until:
                # every account cooling down for this model family: hand task back and wait
                set_worker_state(repo, worker, status="cooldown", task=None)
                t = repo.load(t["id"])
                t["status"] = "queued"
                t.pop("running_worker", None)
                repo.save(t)
                w = int(wait_until - now())
                if busy:
                    print(f"{C['y']}every account for {model} is busy (account_slots); waiting for a free slot{C['0']}")
                else:
                    print(f"{C['y']}all accounts cooling down for {model_family(model)}; waiting {w // 60}m{C['0']}")
                time.sleep(min(max(w, 30), 600))
                return
            reason = f"no signed-in {parse_model(model)[0]} account (run `hx auth add`)" if not tried else \
                "quota exhausted on all accounts"
            t = repo.load(t["id"])
            t["status"] = "failed"
            t["error"] = reason
            repo.save(t)
            notify_leader(repo, cfg, f"{t['id']} FAILED — {reason}")
            return
        tried.append(account)
        set_worker_state(repo, worker, status="running", task=t["id"], model=model, account=account)
        print(f"\n{C['B']}{C['c']}▶ {t['id']} {t['title']}{C['0']}  {C['d']}[{model} · {account} · attempt {attempt_no}]{C['0']}\n")
        rc, out, secs, cancelled = run_agent(cfg, repo, t, worker, wt, prompt, model, account, attempt_no, log_path)
        kind = None if cancelled else classify_error(cfg, rc, out)
        release_account(account, model, secs, kind == "quota", cfg)
        if kind == "quota":
            print(f"{C['y']}quota hit on {account} — cooling {cfg['quota_cooldown_min']}m, trying another account{C['0']}")
            continue
        if kind == "account":
            block_account(account, "needs verification/sign-in")
            notify_leader(repo, cfg, f"account {account} needs attention (run `hx auth test {account}`); "
                                     f"{t['id']} moved to another account")
            continue
        if kind == "capacity" and capacity_tries < cfg["capacity_retries"]:
            capacity_tries += 1
            wait = cfg["capacity_wait_sec"] * capacity_tries
            print(f"{C['y']}server busy for {model} — retry {capacity_tries}/{cfg['capacity_retries']} in {wait}s{C['0']}")
            tried.remove(account)
            time.sleep(wait)
            continue
        break

    t = repo.load(t["id"])
    t.setdefault("attempts", []).append({
        "n": attempt_no, "worker": worker, "model": model, "account": account,
        "started": now() - secs, "seconds": int(secs), "exit": rc, "report": out[-6000:],
    })
    if cancelled or t["status"] == "cancelled":
        t["status"] = "cancelled"
        repo.save(t)
        print(f"{C['d']}{t['id']} cancelled{C['0']}")
        return
    # commit whatever the worker produced
    git(wt, "add", "-A")
    has_changes = git(wt, "diff", "--cached", "--quiet", check=False).returncode != 0
    if has_changes:
        refs = f"Refs #{t['issue']}\n\n" if t.get("issue") else ""
        msg = f"{t['id']}: {t['title']}\n\n{refs}hx attempt {attempt_no} · {worker} · {model} · {account}"
        git(wt, "commit", "-q", "--no-verify", "-m", msg)
    stat = git(repo.root, "diff", "--shortstat", f"{t.get('base_ref') or t['base']}...{t['branch']}",
               check=False).stdout.strip()
    t["diffstat"] = stat
    t.pop("running_worker", None)
    if rc == 0:
        t["status"] = "review"
        repo.save(t)
        notify_leader(repo, cfg, f"{t['id']} ready for review ({worker}, {model}) {stat or 'no changes'} → hx show {t['id']}")
    else:
        t["status"] = "failed"
        t["error"] = f"{parse_model(model)[0]} exited {rc}"
        repo.save(t)
        notify_leader(repo, cfg, f"{t['id']} FAILED (exit {rc}, {worker}, {model}) → hx show {t['id']}")


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def keep_awake(cfg):
    """caffeinate bound to this worker's pid: ends by itself when the worker exits (pane closed, hx down…)."""
    if not cfg.get("prevent_sleep"):
        return
    if WIN:  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED, held for the life of this process
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
        return
    if not shutil.which("caffeinate"):
        return
    if pid_alive(int(os.environ.get("HX_CAFFEINATE_PID", "0") or 0)):
        return  # still running from before a self-restart (execv keeps our pid)
    p = subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    os.environ["HX_CAFFEINATE_PID"] = str(p.pid)


def cmd_worker(a):
    for name in ("SIGHUP", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    cfg = load_config()
    keep_awake(cfg)
    repo = find_repo(a.repo)
    worker = a.name
    print(f"{C['B']}hx worker {worker}{C['0']}  repo={repo.root}")
    set_worker_state(repo, worker, status="idle", task=None)
    idle_shown = False
    src_mtime = os.path.getmtime(__file__)
    try:
        while True:
            if os.path.getmtime(__file__) != src_mtime:
                print(f"{C['d']}hx updated — restarting worker{C['0']}")
                replace_process([sys.executable, os.path.abspath(__file__), *sys.argv[1:]])
            cfg = load_config()
            try:
                sync_prs(repo, cfg)
            except Exception:
                pass
            try:
                deliver_leader(repo)
            except Exception:
                pass
            t = claim_task(repo, worker)
            if not t:
                if not idle_shown:
                    print(f"{C['d']}[{ts()}] idle — waiting for tasks…{C['0']}")
                    set_worker_state(repo, worker, status="idle", task=None)
                    idle_shown = True
                time.sleep(cfg["poll_sec"])
                continue
            idle_shown = False
            try:
                process_task(repo, cfg, worker, t)
            except Exception as e:  # keep the loop alive
                cur = read_json(repo.tpath(t["id"]), {})
                if cur:
                    cur["status"] = "failed"
                    cur["error"] = str(e)[-2000:]
                    repo.save(cur)
                notify_leader(repo, cfg, f"{t['id']} FAILED — harness error: {str(e).splitlines()[0][:200]}")
            set_worker_state(repo, worker, status="idle", task=None)
    except KeyboardInterrupt:
        set_worker_state(repo, worker, status="stopped", task=None)
        print("\nworker stopped")


# ───────────────────────────── dispatcher: tasks as herdr sub-workspaces ─────────────────────────────
# `hx up` starts the leader plus one background `hx dispatch` per repo. The dispatcher fills worker slots
# (w1..wN) with queued tasks; each task's worktree opens as a herdr sub-workspace under the leader's
# workspace, where `hx run T-00X --slot wN` does the agent run in plain sight. Merged/cancelled tasks close it.

def task_ws_path(repo):
    return repo.dir / "task_workspaces.json"


def task_ws_map(repo):
    return read_json(task_ws_path(repo), {})


def task_ws_set(repo, tid, entry):
    with flock(repo.dir / "task_workspaces.lock"):
        m = task_ws_map(repo)
        if entry is None:
            m.pop(tid, None)
        else:
            m[tid] = {**m.get(tid, {}), **entry}
        write_json(task_ws_path(repo), m)


def same_path(a, b):
    return bool(a and b) and os.path.realpath(str(a)) == os.path.realpath(str(b))


def live_task_ws(repo, tid, live=None):
    """(workspace, pane) of the task's sub-workspace if it is still open on the task's worktree."""
    e = task_ws_map(repo).get(tid)
    if not e:
        return None, None
    if is_hc(e.get("pane")):
        t = (live if live is not None else hc_live()).get(e["pane"])
        if t and t.get("state", "live") == "live" and same_path(t.get("cwd"), repo.wt / tid):
            return e.get("ws") or e["pane"], e["pane"]
        return None, None
    w = (live if live is not None else herdr_workspaces()).get(e.get("ws"))
    if w and same_path((w.get("worktree") or {}).get("checkout_path"), repo.wt / tid):
        return e["ws"], e.get("pane")
    return None, None


def close_task_ws(repo, tid):
    ws, pane = live_task_ws(repo, tid)
    if is_hc(pane):
        hc_kill_agent(repo, tid)
        hc_kill(pane)
    elif ws:
        herdr("workspace", "close", ws)
    if tid in task_ws_map(repo):
        task_ws_set(repo, tid, None)


def short_model(model):
    kind, mid = parse_model(model or "")
    mid = re.sub(r"^(gemini|claude)-", "", mid)
    return mid if kind == "antigravity" else f"{kind}:{mid}"


def task_ws_label(t):
    s = t["status"]
    if s == "running":
        return f"{t['id']} · {t.get('running_worker', '')} · {short_model(t.get('current_model') or t.get('model'))}"
    if s == "pr" and t.get("pr"):
        return f"{t['id']} · PR #{t['pr']}"
    return f"{t['id']} · {s}"


def slot_state(repo, slot):
    return read_json(repo.workers / f"{slot}.json", {})


def slot_busy(repo, slot):
    w = slot_state(repo, slot)
    if w.get("status") == "starting":
        return now() - w.get("ts", 0) < 120
    return w.get("status") in ("running", "cooldown") and pid_alive(w.get("pid"), w.get("pstart"))


def drop_inflight(pid):
    """Free the account slots a (dead or killed) runner still holds."""
    with flock(ACC_LOCK):
        st = acc_state_load()
        for e in st.values():
            if isinstance(e, dict) and e.get("inflight"):
                e["inflight"] = [x for x in e["inflight"] if x.get("pid") != pid]
        write_json(ACC_STATE, st)


def free_slot(repo, slot, why, log=print):
    """Kill the slot's `hx run` process tree (agent included) and release its slot file + account inflight."""
    w = slot_state(repo, slot)
    pid = w.get("pid")
    if not pid or pid == os.getpid():
        return
    if pid_alive(pid, w.get("pstart")):
        try:
            own_group = WIN or os.getpgid(pid) == pid
        except OSError:
            own_group = False
        if not own_group:
            os.kill(pid, signal.SIGTERM)  # a pane's runner shares the shell's group: SIGTERM it alone (it stops its agent)
        else:
            kill_tree(types.SimpleNamespace(pid=pid, terminate=lambda: None, kill=lambda: None))
    drop_inflight(pid)
    if w.get("task"):
        try:
            hc_kill_agent(repo, w["task"])  # an interactive agent runs in its own terminal, not under the runner
        except Exception:
            pass
    write_json(repo.workers / f"{slot}.json", {"status": "idle", "task": None, "ts": now()})
    log(f"{slot}: stopped runner pid {pid} ({w.get('task')}) — {why}")


def stop_task_runner(repo, tid, why):
    """`hx retry/cancel/reject`: a run still going for the task would keep its slot and account forever."""
    for p in sorted(repo.workers.glob("w*.json")):
        w = read_json(p, {})
        if w.get("task") == tid and w.get("status") in ("running", "cooldown"):
            free_slot(repo, p.stem, why)


def reap_stale_runners(repo, cfg, slots, log):
    """A live runner whose task is no longer running on its slot (re-queued, failed, cancelled, merged, moved),
    or that is far past task_timeout, is useless: kill it and free its slot + account."""
    limit = duration_sec(cfg["task_timeout"]) + 900
    for slot in slots:
        w = slot_state(repo, slot)
        tid = w.get("task")
        if w.get("status") not in ("running", "cooldown") or not tid or not pid_alive(w.get("pid"), w.get("pstart")):
            continue
        t = read_json(repo.tpath(tid), {})
        if t.get("status") != "running" or t.get("running_worker") != slot:
            if now() - t.get("updated", 0) > 60:  # grace: a run that just finished is still notifying the leader
                free_slot(repo, slot, f"{tid} is '{t.get('status')}'" + (
                    f" on {t.get('running_worker')}" if t.get("running_worker") not in (None, slot) else ""), log)
        elif now() - w.get("ts", now()) > limit:
            free_slot(repo, slot, f"no progress for {int((now() - w['ts']) // 60)}m (task_timeout {cfg['task_timeout']})", log)
            requeue(repo, tid, slot, "its run hung")


def add_worktree(repo, t, cfg):
    """Create the task worktree if it doesn't exist yet (revisions reuse it; `hx run` merges the base)."""
    wt = repo.wt / t["id"]
    if not (wt / ".git").exists():
        base_ref = resolve_base(repo, cfg, t)
        exists = git(repo.root, "rev-parse", "--verify", "--quiet", t["branch"], check=False).returncode == 0
        if exists:
            git(repo.root, "worktree", "add", str(wt), t["branch"])
        else:
            git(repo.root, "worktree", "add", "-b", t["branch"], str(wt), base_ref)
    return wt


def requeue(repo, tid, slot=None, why=""):
    with flock(repo.lock):
        t = read_json(repo.tpath(tid))
        if t and t["status"] == "running":
            t["status"] = "queued"
            t.pop("running_worker", None)
            t["requeued_at"] = now()
            if slot:
                t["prefer_worker"] = slot
            repo.save(t)
            print(f"[{ts()}] {tid} re-queued{(' — ' + why) if why else ''}")


def launch_task(repo, cfg, t, slot, sess, log):
    """Open (or reuse) the task's sub-workspace and start `hx run` in it; headless if herdr isn't there."""
    wt = add_worktree(repo, t, cfg)
    label = task_ws_label({**t, "current_model": t.get("model") or pick_model(cfg, t["tier"])})
    set_worker_state(repo, slot, status="starting", task=t["id"])
    ws = pane = None
    if sess.get("workspace"):
        ws, pane = live_task_ws(repo, t["id"])
        if ws and re.search(r"hx(\.py)? run ", pane_procs(pane) if pane else ""):
            log(f"{t['id']}: its pane is still busy")
            return
        if not ws and sess.get("mux") == "hc":
            addr, err = hc_spawn(repo, sess["workspace"], t["id"].lower(), wt, "task", t["id"])
            if addr:
                ws, pane = addr, addr
            else:
                log(f"{t['id']}: could not open an app terminal ({err[:200]}) — running headless")
        elif not ws:
            res, err = herdr("worktree", "open", "--workspace", sess["workspace"], "--path", str(wt),
                             "--label", label, "--no-focus")
            if res:
                ws, pane = res["workspace"]["workspace_id"], res["root_pane"]["pane_id"]
            else:
                log(f"{t['id']}: herdr worktree open failed ({err[:200]}) — running headless")
    if ws and pane:
        if is_hc(pane):
            hc_rename_tab(pane, label)
        else:
            herdr("workspace", "rename", ws, label)
        task_ws_set(repo, t["id"], {"ws": ws, "pane": pane, "label": label})
        pane_run(pane, pane_cmd(repo, f"run {t['id']} --slot {slot}", hc=is_hc(pane)))
        log(f"{t['id']} → {slot} in {'the app' if is_hc(pane) else 'herdr'} {ws} ({label})")
        return
    spawn_detached([sys.executable, str(Path(__file__).resolve()), "-C", str(repo.root), "run", t["id"], "--slot", slot],
                   repo.logs / f"{t['id']}.out", clean_env(herdr_env()))
    log(f"{t['id']} → {slot} (headless)")


def reconcile(repo, slots, log):
    """Close sub-workspaces of finished tasks, re-queue runs that died, keep labels current."""
    live = hc_live() if read_json(repo.session, {}).get("mux") == "hc" else herdr_workspaces()
    m = task_ws_map(repo)
    for t in repo.all():
        tid = t["id"]
        if t["status"] == "running" and t.get("running_worker"):
            w = slot_state(repo, t["running_worker"])
            if not (slot_busy(repo, t["running_worker"]) and w.get("task") == tid):
                requeue(repo, tid, t["running_worker"], "its run is gone")
                continue
        if tid not in m:
            continue
        if t["status"] in DONE:
            close_task_ws(repo, tid)
            log(f"{tid} {t['status']} → closed its workspace")
            continue
        ws, pane = live_task_ws(repo, tid, live)
        if not ws:
            task_ws_set(repo, tid, None)
            continue
        want = task_ws_label(t)
        if m[tid].get("label") != want:
            if is_hc(pane):
                hc_rename_tab(pane, want)
            else:
                herdr("workspace", "rename", ws, want)
            task_ws_set(repo, tid, {"label": want})


def dispatch_lock(repo):
    """Take .hx/dispatch.lock without waiting: the open file if we hold it now, None if a dispatcher does.
    The OS drops the lock when its holder dies, so unlike a pid it can't point at an unrelated process."""
    p = repo.dir / "dispatch.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+")
    try:
        if WIN:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def dispatch_unlock(f):
    if not f or f.closed:
        return
    try:
        if WIN:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    f.close()


def dispatch_pid(repo):
    """pid of this repo's live dispatcher, else 0 — only while it holds dispatch.lock (a stale dispatch.pid can
    name a reused pid after a crash / reboot; Windows' os.kill skips the dispatcher's own cleanup)."""
    f = dispatch_lock(repo)
    if f:
        dispatch_unlock(f)
        return 0
    try:
        pid = int((repo.dir / "dispatch.pid").read_text().strip())
    except (OSError, ValueError):
        return 0
    return pid if pid_alive(pid) else 0


def start_dispatcher(repo):
    if dispatch_pid(repo):
        return False
    # clean: a dispatcher started from an account-bound session (the fallback leader) must not pass that account
    # on to every runner and worker
    spawn_detached([sys.executable, str(Path(__file__).resolve()), "-C", str(repo.root), "dispatch"],
                   repo.logs / "dispatch.log", clean_env(herdr_env()))
    for _ in range(50):
        time.sleep(0.1)
        if dispatch_pid(repo):
            break
    return True


def stop_dispatcher(repo):
    pid = dispatch_pid(repo)
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        if WIN:  # TerminateProcess: the dispatcher's finally never runs, so clear its pid file here
            (repo.dir / "dispatch.pid").unlink(missing_ok=True)
    return pid

# ───────────────────────────── main branch guard ─────────────────────────────
# Private repos on a free GitHub plan get no branch protection, so hx guards the default branch on this machine: a
# pre-push hook (shared by every worktree) rejects pushing to or deleting it. In team mode nothing local ever needs
# to: main only moves through PRs merged on GitHub. Solo-mode approve pushes the base with HX_PUSH_BASE=1.
GUARD_MARK = "# hx-main-guard"
GUARD_HOOK = r"""#!/bin/sh
# hx-main-guard v1 — installed by hx (see hx.py: ensure_main_guard). Rejects pushing to or deleting the
# protected branches below; merge through a PR instead. Override for a deliberate push: HX_PUSH_BASE=1 git push ...
# (deleting a protected branch is never allowed). The repo's previous pre-push hook runs after this check.
protected="{branches}"
zero=0000000000000000000000000000000000000000
input=$(cat)
blocked=
while read -r lref lsha rref rsha; do
  [ -n "$rref" ] || continue
  for b in $protected; do
    if [ "$rref" = "refs/heads/$b" ]; then
      case "$lsha" in *[!0]*) [ "$HX_PUSH_BASE" = 1 ] || blocked="$blocked push-to-$b" ;; *) blocked="$blocked delete-$b" ;; esac
    fi
  done
done <<EOF
$input
EOF
if [ -n "$blocked" ]; then
  echo "hx: refused (${blocked# }): '$protected' is protected. Push a branch and merge it through a PR (hx approve)." >&2
  exit 1
fi
here=$(dirname "$0")
if [ -f "$here/pre-push.local" ]; then
  printf '%s\n' "$input" | sh "$here/pre-push.local" "$@" || exit $?
fi
exit 0
"""


def protected_branches(repo):
    names = {"main", "master"}
    head = git(repo.root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False).stdout.strip()
    if head.startswith("origin/"):
        names.add(head[len("origin/"):])
    return sorted(names)


def ensure_main_guard(repo):
    """Install / refresh the pre-push guard. An existing non-hx pre-push hook is kept as pre-push.local and chained."""
    try:
        hooks = git(repo.root, "rev-parse", "--git-path", "hooks", check=False).stdout.strip()
        if not hooks:
            return
        hooks = Path(hooks) if Path(hooks).is_absolute() else repo.root / hooks
        hooks.mkdir(parents=True, exist_ok=True)
        hook, local = hooks / "pre-push", hooks / "pre-push.local"
        body = GUARD_HOOK.replace("{branches}", " ".join(protected_branches(repo)))
        cur = hook.read_text(encoding="utf-8", errors="replace") if hook.exists() else ""
        if cur == body:
            return
        if cur and GUARD_MARK not in cur:
            if local.exists():
                raise OSError(f"{hook} and {local} both exist; merge them by hand")
            hook.replace(local)
        with open(hook, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
        hook.chmod(0o755)
    except OSError as e:
        print(f"{C['y']}hx: could not install the main-branch guard: {e}{C['0']}", flush=True)


def dispatch_round(repo, cfg, slots, sess, log):
    """Start queued tasks on free slots, as far as the review backlog and the machine's load allow."""
    backlog = int(cfg.get("review_backlog") or 0)
    waiting = sum(1 for x in repo.all() if x["status"] == "review") if backlog else 0
    # the leader is behind on reviews: more output would only pile up. Research tasks still run, because the
    # reviews themselves are research tasks: holding them too would block the way out.
    only = "research" if backlog and waiting >= backlog else None
    hold = load_guard_tick(repo, cfg, log)
    gap = float({**DEFAULT_CONFIG["load_guard"], **(cfg.get("load_guard") or {})}["start_gap_sec"])
    if hold:
        return
    # after the number of slots was lowered, runs on the slots that are gone go on and count too
    if sum(1 for x in repo.all() if x["status"] == "running") >= len(slots):
        return
    seen = {}
    skip = {x["id"] for x in repo.all() if x["status"] == "queued" and must_wait(repo, cfg, x, seen)}
    for slot in slots:
        if hold:
            return
        if slot_busy(repo, slot):
            continue
        t = claim_task(repo, slot, only, skip)
        if not t:
            continue
        _LOAD["started"] = now()
        hold = gap > 0  # one start per round when starts are spaced out
        try:
            launch_task(repo, cfg, t, slot, sess, log)
        except Exception as e:
            log(f"{t['id']}: could not start — {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}")
            set_worker_state(repo, slot, status="idle", task=None)
            requeue(repo, t["id"], slot, "start failed")


def cmd_dispatch(a):
    for name in ("SIGHUP", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    cfg = load_config()
    repo = find_repo(a.repo)
    ensure_main_guard(repo)
    pidf = repo.dir / "dispatch.pid"
    lockf = None
    for _ in range(50):  # a restart after an hx update starts the new process while the old one is still exiting
        lockf = dispatch_lock(repo)
        if lockf:
            break
        time.sleep(0.2)
    if not lockf:
        die(f"a dispatcher is already running for this repo (pid {dispatch_pid(repo) or '?'})")
    pidf.write_text(str(os.getpid()))
    keep_awake(cfg)

    def log(msg):
        print(f"[{ts()}] {msg}", flush=True)

    log(f"hx dispatch · {repo.root}")
    if WIN:
        threading.Thread(target=fast_cores_loop, daemon=True).start()
    src_mtime = os.path.getmtime(__file__)
    try:
        while True:
            if os.path.getmtime(__file__) != src_mtime:
                log("hx updated — restarting dispatcher")
                # Windows has no exec: the new process starts while this one waits for it, so release the pid file
                # first or the new dispatcher sees this one and quits (leaving no dispatcher at all)
                pidf.unlink(missing_ok=True)
                dispatch_unlock(lockf)
                replace_process([sys.executable, os.path.abspath(__file__), *sys.argv[1:]], clean_env())
            cfg = load_config()
            sess = read_json(repo.session, {})
            slots = [f"w{i}" for i in range(1, int(sess.get("slots") or cfg["workers"]) + 1)]
            for step in (lambda: sync_prs(repo, cfg), lambda: leader_watch(repo, cfg, log),
                         lambda: deliver_leader(repo), lambda: reap_stale_runners(repo, cfg, slots, log),
                         lambda: reconcile(repo, slots, log), lambda: janitor_tick(repo, cfg, log),
                         lambda: term_sweep_tick(repo, cfg, log), lambda: sccache_tick(cfg, log)):
                try:
                    step()
                except Exception as e:
                    log(f"warning: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}")
            try:
                dispatch_round(repo, cfg, slots, sess, log)
            except Exception as e:  # e.g. a file locked for a moment: the next round tries again
                log(f"warning: {type(e).__name__}: {(str(e).splitlines() or [''])[0][:200]}")
            time.sleep(cfg["poll_sec"])
    except KeyboardInterrupt:
        log("dispatcher stopped")
    finally:
        try:
            if pidf.read_text().strip() == str(os.getpid()):
                pidf.unlink()
        except OSError:
            pass
        dispatch_unlock(lockf)


def cmd_run(a):
    """One task run in its sub-workspace (started by the dispatcher)."""
    for name in ("SIGHUP", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    cfg = load_config()
    repo = find_repo(a.repo)
    tid, slot = norm_tid(a.id), a.slot
    t = repo.load(tid)
    if t["status"] != "running" or t.get("running_worker") != slot:
        print(f"{tid} is '{t['status']}' — nothing to run")
        return
    set_worker_state(repo, slot, status="running", task=tid)
    if cfg.get("worker_low_priority", True):
        lower_priority()
    limit_processors(cfg)
    try:
        process_task(repo, cfg, slot, t)
    except KeyboardInterrupt:
        requeue(repo, tid, slot, "interrupted")
    except Exception as e:
        cur = read_json(repo.tpath(tid), {})
        if cur:
            cur["status"] = "failed"
            cur["error"] = str(e)[-2000:]
            repo.save(cur)
        notify_leader(repo, cfg, f"{tid} FAILED — harness error: {str(e).splitlines()[0][:200]}")
    finally:
        if slot_state(repo, slot).get("pid") == os.getpid():  # not if the slot was freed and handed on meanwhile
            set_worker_state(repo, slot, status="idle", task=None)
    t = repo.load(tid)
    print(f"\n{C['B']}{tid} → {fmt_status(t['status'])}{C['0']}  (this workspace closes when the task is merged)")


# ───────────────────────────── task commands ─────────────────────────────

def read_spec(a):
    if a.spec_file == "-" or (not a.spec_file and not a.spec and not sys.stdin.isatty()):
        return sys.stdin.read().strip()
    if a.spec_file:
        return Path(a.spec_file).read_text().strip()
    return (a.spec or "").strip()


def cmd_new(a):
    cfg = load_config()
    repo = find_repo(a.repo)
    if a.tier not in cfg["tiers"]:
        die(f"unknown tier '{a.tier}' (have: {', '.join(cfg['tiers'])})")
    base = a.base or repo.current_branch()
    if base == "HEAD":
        die("repo has no commits / detached HEAD — make an initial commit first")
    title, spec = a.title, read_spec(a)
    issue = url = None
    github, why = gh_ok(repo) if not a.no_issue or a.issue else (False, "")
    if repo.mode == "team" and not github and not a.no_issue:
        die(f"team mode needs GitHub: {why}  (or `hx mode solo`, or --no-issue)")
    if a.issue:
        require_gh(repo, "--issue")
        d = json.loads(gh(repo, "issue", "view", str(a.issue), "--json", "title,body,url").stdout)
        issue, url = a.issue, d["url"]
        title = title or d["title"]
        spec = spec or d["body"]
    elif github and not a.no_issue:
        if not title:
            die("title required")
        body = spec + (f"\n\nPart of #{a.epic}" if a.epic else "") + f"\n\n<sub>hx · tier {a.tier}</sub>"
        issue, url = issue_create(repo, title, body, "hx:task")
        if a.epic:
            link_sub_issue(repo, a.epic, issue)
    if not title:
        die("title required")
    with flock(repo.lock):
        tid = repo.next_id()
        t = {
            "id": tid, "title": title, "spec": spec, "tier": a.tier, "model": a.model,
            "worker": a.worker, "status": "backlog" if a.backlog else "queued", "base": base,
            "branch": f"hx/{tid}", "depends_on": [norm_tid(d) for d in (a.after or [])],
            "priority": a.priority, "issue": issue, "issue_url": url, "epic": a.epic,
            "feedback": [], "attempts": [], "created": now(),
        }
        repo.save(t)
    how = a.model or f"tier {a.tier}"
    where = f" #{issue}" if issue else ""
    print(f"{C['g']}created {tid}{where}{C['0']} [{how}{', ' + a.worker if a.worker else ''}]"
          f"{' backlog' if a.backlog else ''} {title}" + (f"\n  {url}" if url else ""))


def cmd_start(a):
    repo = find_repo(a.repo)
    with flock(repo.lock):
        for i in a.ids:
            t = repo.load(i)
            if t["status"] != "backlog":
                print(f"{t['id']} is {t['status']}, skipped")
                continue
            t["status"] = "queued"
            repo.save(t)
            print(f"queued {t['id']} {t['title']}")


def cmd_epic(a):
    repo = find_repo(a.repo)
    if a.action == "new":
        if not a.title:
            die('usage: hx epic new "title" -f plan.md')
        body = read_spec(a)
        if gh_ok(repo)[0]:
            num, url = issue_create(repo, a.title, body, "hx:epic")
        else:
            # no GitHub (solo/local repo): keep the epic as a local record with the next free number
            num = max([int(p.stem) for p in repo.epics.glob("*.json")] + [0]) + 1
            url = None
        write_json(repo.epics / f"{num}.json", {"issue": num, "url": url, "title": a.title, "body": body,
                                                  "local": url is None, "created": now()})
        print(f"{C['g']}epic #{num}{C['0']} {a.title}" + (f"\n  {url}" if url else "  (local — no GitHub)"))
        return
    tasks = repo.all()
    for p in sorted(repo.epics.glob("*.json"), key=lambda p: int(p.stem)):
        e = read_json(p, {})
        mine = [t for t in tasks if t.get("epic") == e["issue"]]
        counts = {}
        for t in mine:
            counts[t["status"]] = counts.get(t["status"], 0) + 1
        prog = " ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "no tasks"
        print(f"#{e['issue']:<5} {e['title']}{' (local)' if e.get('local') else ''}  {C['d']}{prog}{C['0']}")
        if a.action == "show" and e.get("local") and e.get("body"):
            print("\n".join("   │ " + l for l in e["body"].splitlines()))
        if a.action == "show":
            for t in mine:
                print(f"   {t['id']} #{t.get('issue') or '-':<5} {fmt_status(t['status'])} {t['title']}")


def cmd_mode(a):
    repo = find_repo(a.repo)
    if a.value:
        s = read_json(repo.settings_path, {})
        s["mode"] = a.value
        write_json(repo.settings_path, s)
    m = repo.mode
    desc = ("approve → merge into base + push + close issue (no PR)" if m == "solo"
            else "approve → push branch + open PR that closes the issue (you merge the PR)")
    print(f"mode: {C['B']}{m}{C['0']} — {desc}")
    if m == "team":
        ok, why = gh_ok(repo)
        if not ok:
            print(f"{C['y']}warning: {why}{C['0']}")


def cmd_sync(a):
    repo = find_repo(a.repo)
    ch = sync_prs(repo, force=True)
    print(f"synced — {len(ch)} PR(s) changed" if ch else "synced — no changes")


def fmt_status(s):
    return f"{C[STATUS_COLOR.get(s, '0')]}{s:<9}{C['0']}"


def cmd_ls(a):
    repo = find_repo(a.repo)
    try:
        sync_prs(repo)
    except Exception:
        pass
    tasks = repo.all()
    if not a.all:
        tasks = [t for t in tasks if t["status"] not in DONE]
    if not tasks:
        print("no tasks" + ("" if a.all else " (use --all to include merged)"))
        return
    for t in tasks:
        model = t.get("current_model") or t.get("model") or t["tier"]
        who = t.get("running_worker") or (t.get("attempts") or [{}])[-1].get("worker") or t.get("worker") or "-"
        deps = f" after {','.join(t['depends_on'])}" if t.get("depends_on") else ""
        tries = len(t.get("attempts", []))
        ref = f"#{t['issue']}" if t.get("issue") else ""
        ref += f" PR#{t['pr']}" if t.get("pr") else ""
        print(f"{t['id']}  {fmt_status(t['status'])} {who:<4} {model:<26} r{tries} {ref:<12} {t['title']}"
              f"{C['d']}{deps}{C['0']}")


def cmd_show(a):
    repo = find_repo(a.repo)
    t = repo.load(a.id)
    print(f"{C['B']}{t['id']}: {t['title']}{C['0']}")
    print(f"status {fmt_status(t['status'])} tier={t['tier']} model={t.get('model') or '(auto)'} "
          f"branch={t['branch']} base={t['base']}")
    if t.get("issue_url"):
        print(f"issue: {t['issue_url']}" + (f"  (epic #{t['epic']})" if t.get("epic") else ""))
    if t.get("pr_url"):
        live = pr_state(repo, t["pr"]) if t["status"] == "pr" and t.get("pr") and shutil.which("gh") else None
        print(f"PR: {t['pr_url']}" + (f"  (GitHub: {live.lower()})" if live else ""))
    ap = t.get("approve") or {}
    if ap:
        # approve progress: tells a completed approve from one cut off midway (re-running `hx approve` resumes it)
        steps = [f"started {ap['started']}" if ap.get("started") else None,
                 f"pushed {ap['pushed']}" if ap.get("pushed") else ("not pushed" if ap.get("started") else None),
                 f"PR #{ap['pr']} opened" if ap.get("pr") else ("no PR yet" if ap.get("started") else None),
                 f"merge: {ap['merge']}" if ap.get("merge") else None,
                 f"error: {ap['error']}" if ap.get("error") else None]
        print("approve: " + " · ".join(s for s in steps if s))
    if t.get("depends_on"):
        print(f"depends on: {', '.join(t['depends_on'])}")
    if t.get("diffstat"):
        print(f"diff: {t['diffstat']}")
    if t.get("error"):
        print(f"{C['r']}error: {t['error']}{C['0']}")
    print(f"\n{C['B']}spec{C['0']}\n{t.get('spec') or '-'}")
    for i, fb in enumerate(t.get("feedback", []), 1):
        print(f"\n{C['y']}feedback #{i}{C['0']} ({ts(fb['at'])})\n{fb['text']}")
    for at in t.get("attempts", []):
        print(f"\n{C['c']}attempt {at['n']}{C['0']} {at['worker']} · {at['model']} · {at['account']} · "
              f"{at['seconds']}s · exit {at['exit']}")
        if at is t["attempts"][-1] or a.all:
            rep = at.get("report", "").strip().splitlines()
            print("\n".join(rep[-a.lines:]))


def cmd_diff(a):
    repo = find_repo(a.repo)
    t = repo.load(a.id)
    args = ["diff"]
    if a.stat:
        args.append("--stat")
    args.append(f"{t.get('base_ref') or t['base']}...{t['branch']}")
    replace_process(["git", "-C", str(repo.root), *args])


def cmd_log(a):
    repo = find_repo(a.repo)
    tid = norm_tid(a.id)
    p = repo.logs / f"{tid}.log"
    if not p.exists():
        die(f"no log for {tid} yet")
    with open(p, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
        sys.stdout.write("".join(lines[-(200 if a.follow else a.lines):]))
        sys.stdout.flush()
        while a.follow:
            line = f.readline()
            if line:
                sys.stdout.write(line)
                sys.stdout.flush()
            else:
                time.sleep(0.5)


def remove_worktree(repo, t, delete_branch):
    close_task_ws(repo, t["id"])  # its herdr sub-workspace first, so nothing sits in a vanished directory
    finish_task_terminals(repo, t["id"])  # leftover worker/agent terminals (only if the task is finished)
    wt = repo.wt / t["id"]
    if wt.exists():
        git(repo.root, "worktree", "remove", "--force", str(wt), check=False)
        # git leaves the dir behind when a file is held open or a path is too long (Rust target/ on Windows):
        # delete what's left; if it's still held, the cache janitor retries it later
        if wt.exists() and not rm_tree(wt):
            print(f"{C['y']}{wt} is still in use — the cache janitor removes it later{C['0']}")
        git(repo.root, "worktree", "prune", check=False)
    if delete_branch:
        git(repo.root, "branch", "-D", t["branch"], check=False)


# ───────────────────────────── build-cache janitor ─────────────────────────────
# Each task worktree builds its own target/ (Rust) or build/ (CMake) — gigabytes each. Nothing else deletes them.

BUILD_DIRS = ("target", "build")
BUILD_MARKERS = ("CACHEDIR.TAG", ".rustc_info.json", "CMakeCache.txt", "build.ninja")
NEVER_TOUCH = ("running", "queued", "backlog", "blocked")
_JANITOR = {"last": 0.0, "thread": None}


def _lp(p):
    """Windows long-path form, so deep target/ trees (> 260 chars) can be listed and deleted."""
    p = os.path.abspath(str(p))
    if not WIN or p.startswith(("\\\\?\\", "//?/")):
        return p
    p = p.replace("/", "\\")  # the \\?\ prefix turns off "/" normalisation (mingw Python's abspath gives "/")
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


def _is_link(entry):
    """Symlink or Windows junction: delete the link itself, never descend into what it points at."""
    try:
        if entry.is_symlink():
            return True
        return WIN and bool(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def tree_size(path):
    total = 0
    try:
        it = list(os.scandir(_lp(path)))
    except OSError:
        return 0
    for e in it:
        try:
            if _is_link(e):
                continue
            if e.is_dir(follow_symlinks=False):
                total += tree_size(e.path)
            else:
                total += e.stat(follow_symlinks=False).st_size
        except OSError:
            pass
    return total


def _rm_entries(p):
    try:
        entries = list(os.scandir(p))
    except FileNotFoundError:
        return
    except OSError:
        entries = []
    for e in entries:
        try:
            if _is_link(e):
                try:
                    os.unlink(e.path)
                except OSError:
                    os.rmdir(e.path)  # a directory junction / dir symlink
            elif e.is_dir(follow_symlinks=False):
                _rm_entries(e.path)
            else:
                try:
                    os.unlink(e.path)
                except PermissionError:
                    os.chmod(e.path, stat.S_IWRITE)  # read-only files (git objects, cargo outputs) on Windows
                    os.unlink(e.path)
        except OSError:
            pass
    try:
        os.rmdir(p)
    except PermissionError:
        try:
            os.chmod(p, stat.S_IWRITE)
            os.rmdir(p)
        except OSError:
            pass
    except OSError:
        pass


def rm_tree(path, tries=3):
    """Delete a directory tree (read-only files, long paths, junctions not followed). False if anything is left,
    e.g. a file held open by a running process — the caller tries again later."""
    p = _lp(path)
    for i in range(tries):
        _rm_entries(p)
        if not os.path.lexists(p):
            return True
        if i + 1 < tries:
            time.sleep(1 + i)
    return False


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n} B"


def git_worktree_paths(repo):
    r = git(repo.root, "worktree", "list", "--porcelain", check=False)
    return {os.path.normcase(os.path.abspath(line[9:].strip())) for line in (r.stdout or "").splitlines()
            if line.startswith("worktree ")}


def task_runner_alive(repo, tid):
    """A live `hx run` for this task: any slot file naming it whose pid (with its start time) is still alive."""
    for p in repo.workers.glob("w*.json"):
        w = read_json(p, {})
        if w.get("task") == tid and pid_alive(w.get("pid"), w.get("pstart")):
            return True
    return False


def build_caches(repo, wt, depth=3):
    """target/ and build/ dirs up to `depth` levels into the worktree that are build output: they carry a
    build-tool marker (CACHEDIR.TAG, CMakeCache.txt, …) or git ignores them. Sources are never listed."""
    out = []

    def ignored(d):
        rel = os.path.relpath(str(d), str(wt))
        where = wt if (wt / ".git").exists() else repo.root
        return git(where, "check-ignore", "-q", rel, check=False).returncode == 0

    def walk(d, level):
        try:
            entries = list(os.scandir(_lp(d)))
        except OSError:
            return
        for e in entries:
            if e.name in (".git", "node_modules", ".hx") or _is_link(e) or not e.is_dir(follow_symlinks=False):
                continue
            sub = d / e.name
            if e.name in BUILD_DIRS:
                if any(os.path.lexists(_lp(sub / m)) for m in BUILD_MARKERS) or ignored(sub):
                    out.append(sub)
                continue
            if level < depth:
                walk(sub, level + 1)

    walk(wt, 1)
    return out


def janitor_plan(repo, cfg, force_age=False):
    """[(tid, kind, path, reason)] — kind 'worktree' (remove the whole worktree) or 'cache' (a build dir)."""
    jc = cfg.get("cache_janitor") or {}
    keep = janitor_hours(repo, jc)[0] * 3600
    if not repo.wt.is_dir():
        return []
    registered = git_worktree_paths(repo)
    plan = []
    for d in sorted(repo.wt.iterdir()):
        if not d.is_dir() or d.is_symlink():
            continue
        tid = d.name
        t = read_json(repo.tpath(tid)) if re.fullmatch(r"T-\d+", tid) else None
        st = (t or {}).get("status")
        if st in NEVER_TOUCH or task_runner_alive(repo, tid):
            continue
        reg = os.path.normcase(os.path.abspath(str(d))) in registered
        if st in DONE:
            dirty = st != "merged" and reg and git(d, "status", "--porcelain", check=False).stdout.strip()
            if not t.get("keep_worktree") and not dirty:
                plan.append((tid, "worktree", d, st))
                continue
            why = f"{st}, worktree kept ({'uncommitted changes' if dirty else '--keep'})"
        elif st in ("review", "failed", "pr"):
            age = now() - float(t.get("updated") or 0)
            if age < keep and not force_age:
                continue
            why = f"{st} {age / 3600:.0f}h ago"
        elif t is None and not reg:
            why = "no task, not a registered worktree"
        else:
            continue
        plan += [(tid, "cache", c, why) for c in build_caches(repo, d)]
    return plan


CARGO_TAG = "created by cargo"


def scratch_roots():
    """Where agents keep temporary work: Claude Code's per-session folders in the temp dir."""
    temps = [tempfile.gettempdir()]
    if WIN:  # TMP can point elsewhere in this process than in the agents'
        temps.append(os.path.join(os.environ.get("LOCALAPPDATA") or str(REAL_HOME / "AppData" / "Local"), "Temp"))
    seen = {os.path.normcase(os.path.abspath(t)): Path(t) / "claude" for t in temps}
    return [d for d in seen.values() if d.is_dir()]


def last_write(d):
    """Newest modification time in the top three levels of a build dir (cargo touches them in every build)."""
    newest = 0.0
    level = [_lp(d)]
    for _ in range(3):
        below = []
        for p in level:
            try:
                for e in os.scandir(p):
                    if _is_link(e):
                        continue
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                    if e.is_dir(follow_symlinks=False):
                        below.append(e.path)
            except OSError:
                pass
        level = below
    return newest


def scratch_caches(roots, idle_sec, depth=8):
    """Cargo target dirs in the agents' scratch folders without a write for idle_sec. Only dirs that carry
    cargo's own CACHEDIR.TAG and a profile dir: sources, results and other tools' caches are never listed."""
    out = []

    def walk(d, level):
        try:
            entries = list(os.scandir(_lp(d)))
        except OSError:
            return
        names = {e.name for e in entries}
        if "CACHEDIR.TAG" in names:
            try:
                tag = (Path(_lp(d)) / "CACHEDIR.TAG").read_text(encoding="utf-8", errors="replace")
            except OSError:
                return
            if CARGO_TAG in tag and ".rustc_info.json" in names and now() - last_write(d) > idle_sec:
                out.append(Path(d))
            return
        if level < depth:
            for e in entries:
                if e.name not in (".git", "node_modules") and not _is_link(e) and e.is_dir(follow_symlinks=False):
                    walk(Path(d) / e.name, level + 1)

    for r in roots:
        walk(r, 0)
    return out


def free_gb(path):
    try:
        return shutil.disk_usage(str(path)).free / 1024 ** 3
    except OSError:
        return float("inf")


def janitor_hours(repo, jc):
    """(keep_hours, scratch_hours), cut to one hour when a drive runs low."""
    keep, scratch = float(jc.get("keep_hours", 6)), float(jc.get("scratch_hours", 2))
    low = float(jc.get("min_free_gb", 0) or 0)
    if low and min(free_gb(repo.root), free_gb(tempfile.gettempdir())) < low:
        keep, scratch = min(keep, 1.0), min(scratch, 1.0)
    return keep, scratch


def janitor(repo, cfg, dry_run=False, log=print):
    """Delete build caches / finished worktrees in .hx/wt (see janitor_plan). Returns bytes freed (or freeable)."""
    freed, removed_wt = 0, False
    for tid, kind, path, why in janitor_plan(repo, cfg):
        # re-check right before deleting: the task may have been retried / picked up since the plan was made
        t = read_json(repo.tpath(tid)) or {}
        if t.get("status") in NEVER_TOUCH or task_runner_alive(repo, tid):
            continue
        if Path(os.path.commonpath([str(path), str(repo.wt)])) != repo.wt or Path(path) == repo.wt:
            continue  # never outside .hx/wt
        if kind == "cache" and t and now() - last_write(path) < 1800:
            continue  # a reviewer or the leader is building in this worktree right now
        size = tree_size(path)
        what = f"{tid} {'worktree' if kind == 'worktree' else os.path.relpath(str(path), str(repo.wt / tid))}"
        if dry_run:
            log(f"gc: would remove {what} ({fmt_size(size)}) — {why}")
            freed += size
            continue
        if kind == "worktree":
            git(repo.root, "worktree", "remove", "--force", str(path), check=False)
            removed_wt = True
        ok = not os.path.lexists(_lp(path)) or rm_tree(path)
        left = tree_size(path) if not ok else 0
        freed += size - left
        log(f"gc: removed {what} ({fmt_size(size - left)} freed) — {why}"
            + ("" if ok else f"; {fmt_size(left)} still in use, retrying next round"))
    if removed_wt:
        git(repo.root, "worktree", "prune", check=False)
    idle = janitor_hours(repo, cfg.get("cache_janitor") or {})[1] * 3600
    for d in scratch_caches(scratch_roots(), idle):
        size = tree_size(d)
        ok = dry_run or rm_tree(d)
        left = 0 if ok else tree_size(d)
        freed += size - left
        log(f"gc: {'would remove' if dry_run else 'removed'} scratch build {d} ({fmt_size(size - left)})")
    return freed


# ───────────────────────────── load guard ─────────────────────────────

_LOAD = {"last": None, "samples": [], "started": 0.0, "why": None}


def cpu_times():
    """(busy, total) processor time since boot in any unit, or None."""
    if WIN:
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        total = kernel.value + user.value  # kernel time includes idle time
        return total - idle.value, total
    try:
        v = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
        return sum(v) - v[3] - v[4], sum(v)
    except (OSError, ValueError, IndexError):
        return None


def cpu_percent(window=60):
    """Processor load averaged over the last `window` seconds (None while unknown). Call it regularly."""
    t = cpu_times()
    if t is None:
        try:
            return min(100.0, 100.0 * os.getloadavg()[0] / (os.cpu_count() or 1))
        except (OSError, AttributeError):
            return None
    s = _LOAD["samples"]
    s.append((now(), *t))
    while len(s) > 2 and s[1][0] <= s[-1][0] - window:
        s.pop(0)
    span = s[-1][2] - s[0][2]
    return 100.0 * (s[-1][1] - s[0][1]) / span if span > 0 and s[-1][0] - s[0][0] >= window / 4 else None


def free_ram_gb():
    if WIN:
        class MemStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                [(n, ctypes.c_ulonglong) for n in ("total", "avail", "tpage", "apage", "tvirt", "avirt", "ext")]
        m = MemStatus()
        m.length = ctypes.sizeof(m)
        return m.avail / 1024 ** 3 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) else float("inf")
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 ** 2
    except (OSError, ValueError):
        pass
    return float("inf")


def load_hold(repo, cfg):
    """Why no new task may start now, or None. Running tasks are never touched."""
    g = {**DEFAULT_CONFIG["load_guard"], **(cfg.get("load_guard") or {})}
    cpu = cpu_percent()
    if g["max_cpu"] and cpu is not None and cpu > g["max_cpu"]:
        return f"CPU {cpu:.0f}% > {g['max_cpu']}%"
    ram = free_ram_gb()
    if ram < g["min_free_ram_gb"]:
        return f"free memory {ram:.1f} GB < {g['min_free_ram_gb']} GB"
    for p in (repo.root, tempfile.gettempdir()):
        d = free_gb(p)
        if d < g["min_free_disk_gb"]:
            return f"free disk space at {Path(p).anchor or p} {d:.0f} GB < {g['min_free_disk_gb']} GB"
    return None


def load_guard_tick(repo, cfg, log):
    """True while new tasks must wait; logs when that starts, changes its cause and ends."""
    why = load_hold(repo, cfg)
    kind = why and why.split(" ")[0]
    if kind != _LOAD["why"]:
        log(f"holding new tasks: {why}" if why else "load is fine again: starting tasks")
        _LOAD["why"] = kind
    gap = float({**DEFAULT_CONFIG["load_guard"], **(cfg.get("load_guard") or {})}["start_gap_sec"])
    return bool(why) or now() - _LOAD["started"] < gap


def worker_affinity(cfg):
    """The processors for workers as a bit mask (worker_cpu_share), 0 = all. Windows with up to 64 of them."""
    count = os.cpu_count() or 0
    try:
        share = float(cfg.get("worker_cpu_share") or 100)
    except (TypeError, ValueError):
        return 0
    if not WIN or not 0 < share < 100 or not 1 < count <= 64:
        return 0
    use = max(1, round(count * share / 100))
    return ((1 << use) - 1) << (0 if cfg.get("worker_cpu_fast_first") else count - use)


def limit_processors(cfg):
    """Keep this process, and what it starts, on the processors for workers."""
    mask = worker_affinity(cfg)
    if not mask:
        return
    try:
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetProcessAffinityMask(ctypes.c_void_p(k.GetCurrentProcess()), ctypes.c_size_t(mask))
    except (AttributeError, OSError):
        pass


def fast_cores_too(cfg, seen):
    """Windows runs low-priority processes on the slow cores of their set and leaves the fast ones idle. Mark the
    workers' processes (known by their set of processors) as HighQoS: they fill the fast cores first, then the slow
    ones, and still give way to everything of normal priority. Children do not inherit the mark, so this runs
    every two seconds; `seen` holds the processes that are done."""
    mask = worker_affinity(cfg)
    if not mask or not cfg.get("worker_cpu_fast_first"):
        return 0
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    ids, got = (ctypes.c_ulong * 8192)(), ctypes.c_ulong()
    if not k.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(got)):
        return 0
    alive = set(ids[:got.value // 4])
    seen &= alive
    done = 0
    for pid in alive - seen:
        seen.add(pid)
        h = k.OpenProcess(0x1200, False, pid)  # PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        h = ctypes.c_void_p(h)
        own, system = ctypes.c_size_t(), ctypes.c_size_t()
        if k.GetProcessAffinityMask(h, ctypes.byref(own), ctypes.byref(system)) and own.value == mask:
            state = (ctypes.c_ulong * 3)(1, 1, 0)  # version, control EXECUTION_SPEED, throttling off
            done += bool(k.SetProcessInformation(h, 4, state, 12))  # ProcessPowerThrottling
        k.CloseHandle(h)
    return done


def fast_cores_loop():
    seen, n = set(), 0
    while True:
        try:
            if n % 30 == 0:
                cfg = load_config()
                seen.clear()  # a process that got its processors after it was seen, or a number that is used again
            fast_cores_too(cfg, seen)
        except Exception:  # never the reason for a dispatcher to stop
            pass
        n += 1
        time.sleep(2)


def lower_priority():
    """This process and everything it starts from now on runs below normal priority."""
    try:
        if WIN:
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = ctypes.c_void_p
            k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL_PRIORITY_CLASS
        else:
            os.nice(5)
    except OSError:
        pass


def janitor_tick(repo, cfg, log, every=600):
    """Dispatcher step: start the janitor in a background thread at most every 10 minutes."""
    jc = cfg.get("cache_janitor") or {}
    if not jc.get("enabled", True):
        return
    th = _JANITOR["thread"]
    if th and th.is_alive():
        return
    if not _JANITOR["last"]:
        _JANITOR["last"] = now()  # first round 10 minutes after the dispatcher starts
        return
    if now() - _JANITOR["last"] < every:
        return
    _JANITOR["last"] = now()

    def work():
        try:
            n = janitor(repo, cfg, log=log)
            if n:
                log(f"gc: freed {fmt_size(n)}")
        except Exception as e:
            log(f"gc warning: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}")

    _JANITOR["thread"] = threading.Thread(target=work, name="hx-janitor", daemon=True)
    _JANITOR["thread"].start()


_TERM_SWEEP = {"last": 0.0}


def term_sweep_tick(repo, cfg, log, every=600):
    """Dispatcher step, every 10 minutes: close task terminals (`<repo>-t-NNN`, `-agy`) whose task is
    merged/cancelled/closed or gone — leftovers of runs that ended without hx closing them."""
    if not cfg.get("close_task_terminals", True) or not hc_bin():
        return
    if not _TERM_SWEEP["last"]:
        _TERM_SWEEP["last"] = now()  # first round 10 minutes after the dispatcher starts
        return
    if now() - _TERM_SWEEP["last"] < every:
        return
    _TERM_SWEEP["last"] = now()
    hc_close_task_terminals(repo, log=log, unknown=True)


def cmd_gc(a):
    cfg = load_config()
    repo = find_repo(a.repo)
    n = janitor(repo, cfg, dry_run=a.dry_run)
    print(f"{'would free' if a.dry_run else 'freed'} {fmt_size(n)}")


SCCACHE_PORT = "4391"  # not sccache's own port, so a server of the user keeps its settings


def sccache_bin(cfg):
    if not cfg.get("sccache"):
        return None
    b = shutil.which("sccache")
    if not b and WIN:
        link = REAL_HOME / "AppData/Local/Microsoft/WinGet/Links/sccache.exe"
        b = str(link) if link.exists() else None
    return os.path.realpath(b) if b else None


def sccache_up():
    import socket
    try:
        with socket.create_connection(("127.0.0.1", int(SCCACHE_PORT)), timeout=1):
            return True
    except OSError:
        return False


def sccache_env(cfg):
    size = cfg.get("sccache")
    return {"SCCACHE_DIR": str(HX_HOME / "sccache"), "SCCACHE_SERVER_PORT": SCCACHE_PORT,
            "SCCACHE_CACHE_SIZE": size if isinstance(size, str) else "20G", "SCCACHE_IDLE_TIMEOUT": "0"}


def sccache_tick(cfg, log):
    """Keep the sccache server running. It must not be started by a build: the server would belong to that worker
    and end with it, under the builds of the others. The compilers are children of the server, so it gets the
    priority and the processors of a worker."""
    b = sccache_bin(cfg)
    if not b or now() - getattr(sccache_tick, "last", 0) < 30:
        return
    sccache_tick.last = now()
    if sccache_up():
        return
    env = {**clean_env(), **sccache_env(cfg), "SCCACHE_START_SERVER": "1", "SCCACHE_NO_DAEMON": "1"}
    env.pop("RUSTC_WRAPPER", None)
    p = spawn_detached([b], STATE_DIR / "sccache.log", env)
    if WIN:
        k = ctypes.windll.kernel32
        h = ctypes.c_void_p(int(p._handle))
        if cfg.get("worker_low_priority", True):
            k.SetPriorityClass(h, ctypes.c_ulong(0x4000))
        if worker_affinity(cfg):
            k.SetProcessAffinityMask(h, ctypes.c_size_t(worker_affinity(cfg)))
    log(f"sccache server started (pid {p.pid})")


def worker_env(cfg, repo, env):
    """The config's worker_env, and optionally one cargo target dir per repo shared by all task worktrees
    (config shared_cargo_target)."""
    env.update({str(k): str(v) for k, v in (cfg.get("worker_env") or {}).items()})
    b = sccache_bin(cfg)
    if b and sccache_up() and not env.get("RUSTC_WRAPPER"):
        # a server that dies later: sccache then runs the compiler itself instead of failing the build
        env.update(sccache_env(cfg), RUSTC_WRAPPER=b, SCCACHE_IGNORE_SERVER_IO_ERROR="1")
    if cfg.get("shared_cargo_target") and not env.get("CARGO_TARGET_DIR"):
        env["CARGO_TARGET_DIR"] = str(repo.dir / "cargo-target")
    return env


def cmd_approve(a):
    cfg = load_config()
    repo = find_repo(a.repo)
    if repo.mode == "team":
        return approve_team(a, cfg, repo)
    return approve_solo(a, cfg, repo)


def pr_for_branch(repo, branch):
    """The PR GitHub has for this head branch ({number, url, state}) — an open one first, else the latest merged.
    Lets approve pick up a PR an interrupted earlier run opened but never recorded."""
    r = gh(repo, "pr", "list", "--head", branch, "--state", "all", "--json", "number,url,state",
           "--limit", "10", check=False)
    try:
        prs = json.loads(r.stdout or "[]") if r.returncode == 0 else []
    except ValueError:
        return None
    for want in ("OPEN", "MERGED"):
        hit = [p for p in prs if p.get("state") == want]
        if hit:
            return max(hit, key=lambda p: p.get("number", 0))
    return None


def pr_state(repo, num):
    r = gh(repo, "pr", "view", str(num), "--json", "state", check=False)
    try:
        return json.loads(r.stdout)["state"] if r.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        return None


def approve_step(repo, tid, **kw):
    """Record approve progress on the task (shown by `hx show`), so a run cut off midway can be told apart."""
    with flock(repo.lock):
        t = repo.load(tid)
        t.setdefault("approve", {}).update(kw)
        repo.save(t)


def approve_merge(a, cfg, repo, tid, num):
    """auto_merge step of a team approve (also what a repeated approve resumes at)."""
    if not cfg.get("auto_merge") or a.no_merge:
        approve_step(repo, tid, merge="off")
        print("the task is done from hx's side; dependents unblock when the PR is merged (hx sync).")
        return
    # the leader reviewed it: merge now. A failure (conflict, required checks/reviews) leaves the PR open.
    # merge_method: squash (default) | rebase | merge. rebase keeps the worker commits' author on the base branch.
    method = cfg.get("merge_method") or "squash"
    mr = gh(repo, "pr", "merge", str(num), f"--{method}", check=False)
    if mr.returncode == 0 or pr_state(repo, num) == "MERGED":
        approve_step(repo, tid, merge="merged", merged_at=ts())
        sync_prs(repo, cfg, force=True)
        print(f"{C['g']}PR #{num} merged{C['0']} (auto_merge) — dependents are unblocked.")
        return
    why = (mr.stdout or "").strip()[-400:]
    approve_step(repo, tid, merge=f"failed: {why.splitlines()[-1] if why else 'unknown'}"[:300])
    print(f"{C['y']}auto_merge failed — the PR stays open for a manual merge:{C['0']}\n{why}")
    print("the task is done from hx's side; dependents unblock when the PR is merged (hx sync).")


def approve_team(a, cfg, repo):
    """Leader approved → push the task branch, open (or update) a PR that closes the issue, auto-merge it.
    Idempotent: re-running after an interrupted approve picks up where it stopped (an already-opened PR is
    adopted, an already-merged one is just recorded) instead of failing or opening a second PR."""
    require_gh(repo, "team mode (PRs) — or switch with `hx mode solo`")
    remote = cfg.get("push_remote", "origin")
    with flock(repo.lock):
        t = repo.load(a.id)
    if t["status"] == "merged":
        print(f"{C['g']}{t['id']} is already merged{C['0']}" + (f" (PR #{t['pr']}" + (f" {t['pr_url']}" if t.get("pr_url") else "") + ")"
                                                               if t.get("pr") else "") + " — nothing to do.")
        return
    if t["status"] == "pr" and t.get("pr") and not a.force:
        # approved before (maybe by a run that was cut off): finish the merge step, don't push / comment again
        state = pr_state(repo, t["pr"])
        print(f"{t['id']} already has PR #{t['pr']} ({(state or 'state unknown').lower()}) → {t.get('pr_url')}")
        if state == "MERGED":
            approve_step(repo, t["id"], merge="merged")
            sync_prs(repo, cfg, force=True)
            print(f"{C['g']}PR #{t['pr']} is merged{C['0']} — task marked merged.")
        elif state == "OPEN":
            approve_merge(a, cfg, repo, t["id"], t["pr"])
        elif state == "CLOSED":
            die(f"PR #{t['pr']} was closed without merging — reopen it or use --force to push and open a new one")
        return
    if t["status"] != "review" and not a.force:
        die(f"{t['id']} is '{t['status']}', not 'review' (use --force)")
    existing = None if t.get("pr") else pr_for_branch(repo, t["branch"])
    if existing and existing.get("state") == "MERGED":
        with flock(repo.lock):
            t = repo.load(t["id"])
            t["status"], t["pr"], t["pr_url"] = "pr", existing["number"], existing.get("url")
            t.setdefault("approve", {}).update(pr=existing["number"], merge="merged")
            repo.save(t)
        sync_prs(repo, cfg, force=True)
        print(f"{C['g']}PR #{existing['number']} for {t['id']} was already merged{C['0']} (an earlier approve) "
              f"— task marked merged.")
        return
    base_ref = t.get("base_ref") or t["base"]
    if git(repo.root, "rev-list", "--count", f"{base_ref}..{t['branch']}").stdout.strip() == "0":
        die(f"{t['id']} has no commits — reject or cancel it instead")
    approve_step(repo, t["id"], started=ts(), pushed=None, merge=None)
    r = git(repo.root, "push", "-u", remote, t["branch"], check=False)
    if r.returncode != 0:
        r = git(repo.root, "push", "--force-with-lease", "-u", remote, t["branch"], check=False)
        if r.returncode != 0:
            approve_step(repo, t["id"], merge=None, error="push failed")
            die(f"push failed:\n{r.stdout}")
    approve_step(repo, t["id"], pushed=ts(), error=None)
    last = (t.get("attempts") or [{}])[-1]
    rounds = len(t.get("feedback") or [])
    if t.get("pr") or existing:
        num = t.get("pr") or existing["number"]
        url = t.get("pr_url") or (existing or {}).get("url")
        gh(repo, "pr", "comment", str(num), "--body",
           f"Updated after review round {rounds} ({last.get('worker')} · {last.get('model')}). "
           f"Approved again by hx leader.", check=False)
        verb = "updated" if t.get("pr") else "found (opened by an earlier approve) and updated"
    else:
        report = (last.get("report") or "").strip()[-4000:]
        kw = "Part of" if a.partial else "Closes"  # --partial: the issue stays open
        body = (f"{kw} #{t['issue']}\n\n" if t.get("issue") else "")
        body += f"## Worker report\n\n{report or '-'}\n\n---\n"
        body += (f"hx {t['id']} · tier {t['tier']} · {last.get('worker')} · {last.get('model')} · "
                 f"approved by hx leader after {rounds} review round(s)")
        if a.message:
            body = a.message + "\n\n" + body
        rr = gh(repo, "pr", "create", "--base", t["base"], "--head", t["branch"],
                "--title", f"{t['title']}" + (f" (#{t['issue']})" if t.get("issue") else ""),
                "--body", body, check=False)
        if rr.returncode != 0:
            existing = pr_for_branch(repo, t["branch"])  # e.g. "a pull request already exists"
            if not existing or existing.get("state") != "OPEN":
                approve_step(repo, t["id"], error="gh pr create failed")
                die(f"gh pr create failed:\n{rr.stdout}")
            num, url = existing["number"], existing.get("url")
        else:
            num, url = gh_number(rr.stdout, "pull")
        verb = "opened"
    with flock(repo.lock):
        t = repo.load(t["id"])
        t["status"] = "pr"
        t["pr"], t["pr_url"] = num, url
        t.setdefault("approve", {}).update(pr=num, pr_at=ts())
        if a.partial:
            t["partial"] = True
        repo.save(t)
    print(f"{C['g']}PR #{num} {verb}{C['0']} for {t['id']} → {url}")
    approve_merge(a, cfg, repo, t["id"], num)


def approve_solo(a, cfg, repo):
    """Solo mode → merge straight into base, push, close the issue."""
    if has_remote(repo, cfg) and cfg.get("auto_push") and not a.no_push:
        # PRs merged on GitHub (team mode) may have moved the remote base ahead of us
        git(repo.root, "pull", "-q", "--ff-only", cfg.get("push_remote", "origin"), repo.current_branch(), check=False)
    with flock(repo.lock):
        t = repo.load(a.id)
        if t["status"] != "review" and not a.force:
            die(f"{t['id']} is '{t['status']}', not 'review' (use --force to merge anyway)")
        cur = repo.current_branch()
        if cur != t["base"]:
            die(f"main checkout is on '{cur}', task base is '{t['base']}' — checkout base first")
        ahead = git(repo.root, "rev-list", "--count", f"{t['base']}..{t['branch']}").stdout.strip()
        if ahead == "0":
            die(f"{t['id']} has no commits to merge — reject or cancel it instead")
        msg = a.message or f"hx: merge {t['id']} {t['title']}"
        if t.get("issue"):
            msg += f"\n\n{'Part of' if a.partial else 'Closes'} #{t['issue']}"
        r = git(repo.root, "merge", "--no-ff", "-m", msg, t["branch"], check=False)
        if r.returncode != 0:
            git(repo.root, "merge", "--abort", check=False)
            t["status"] = "queued"
            t["requeued_at"] = now()
            t["prefer_worker"] = (t.get("attempts") or [{}])[-1].get("worker")
            t.setdefault("feedback", []).append({"at": now(), "text":
                "Merge into the base branch failed with conflicts. The base branch has been merged into your "
                "branch — resolve the conflicts so the result builds and tests pass. Keep your feature intact."})
            repo.save(t)
            print(r.stdout)
            die(f"merge conflict — {t['id']} re-queued for the worker to resolve", 2)
        t["status"] = "merged"
        t["merged_at"] = now()
        t["merge_commit"] = git(repo.root, "rev-parse", "HEAD").stdout.strip()
        if a.partial:
            t["partial"] = True
        if a.keep:
            t["keep_worktree"] = True  # the cache janitor leaves it (only its build caches go)
        repo.save(t)
        if not a.keep:
            remove_worktree(repo, t, delete_branch=True)
    finish_task_terminals(repo, t["id"])
    print(f"{C['g']}merged {t['id']}{C['0']} into {t['base']} ({t['merge_commit'][:9]})")
    if cfg.get("auto_push") and not a.no_push:
        remote = cfg.get("push_remote", "origin")
        if git(repo.root, "remote", "get-url", remote, check=False).returncode == 0:
            # the pre-push guard rejects pushes to the base branch; solo approve is the one sanctioned pusher
            r = run(["git", "push", remote, t["base"]], cwd=repo.root, check=False,
                    env={**os.environ, "HX_PUSH_BASE": "1"})
            if r.returncode == 0:
                print(f"pushed {t['base']} → {remote}")
            else:
                print(f"{C['y']}push failed (merge kept locally):{C['0']}\n{r.stdout.strip()}")
    if t.get("issue") and not t.get("partial") and shutil.which("gh"):
        gh(repo, "issue", "close", str(t["issue"]), "--comment",
           f"Merged in {t['merge_commit'][:9]} (hx {t['id']}, solo mode).", check=False)
    unblocked = [x["id"] for x in repo.all() if x["status"] == "queued" and t["id"] in (x.get("depends_on") or [])
                 and deps_ok(repo, x)]
    if unblocked:
        print(f"unblocked: {', '.join(unblocked)}")


def cmd_reject(a):
    repo = find_repo(a.repo)
    text = a.feedback
    if a.file:
        text = Path(a.file).read_text()
    elif not text and not sys.stdin.isatty():
        text = sys.stdin.read()
    if not (text or "").strip():
        die("feedback is required: hx reject T-001 \"what to fix\"")
    cfg = load_config()
    with flock(repo.lock):
        t = repo.load(a.id)
        if t["status"] not in ("review", "failed", "pr") and not a.force:
            die(f"{t['id']} is '{t['status']}' — can only reject review/failed/pr tasks")
        t.setdefault("feedback", []).append({"at": now(), "text": text.strip()})
        if a.tier:
            if a.tier not in cfg["tiers"]:
                die(f"unknown tier {a.tier}")
            t["tier"] = a.tier
            t["model"] = None
        if a.model:
            t["model"] = a.model
        if a.worker:
            t["worker"] = a.worker
        last = (t.get("attempts") or [{}])[-1]
        if not t.get("model") and last.get("model") and not a.tier:
            t["model"] = last["model"]  # keep the same model for the revision unless escalated
        t["status"] = "queued"
        t["requeued_at"] = now()
        t["prefer_worker"] = last.get("worker")
        t.pop("error", None)
        repo.save(t)
    stop_task_runner(repo, t["id"], "rejected")
    print(f"{C['y']}rejected {t['id']}{C['0']} → re-queued (round {len(t['feedback'])}, model {t.get('model') or t['tier']})")


def cmd_cancel(a):
    repo = find_repo(a.repo)
    with flock(repo.lock):
        t = repo.load(a.id)
        t["status"] = "cancelled"
        repo.save(t)
    stop_task_runner(repo, t["id"], "cancelled")
    if a.clean:
        remove_worktree(repo, t, delete_branch=True)
    finish_task_terminals(repo, t["id"])
    print(f"cancelled {t['id']}")


def cmd_retry(a):
    repo = find_repo(a.repo)
    with flock(repo.lock):
        t = repo.load(a.id)
        if a.model:
            t["model"] = a.model
        if a.tier:
            t["tier"] = a.tier
            t["model"] = a.model
        t["status"] = "queued"
        t["requeued_at"] = now()
        t.pop("error", None)
        repo.save(t)
    stop_task_runner(repo, t["id"], "retried")
    print(f"re-queued {t['id']}")


def cmd_wait(a):
    repo = find_repo(a.repo)
    ids = [norm_tid(i) for i in a.ids]
    deadline = now() + a.timeout if a.timeout else None
    while True:
        tasks = [repo.load(i) for i in ids] if ids else [t for t in repo.all() if t["status"] in ACTIVE]
        done = [t for t in tasks if t["status"] not in ACTIVE]
        if ids and (len(done) == len(ids) or (a.any and done)):
            break
        if not ids and not tasks:
            break
        if not ids and a.any and any(t["status"] == "review" for t in repo.all()):
            break
        if deadline and now() > deadline:
            print("timeout")
            break
        time.sleep(3)
    cmd_ls(argparse.Namespace(repo=a.repo, all=False))


# ───────────────────────────── status ─────────────────────────────

def cmd_status(a):
    cfg = load_config()
    repo = find_repo(a.repo)
    try:
        sync_prs(repo, cfg)
    except Exception:
        pass
    print(f"{C['B']}repo{C['0']} {repo.root}  base={repo.current_branch()}  mode={C['B']}{repo.mode}{C['0']}")
    eff = leader_effective(cfg, repo)
    print(f"{C['B']}leader{C['0']} {eff['agent']} · {eff['model']}" + (f" · {eff['account']}" if eff["account"] else "")
          + (f"  {C['y']}FALLBACK{C['0']} ({leader_mode(repo, cfg)['reason']})" if eff["mode"] == "fallback" else ""))
    sess = read_json(repo.session, {})
    pid = dispatch_pid(repo)
    n = int(sess.get("slots") or cfg["workers"])
    print(f"\n{C['B']}workers{C['0']}  dispatcher " + (f"{C['g']}running{C['0']} (pid {pid})" if pid
                                                       else f"{C['y']}not running{C['0']} — `hx up`"))
    names = [f"w{i}" for i in range(1, n + 1)]
    names += [p.stem for p in sorted(repo.workers.glob("*.json")) if p.stem not in names
              and pid_alive(read_json(p, {}).get("pid"))]
    for slot in names:
        w = slot_state(repo, slot)
        busy = slot_busy(repo, slot)
        st = w.get("status") if busy else "idle"
        extra = f"{w.get('task')} · {w.get('model') or ''} · {w.get('account') or ''}" if busy else ""
        print(f"  {slot:<4} {st:<9} {extra}")
    print(f"\n{C['B']}tasks{C['0']}")
    counts = {}
    for t in repo.all():
        counts[t["status"]] = counts.get(t["status"], 0) + 1
    print("  " + ("  ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"))
    print()
    cmd_accounts(a, cfg)


def leader_usage(repo):
    """Tokens the leader (Claude Code under hx-leader) used, from its own transcript: last 5h / 24h."""
    try:
        sid = (repo.dir / "leader_session").read_text().strip()
        f = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo.root)) / f"{sid}.jsonl"
        if not f.exists():
            return None
    except OSError:
        return None
    t = now()
    out = {"model": load_config().get("leader_model"), "h5": {"turns": 0, "tokens": 0}, "h24": {"turns": 0, "tokens": 0}}
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(line)
            u = (d.get("message") or {}).get("usage")
            if d.get("type") != "assistant" or not u:
                continue
            ts = parse_ts(d["timestamp"])
        except (ValueError, KeyError, AttributeError):
            continue
        n = sum(u.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens"))
        for key, span in (("h5", 5 * 3600), ("h24", 24 * 3600)):
            if t - ts <= span:
                out[key]["turns"] += 1
                out[key]["tokens"] += n
    return out


USAGE_FRESH = False  # `hx accounts --json --fresh`: skip the 60s cache


def claude_usage(name):
    """5h / weekly utilization of a Claude account, the same numbers Claude Code's /usage shows (cached 60s).
    name=None: the login the leader itself runs under (the default ~/.claude, no CLAUDE_CONFIG_DIR)."""
    cache = (acc_dir(name) / "usage.json") if name else (ACC_STATE.parent / "leader-usage.json")
    c = read_json(cache, {})
    if not USAGE_FRESH and now() - c.get("at", 0) < 60:
        return c.get("data")
    try:
        cfgdir = (acc_dir(name) / "claude") if name else Path.home() / ".claude"
        if MAC:  # Claude Code keeps it in the login keychain, keyed by a hash of CLAUDE_CONFIG_DIR
            svc = ("Claude Code-credentials-" + hashlib.sha256(str(cfgdir).encode()).hexdigest()[:8]) if name \
                else "Claude Code-credentials"
            r = subprocess.run(["security", "find-generic-password", "-s", svc, "-w"], capture_output=True, text=True, timeout=10)
            if r.returncode or not r.stdout.strip():
                return c.get("data")
            cred = json.loads(r.stdout.strip())["claudeAiOauth"]
        else:
            cred = json.loads((cfgdir / ".credentials.json").read_text(encoding="utf-8"))["claudeAiOauth"]
        if cred.get("expiresAt", 0) / 1000 < now():  # Claude Code renews it the next time that account runs
            old = c.get("data")
            return dict(old, stale=True) if old and "h5" in old else {"plan": cred.get("subscriptionType"), "error": "token expired"}
        hdr = "\n".join([f"Authorization: Bearer {cred['accessToken']}", "anthropic-beta: oauth-2025-04-20",
                         "User-Agent: claude-code/2", ""])
        r = subprocess.run(["curl", "-sS", "-m", "15", "-H", "@-", "https://api.anthropic.com/api/oauth/usage"],
                           input=hdr, capture_output=True, text=True, timeout=20)  # token via stdin, not argv
        j = json.loads(r.stdout)
        data = {"plan": cred.get("subscriptionType"),
                "h5": {"pct": j["five_hour"]["utilization"], "resets_at": j["five_hour"]["resets_at"]},
                "week": {"pct": j["seven_day"]["utilization"], "resets_at": j["seven_day"]["resets_at"]}}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return c.get("data")
    write_json(cache, {"at": now(), "data": data})
    return data


def parse_ts(s):
    """ISO time -> epoch seconds. Old Pythons (macOS 3.9) only take 3 or 6 fractional digits and no 'Z'."""
    s = str(s).strip().replace("Z", "+00:00")
    m = re.match(r"^(.*?T[^.+-]*)(?:\.(\d+))?(.*)$", s)
    if m:
        s = m.group(1) + ("." + (m.group(2) + "000000")[:6] if m.group(2) else "") + m.group(3)
    return datetime.datetime.fromisoformat(s).timestamp()


def renew_agy_token(name):
    """Renew an Antigravity account's access token by listing models (agy refreshes its sign-in on start; no
    model request, no quota). At most once per 5 minutes per account. True when it ran."""
    mark = acc_dir(name) / "renewed_at"
    if now() - read_json(mark, {}).get("at", 0) < 300:
        return False
    write_json(mark, {"at": now()})
    try:
        cfg = load_config()
        subprocess.run([cfg["agy_path"], "models"], env=agy_env(cfg, name), stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=45)
    except (OSError, subprocess.SubprocessError, KeyError):
        return False
    return True


def agy_cli_weekly(name, group):
    """Weekly bucket of a quota group as `agy -p /usage` reports it → {window, remainingFraction, resetTime} | None.
    Cached 10 min per account; the run goes through the account's own environment."""
    cache = acc_dir(name) / "usage-cli.json"
    c = read_json(cache, {})
    if now() - c.get("at", 0) < 600 and group in (c.get("groups") or {}):
        return c["groups"][group]
    try:
        cfg = load_config()
        r = subprocess.run([agent_bin(cfg, "antigravity"), "-p", "/usage", "--print-timeout", "40s"],
                           env=agy_env(cfg, name), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=70)
    except (OSError, subprocess.SubprocessError):
        return (c.get("groups") or {}).get(group)
    groups = dict(c.get("groups") or {})
    for line in r.stdout.splitlines():
        parts = [x.strip() for x in line.split("	")]
        m = re.fullmatch(r"(\d+(?:\.\d+)?)%", parts[2]) if len(parts) >= 4 else None
        if m and "Weekly" in parts[1]:
            g = "Gemini" if "Gemini" in parts[0] else "Claude"
            groups[g] = {"window": "weekly", "remainingFraction": float(m.group(1)) / 100, "resetTime": parts[3]}
    if groups:
        write_json(cache, {"at": now(), "groups": groups})
    return groups.get(group)


def agy_usage(name):
    """Antigravity quota per model family: gem = Google's own models, tp = third-party (Claude / GPT-OSS).
    Uses the account's own sign-in token against Cloud Code's fetchAvailableModels (what agy itself does);
    the API only reports the rolling 5h window. Cached 60s. {"error": ...} when it can't be read."""
    cache = acc_dir(name) / "usage.json"
    c = read_json(cache, {})
    if not USAGE_FRESH and now() - c.get("at", 0) < 60:
        return c.get("data")
    tok = acc_dir(name) / "home" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    try:
        if MAC:  # macOS: agy keeps the token in the account's own keychain (see ensure_keychain), go-keyring format
            home = acc_dir(name) / "home"
            kc = str(home / "Library" / "Keychains" / "hx.keychain-db")
            env = dict(os.environ, HOME=str(home))
            subprocess.run(["security", "unlock-keychain", "-p", KEYCHAIN_PW, kc], env=env, capture_output=True, timeout=10)
            r = subprocess.run(["security", "find-generic-password", "-s", "gemini", "-a", "antigravity", "-w", kc],
                               env=env, capture_output=True, text=True, timeout=10)
            v = r.stdout.strip()
            if r.returncode or not v:
                return {"error": "not signed in"}
            if v.startswith("go-keyring-base64:"):
                v = v[len("go-keyring-base64:"):]
            t = json.loads(base64.b64decode(v))["token"]
        else:
            t = json.loads(tok.read_text(encoding="utf-8"))["token"]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {"error": "not signed in"}
    try:
        exp = parse_ts(t["expiry"])
        if exp < now() + 120:  # expired, or about to be
            # the access token lives ~1h and is renewed when agy runs; `agy models` does that without a model call
            if renew_agy_token(name):
                return agy_usage(name)
            return {"error": "token expired"}
        hdr = "\n".join([f"Authorization: Bearer {t['access_token']}", "Content-Type: application/json",
                         # the quota service hides the Gemini group from clients that look old (< 2.6.0), so
                         # present the current Antigravity version, like the app does
                         f"User-Agent: antigravity/2.24.0 {'darwin/arm64' if MAC else 'windows/amd64'}", ""])
        # the daily host has the live 5h numbers; the prod host answers with every model at 100% and a made-up
        # reset (it is what the Gemini 4 models and the leader's quota looked frozen on), so it is only a fallback
        models = {}
        for host in ("daily-cloudcode-pa", "cloudcode-pa"):
            r = subprocess.run(["curl", "-sS", "-m", "15", "-X", "POST", "-H", "@-", "-d", "{}",
                                f"https://{host}.googleapis.com/v1internal:fetchAvailableModels"],
                               input=hdr, capture_output=True, text=True, encoding="utf-8", timeout=20)  # token via stdin
            try:
                models = json.loads(r.stdout)["models"]
            except (ValueError, KeyError, TypeError):
                models = {}
            if any("remainingFraction" in (m.get("quotaInfo") or {}) for m in models.values()):
                break
        fam = {}
        for m in models.values():
            q = m.get("quotaInfo") or {}
            if "remainingFraction" not in q or not m.get("displayName"):
                continue
            k = "gem" if m.get("modelProvider") == "MODEL_PROVIDER_GOOGLE" else "tp"
            f = fam.setdefault(k, {"left": 1.0, "reset": ""})
            f["left"] = min(f["left"], q["remainingFraction"])  # the scarcest model of the family
            f["reset"] = max(f["reset"], q.get("resetTime", ""))
        data = {k: {"h5": round((1 - v["left"]) * 100, 1), "resets_at": v["reset"]} for k, v in fam.items()}
        # Weekly: retrieveUserQuotaSummary. Pro lists the third-party group with separate "5h" / "weekly" buckets;
        # other plans list per-model buckets that only show the cap closest to being reached ("closest").
        r = subprocess.run(["curl", "-sS", "-m", "15", "-X", "POST", "-H", "@-", "-d", "{}",
                            # the daily host is what the app reads; the prod host serves stale numbers
                            "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"],
                           input=hdr, capture_output=True, text=True, encoding="utf-8", timeout=20)
        def summary_groups(raw, host_note=None):
            return json.loads(raw).get("groups", [])
        try:
            groups = summary_groups(r.stdout)
            if not any("Gemini" in g.get("displayName", "") for g in groups):
                # the quota service leaves the Gemini group out for some accounts (a Pro plan's, for one) although
                # the app shows its weekly limit, and the prod host's copy lags. `agy -p /usage` prints what the
                # app shows, so take the Gemini weekly bucket from it (cached 10 min: it starts an agy)
                b = agy_cli_weekly(name, "Gemini")
                if b:
                    groups.append({"displayName": "Gemini Models", "buckets": [b]})
            closest, left = None, 2.0
            for g in groups:
                for b in g.get("buckets", []):
                    frac, w = b.get("remainingFraction"), b.get("window")
                    if frac is None:
                        continue
                    if w in ("weekly", "5h"):
                        fam_key = "tp" if "Claude" in g.get("displayName", "") else "gem"
                        e = data.setdefault(fam_key, {})
                        e["week" if w == "weekly" else "h5"] = round((1 - frac) * 100, 1)
                        e["week_resets_at" if w == "weekly" else "resets_at"] = b.get("resetTime", "")
                    elif frac < left:
                        left, closest = frac, b.get("resetTime", "")
            if closest is not None:
                data["closest"] = {"pct": round((1 - left) * 100, 1), "resets_at": closest}
        except (ValueError, AttributeError):
            pass  # no summary: the 5h numbers above still stand
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        old = c.get("data")
        return dict(old, stale=True) if isinstance(old, dict) and "error" not in old else {"error": "unavailable"}
    if "gem" not in data and "tp" not in data:  # e.g. 401 answers carry no models: not a result
        old = c.get("data")
        return dict(old, stale=True) if isinstance(old, dict) and "error" not in old else {"error": "unavailable"}
    # a window the service did not report this time (it drops a group it has nothing to say about) keeps its last
    # value while that window is still running; `carried` tells the panel it is an earlier reading
    old = c.get("data") if isinstance(c.get("data"), dict) else {}
    for f in ("gem", "tp"):
        o, n = old.get(f) or {}, data.get(f)
        if n is None or not o:
            continue
        for key, at in (("h5", "resets_at"), ("week", "week_resets_at")):
            if key in n or key not in o:
                continue
            try:
                alive = bool(o.get(at)) and parse_ts(o[at]) > now()
            except (ValueError, TypeError):
                alive = False
            if alive:
                n[key], n[at] = o[key], o[at]
                n["carried"] = sorted(set(n.get("carried", []) + [key]))
    write_json(cache, {"at": now(), "data": data})
    return data


def cmd_accounts(a, cfg=None):
    cfg = cfg or load_config()
    st = acc_state_load()
    if getattr(a, "json", False):
        global USAGE_FRESH
        USAGE_FRESH = bool(getattr(a, "fresh", False))
        rows = []
        try:  # which Antigravity accounts can run third-party (Claude / GPT-OSS) models at all
            _models = account_models(cfg)
        except Exception:
            _models = {}
        for name in cfg["accounts"]:
            e = acc_entry(st, name)
            rows.append({"name": name, "kind": acc_kind(name), "label": acc_label(name),
                         "signed_in": (acc_dir(name) / "authed").exists(), "runs": e["runs"],
                         "seconds": round(e["seconds"]), "busy": len(e["inflight"]), "last_used": e["last_used"],
                         "families": e["by_family"],
                         "plan": (acc_dir(name) / "plan").read_text().strip() if (acc_dir(name) / "plan").exists() else "",
                         "usage": claude_usage(name) if acc_kind(name) == "claude" else None,
                         "agy": agy_usage(name) if acc_kind(name) == "antigravity" else None,
                         "third_party": any(not m.startswith("gemini") for m in _models.get(name, ["claude"]))
                         if acc_kind(name) == "antigravity" else None,
                         "cooldown": {f: u for f, u in e["cooldown"].items() if u > now()}})
        repo = None
        try:
            repo = find_repo(a.repo, create=False)
        except SystemExit:
            pass
        agy_leader = is_agy_agent(cfg.get("leader_agent"))
        lead_acc = primary_leader_account(cfg) if agy_leader else ""
        # leader_mode / leader_effective: who leads right now (fallback = Claude on leader_fallback.account)
        eff = leader_effective(cfg, repo)
        print(json.dumps({"now": now(), "accounts": rows,
                          "leader": None if agy_leader else (leader_usage(repo) if repo else None),
                          "leader_claude": None if agy_leader else claude_usage(None),
                          "leader_agent": "agy" if agy_leader else "claude", "leader_account": lead_acc,
                          "leader_mode": eff["mode"], "leader_effective": eff,
                          "leader_label": f"{pretty_model(eff['model'])} · {eff['account']}" if eff["account"]
                          else pretty_model(eff["model"])}))
        return
    print(f"{C['B']}accounts{C['0']}")
    for name in cfg["accounts"]:
        e = acc_entry(st, name)
        authed = (acc_dir(name) / "authed").exists()
        label = acc_label(name)
        cds = [f"{f} until {datetime.datetime.fromtimestamp(u).strftime('%H:%M')}"
               for f, u in e["cooldown"].items() if u > now()]
        fams = " ".join(f"{k}:{v}" for k, v in sorted(e["by_family"].items()))
        print(f"  {name:<6} {acc_kind(name):<12} {'✓ signed-in' if authed else '✗ not signed-in':<16} {label:<24} "
              f"runs={e['runs']:<4} busy={len(e['inflight'])} {C['d']}{fams}{C['0']}"
              + (f" {C['y']}cooldown: {', '.join(cds)}{C['0']}" if cds else ""))


def cmd_models(a):
    cfg = load_config()
    avail = available_models(cfg, max_age=0 if a.refresh else 6 * 3600)
    kinds = ready_kinds(cfg)

    def show(m):
        kind, mid = parse_model(m)
        if kind == "antigravity" and avail is not None and mid not in avail:
            return f"{C['d']}{m} (not offered){C['0']}"
        who = [x for x in kinds if account_runs(x, m, cfg)]
        if not who:
            return f"{C['d']}{m} (no {kind} account){C['0']}"
        same = [x for x in kinds if acc_kind(x) == kind]
        return m if len(who) == len(same) else f"{m} {C['d']}({', '.join(who)}){C['0']}"
    for tier, models in cfg["tiers"].items():
        shown = [show(m) for m in models]
        print(f"  {tier:<7} → {' → '.join(shown)}")
    fb = cfg.get("fallback_models", [])
    if fb:
        print(f"  {'fallback':<7} → {', '.join(fb)}  (only when every account is out of quota)")
    print(f"\nedit {CONFIG_PATH} to change. Antigravity models: `hx agy-models` · other agents: <agent>:<model>")


def cmd_agy_models(a):
    cfg = load_config()
    for name in cfg["accounts"]:
        if acc_kind(name) == "antigravity" and (acc_dir(name) / "authed").exists():
            replace_process([cfg["agy_path"], "models"], agy_env(cfg, name))
    die("no signed-in account")


# ───────────────────────────── auth ─────────────────────────────

def save_accounts(names):
    user = read_json(CONFIG_PATH, {})
    user["accounts"] = list(names)
    write_json(CONFIG_PATH, user)


def next_acc_name(cfg):
    i = 1
    # an empty folder is what an add cancelled at a prompt leaves behind: reuse its number
    while f"acc{i}" in cfg["accounts"] or (acc_dir(f"acc{i}").exists() and any(acc_dir(f"acc{i}").iterdir())):
        i += 1
    return f"acc{i}"


def ask(prompt, default=""):
    try:
        ans = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        die("cancelled")
    return ans or default


def auth_status(cfg):
    for name in cfg["accounts"]:
        ok = check_auth(cfg, name)
        blocked = acc_dir(name) / "blocked"
        state = (C['g'] + '✓ signed-in') if ok else (C['y'] + '⚠ blocked') if blocked.exists() \
            else (C['r'] + '✗ not signed-in')
        extra = f"  ({blocked.read_text().strip()} → hx auth test {name})" if blocked.exists() else ""
        prov = next((p["title"] for p in PROVIDERS if p["id"] == acc_meta(name, "provider")), "")
        prov = prov or ("Google · Antigravity" if acc_kind(name) == "antigravity" else acc_kind(name))
        pp = acc_meta(name, "pi_provider")
        prov += f" ({pp})" if pp and acc_kind(name) == "pi" and prov.startswith("Other") else ""
        plan = acc_meta(name, "plan") or "-"
        print(f"  {name:<6} {prov:<28} {plan:<6} {state}{C['0']} {acc_label(name)}{extra}")
    if not cfg["accounts"]:
        print("  no accounts — add one with `hx auth add`")


def auth_login(cfg, name, key=None):
    kind = acc_kind(name)
    how = "API key" if acc_meta(name, "auth") == "key" else AGENTS[kind]["login"]
    print(f"{C['B']}Signing in '{name}'{C['0']} · {AGENTS[kind]['title']} · {how}")
    print(f"{C['d']}sign-in is kept in {acc_dir(name)}{C['0']}")
    agent_login(cfg, name, key)
    print("\nverifying…")
    if check_auth(cfg, name):
        print(f"{C['g']}✓ {name} signed in — stored permanently, no re-login needed.{C['0']}")
        return True
    print(f"{C['y']}{name} is not signed in yet — run `hx auth login {name}` to try again{C['0']}")
    return False


def auth_test(cfg, name, model=None):
    """A real tiny request: catches what a sign-in check can't (account verification, quota)."""
    kind = acc_kind(name)
    model = model or acc_meta(name, "test_model") or AGENT_TEST_MODEL.get(kind, "default")
    full = model if parse_model(model)[0] == kind and ":" in model else (model if kind == "antigravity" else f"{kind}:{model}")
    scratch = acc_dir(name) / "test"
    scratch.mkdir(parents=True, exist_ok=True)
    print(f"testing {name} ({kind}, {parse_model(full)[1]}) with a tiny request…")
    try:
        r = subprocess.run(agent_cmd(cfg, full, "Reply with exactly: OK", scratch), cwd=str(scratch),
                           env=account_env(cfg, name), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=300)
        rc, out = r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        rc, out = 1, "timeout after 5 minutes"
    kind_err = classify_error(cfg, rc, out)
    if kind_err is None:
        b = acc_dir(name) / "blocked"
        if b.exists():
            b.unlink()
        check_auth(cfg, name)
        print(f"{C['g']}✓ {name} works{C['0']}")
        return True
    print(out.strip()[-3000:])
    if kind_err == "account":
        block_account(name, "needs verification/sign-in")
        if acc_meta(name, "auth") == "key":
            print(f"\n{C['y']}→ the API key was refused — enter a new one with `hx auth login {name}`{C['0']}")
        else:
            print(f"\n{C['y']}→ finish the sign-in / verification shown above, then run `hx auth test {name}` again.{C['0']}")
    else:
        print(f"\n{C['y']}→ {kind_err} error (not an account problem){C['0']}")
    return False


def pick(title, items):
    """Choose from [(label, detail)] with ↑↓ + type-to-search (like opencode / pi); numbered list without a TTY
    or on Windows. Returns the index."""
    if WIN or not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(f"{C['B']}{title}{C['0']}")
        for i, (label, detail) in enumerate(items, 1):
            print(f"  {i}) {label}  {C['d']}{detail}{C['0']}")
        while True:
            ans = ask("number: ")
            if ans.isdigit() and 1 <= int(ans) <= len(items):
                return int(ans) - 1
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    width = shutil.get_terminal_size().columns - 2
    query, cur, drawn, result = "", 0, 0, None

    def matches():
        q = query.lower().split()
        return [i for i, (l, d) in enumerate(items) if all(w in f"{l} {d}".lower() for w in q)]

    def clip(text, n):
        return text if len(text) <= n else text[:max(n - 1, 0)] + "…"

    def draw():
        nonlocal drawn
        vis = matches()
        rows = [f"{C['B']}{title}{C['0']}  {C['d']}↑↓ move · type to search · enter select · esc cancel{C['0']}",
                f"  {C['d']}search:{C['0']} {query}"]
        top = max(0, min(cur - 7, len(vis) - 14))
        pad = min(max((len(l) for l, _ in items), default=0), width // 2)
        for j, i in enumerate(vis[top:top + 14], top):
            label, detail = items[i]
            lab = clip(label, width - 4).ljust(pad)
            det = clip(detail, max(width - 6 - len(lab), 0))
            rows.append((f"{C['c']}❯ {lab}{C['0']}" if j == cur else f"  {lab}") + (f"  {C['d']}{det}{C['0']}" if det else ""))
        if not vis:
            rows.append(f"  {C['d']}no match{C['0']}")
        sys.stdout.write((f"\x1b[{drawn}F" if drawn else "") + "\x1b[J" + "\r\n".join(rows) + "\r\n")
        sys.stdout.flush()
        drawn = len(rows)

    def key():
        b = os.read(fd, 1)
        if b == b"\x1b":
            import select
            if select.select([fd], [], [], 0.05)[0]:
                return b + os.read(fd, 2)
            return b
        if b and b[0] >= 0xC0:  # rest of a UTF-8 character (Korean search terms)
            more = 1 if b[0] < 0xE0 else 2 if b[0] < 0xF0 else 3
            b += os.read(fd, more)
        return b

    try:
        tty.setraw(fd)
        draw()
        while True:
            k = key()
            vis = matches()
            if k in (b"\r", b"\n"):
                if vis:
                    result = vis[cur]
                    break
            elif k in (b"\x1b", b"\x03"):
                break
            elif k in (b"\x1b[A", b"\x10"):
                cur = max(cur - 1, 0)
            elif k in (b"\x1b[B", b"\x0e"):
                cur = min(cur + 1, max(len(vis) - 1, 0))
            elif k in (b"\x7f", b"\x08"):
                query, cur = query[:-1], 0
            elif not k.startswith(b"\x1b") and k >= b" ":
                query, cur = query + k.decode(errors="ignore"), 0
            draw()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    sys.stdout.write(f"\x1b[{drawn}F\x1b[J")
    if result is None:
        die("cancelled")
    print(f"{C['B']}{title}{C['0']} {C['g']}{items[result][0]}{C['0']}")
    return result


def pick_via(cfg, prov):
    """First installed CLI that can sign in to this provider; offer to install the preferred one."""
    for k in prov["via"]:
        if agent_installed(cfg, k):
            return k
    want = prov["via"][0]
    print(f"{prov['title']} runs through {AGENTS[want]['title']}, which is not installed. Install command:\n"
          f"  {AGENTS[want]['install']}")
    if sys.stdin.isatty() and want != "antigravity" and ask("install it now? [y/N] ").lower() in ("y", "yes"):
        subprocess.call(AGENTS[want]["install"], shell=True)
        if agent_installed(cfg, want):
            return want
    die(f"install {AGENTS[want]['title']} first, then run `hx auth add` again")


def pi_models(cfg, name):
    """[(id, detail)] from `pi --list-models <provider>` for the account."""
    prov = acc_meta(name, "pi_provider")
    r = subprocess.run([agent_bin(cfg, "pi"), "--list-models"] + ([prov] if prov else []), env=account_env(cfg, name),
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    out = []
    for line in r.stdout.splitlines()[1:]:
        f = line.split()
        if len(f) >= 2 and (not prov or f[0] == prov):
            out.append((f"{f[0]}/{f[1]}", " ".join(f[2:])))
    return out


def offer_tiers(cfg, a, name):
    """Put the new account's models into the tiers (appended = used after the current ones)."""
    kind = acc_kind(name)
    if kind == "antigravity":
        return  # Antigravity models are already there
    tty = sys.stdin.isatty()
    picked = [x.strip() for x in a.tiers.split(",")] if a.tiers is not None else None
    tiers = cfg["tiers"]
    if kind == "pi":
        models = pi_models(cfg, name)
        if not models:
            print(f"{C['y']}pi lists no models for this account yet — add `pi:<provider>/<model>` to the tiers by hand{C['0']}")
            return
        suggest = {}
        for tier in tiers:
            if picked is not None and tier not in picked:
                continue
            if picked is None and not tty:
                continue
            opts = [("(don't use in this tier)", "")] + models
            i = pick(f"{tier} tier — model for {name}:", opts)
            if i:
                suggest[tier] = models[i - 1][0]
    else:
        suggest = AGENT_TIER_MODELS.get(kind, {})
    changed = False
    for tier, m in suggest.items():
        mid = f"{kind}:{m}"
        if tier not in tiers or mid in tiers[tier]:
            continue
        if kind == "pi":
            use = True  # chosen above
        elif picked is None and tty:
            use = ask(f"use {mid} in the {tier} tier (after the current models)? [Y/n] ").lower() not in ("n", "no")
        else:
            use = picked is not None and tier in picked
        if use:
            tiers[tier].append(mid)
            changed = True
    if changed:
        user = read_json(CONFIG_PATH, {})
        user["tiers"] = tiers
        write_json(CONFIG_PATH, user)
        print("tiers now:")
        for k, v in tiers.items():
            print(f"  {k:<7} → {' → '.join(v)}")
        print(f"{C['d']}reorder them in {CONFIG_PATH} (earlier = preferred){C['0']}")


def auth_add(cfg, a):
    """Add a worker account the way opencode / pi do it: pick the service, then sign in (OAuth or API key)."""
    tty = sys.stdin.isatty()
    by_id = {p["id"]: p for p in PROVIDERS}
    if a.provider:
        prov = by_id.get(a.provider) or die(f"unknown provider '{a.provider}' (have: {', '.join(by_id)})")
    elif a.kind:  # older spelling: --kind <cli>
        k = norm_kind(a.kind)
        prov = next((p for p in PROVIDERS if p["via"][0] == k), None) or die(f"unknown agent '{a.kind}'")
    else:
        if not tty:
            die("this needs an interactive terminal (sign-in opens a browser / prompts) — run `hx auth add` in "
                f"Terminal, or name it up front: hx auth add --provider <{' | '.join(by_id)}>")

        def detail(p):
            have = sum(1 for x in cfg["accounts"] if acc_meta(x, "provider") == p["id"]
                       or (p["id"] == "antigravity" and acc_kind(x) == "antigravity"))
            via = next((k for k in p["via"] if agent_installed(cfg, k)), None)
            tool = f"via {AGENTS[via]['bin']}" if via else f"needs {AGENTS[p['via'][0]]['bin']}"
            return f"{p['note']} · {tool}" + (f" · {have} account(s)" if have else "")
        prov = PROVIDERS[pick("Add a worker account — select provider", [(p["title"], detail(p)) for p in PROVIDERS])]
    kind = norm_kind(a.via) if a.via else pick_via(cfg, prov)
    if kind not in prov["via"]:
        die(f"{prov['title']} can't run through {kind} (only {', '.join(prov['via'])})")
    pprov = prov.get("pi", "")
    if prov["id"] == "api-key":
        if a.pi_provider:
            pprov = a.pi_provider
        elif tty:
            pprov = PI_KEY_PROVIDERS[pick("API key for", [(n, pid) for pid, n in PI_KEY_PROVIDERS])][0]
        else:
            die("--pi-provider is required for --provider api-key")
    name = a.name or next_acc_name(cfg)
    if name.isdigit():
        name = f"acc{name}"
    if name in cfg["accounts"]:
        die(f"{name} already exists — `hx auth login {name}` signs it in again")
    label = a.label if a.label is not None else (ask("label (e.g. the account's email, optional): ") if tty else "")
    key = None
    if prov["auth"] == "key":
        key = os.environ.get("HX_API_KEY") or (ask_secret("API key (input hidden): ") if tty else
                                                die("set HX_API_KEY to pass the key without a terminal"))
    plan = a.plan or ""
    plans = cfg.get("plans", {})
    if not plan and tty and plans:
        opts = [(k, f"rank {v.get('rank', 0)} · {', '.join(v.get('models') or ['*'])}") for k, v in plans.items()]
        i = pick("plan of this account:", [("(none — anything it offers)", "")] + opts)
        plan = opts[i - 1][0] if i else ""
    if plan and plan not in plans:
        die(f"unknown plan '{plan}' (have: {', '.join(plans)})")
    acc_dir(name).mkdir(parents=True, exist_ok=True)  # after the prompts: cancelling one leaves nothing
    for f, v in (("kind", kind), ("provider", prov["id"]), ("pi_provider", pprov), ("auth", prov["auth"]),
                 ("label", label), ("plan", plan)):
        if v:
            (acc_dir(name) / f).write_text(v)
    save_accounts(cfg["accounts"] + [name])
    cfg = load_config()
    print(f"\n{C['g']}added {name}{C['0']} · {prov['title']} via {AGENTS[kind]['title']}"
          f"{' · ' + pprov if pprov and kind == 'pi' else ''}{' · ' + label if label else ''}\n")
    if not auth_login(cfg, name, key):
        return
    if kind == "pi":
        models = pi_models(cfg, name)
        if models:
            (acc_dir(name) / "test_model").write_text(f"pi:{models[0][0]}")
    auth_test(cfg, name)
    offer_tiers(cfg, a, name)


def auth_logout(cfg, name):
    kind = acc_kind(name)
    env, b = account_env(cfg, name), agent_bin(cfg, kind)
    if kind == "claude" and agent_installed(cfg, kind):
        subprocess.call([b, "auth", "logout"], env=env)
    elif kind == "codex" and agent_installed(cfg, kind):
        subprocess.call([b, "logout"], env=env)
    d = acc_home(name) / ".gemini" if kind == "antigravity" else acc_dir(name) / kind
    if d.exists():
        shutil.rmtree(d)
    for m in ("authed", "blocked"):
        if (acc_dir(name) / m).exists():
            (acc_dir(name) / m).unlink()
    print(f"{name} signed out")


def trash(path):
    """Move to the macOS Trash (or ~/.hx/removed elsewhere) instead of deleting."""
    base = REAL_HOME / ".Trash" if MAC else HX_HOME / "removed"
    base.mkdir(parents=True, exist_ok=True)
    dst = base / f"hx-{path.name}-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    shutil.move(str(path), str(dst))
    return dst


def auth_remove(cfg, name):
    if name not in cfg["accounts"]:
        die(f"unknown account {name}")
    if acc_entry(acc_state_load(), name)["inflight"]:
        die(f"{name} is running a task right now — try again when it is idle")
    save_accounts([x for x in cfg["accounts"] if x != name])
    if acc_dir(name).exists():
        dst = trash(acc_dir(name))
        print(f"removed {name} (its sign-in folder is in {dst})")
    with flock(ACC_LOCK):
        st = acc_state_load()
        st.pop(name, None)
        write_json(ACC_STATE, st)
    print("close the gap in the numbering with `hx auth renumber`")


def auth_renumber(cfg):
    """acc2, acc5 → acc1, acc2 (same order). Sign-ins move along with their folders."""
    # only accN accounts are numbered; a named one (the Gemini leader's "leader") keeps its name
    keep = [n for n in cfg["accounts"] if not re.fullmatch(r"acc\d+", n)]
    names = [n for n in cfg["accounts"] if n not in keep]
    target = [f"acc{i}" for i in range(1, len(names) + 1)]
    if names == target:
        print("already numbered " + ", ".join(target))
        return
    for t in target:
        if t not in names and acc_dir(t).exists():
            die(f"{acc_dir(t)} exists but is not a configured account — move it away first")
    with flock(ACC_LOCK):
        st = acc_state_load()
        busy = [x for x in names if acc_entry(st, x)["inflight"]]
        if busy:
            die(f"{', '.join(busy)} running a task right now — try again when idle")
        for x in names:
            if acc_dir(x).exists():
                acc_dir(x).rename(acc_dir(f".renumber-{x}"))
        for x, t in zip(names, target):
            if acc_dir(f".renumber-{x}").exists():
                acc_dir(f".renumber-{x}").rename(acc_dir(t))
        write_json(ACC_STATE, {t: st[x] for x, t in zip(names, target) if x in st})
        save_accounts(keep + target)
    for x, t in zip(names, target):
        if x != t:
            print(f"  {x} → {t}  {acc_label(t)}")
            if acc_kind(t) == "claude" and MAC:
                print(f"  {C['y']}{t}: Claude Code keys its keychain entry to the folder — run `hx auth login {t}`{C['0']}")


def auth_plan(cfg, a):
    plans = cfg.get("plans", {})
    if not a.name:
        for k, v in plans.items():
            print(f"  {k:<8} rank {v.get('rank', 0)}  {', '.join(v.get('models') or ['*'])}")
        print()
        for x in cfg["accounts"]:
            print(f"  {x:<6} {acc_meta(x, 'plan') or '(none)'}")
        print(f"\nset: hx auth plan <account> <{' | '.join(plans)} | none>   ·   edit plans in {CONFIG_PATH}")
        return
    name = f"acc{a.name}" if a.name.isdigit() else a.name
    if name not in cfg["accounts"]:
        die(f"unknown account {name}")
    if not a.value:
        print(f"{name}: {acc_meta(name, 'plan') or '(none)'}")
        return
    f = acc_dir(name) / "plan"
    if a.value == "none":
        if f.exists():
            f.unlink()
    elif a.value not in plans:
        die(f"unknown plan '{a.value}' (have: {', '.join(plans)})")
    else:
        f.write_text(a.value)
    print(f"{name} → plan {a.value}")


def cmd_auth(a):
    cfg = load_config()
    ensure_global()
    if a.action == "status":
        return auth_status(cfg)
    if a.action == "add":
        return auth_add(cfg, a)
    if a.action == "renumber":
        return auth_renumber(cfg)
    if a.action == "plan":
        return auth_plan(cfg, a)
    name = a.name
    if not name:
        die(f"usage: hx auth {a.action} <account>  (e.g. acc1)")
    if name.isdigit():
        name = f"acc{name}"
    if a.action == "login":
        if name not in cfg["accounts"]:
            # new slot by name: same as `hx auth add --name`
            a.name = name
            return auth_add(cfg, a)
        if a.label:
            (acc_dir(name) / "label").write_text(a.label)
        auth_login(cfg, name)
    elif a.action == "test":
        auth_test(cfg, name, a.model)
    elif a.action == "logout":
        auth_logout(cfg, name)
    elif a.action == "remove":
        auth_remove(cfg, name)


# ───────────────────────────── leader fallback ─────────────────────────────
# A Gemini leader (leader_agent agy) stalls when its account's Gemini quota runs out. The dispatcher then swaps it
# for a Claude Code leader on config leader_fallback.account and back once the quota returns. The swap restarts the
# agent inside the existing leader pane; the leader's state lives in hx (tasks, epics), so nothing else moves.
# State: <repo>/.hx/leader_mode.json {"mode": "primary"|"fallback", "since", "until", "reason", "forced"}.

LEADER_SWITCH_MIN_SEC = 600  # hysteresis: automatic switches at most this often
LEADER_CHECK_SEC = 120       # quota lookups for the leader account at most this often (in a background thread)
LEADER_PANE_CHECK_SEC = 30   # how often the dispatcher checks that the leader pane runs the agent of the mode
LEADER_RETRY_SEC = 300       # after a failed restart in the leader pane


def is_agy_agent(agent):
    return (agent or "claude") in ("agy", "antigravity", "gemini")


def fallback_cfg(cfg):
    return {**DEFAULT_CONFIG["leader_fallback"], **(cfg.get("leader_fallback") or {})}


def primary_leader_account(cfg):
    """The Antigravity account a Gemini leader runs under: config leader_account, else the first agy account."""
    return cfg.get("leader_account") or next((n for n in cfg["accounts"] if acc_kind(n) == "antigravity"), "")


def pretty_model(model):
    """claude-opus-5-5 → Opus 5.5 (for the usage panel); anything else unchanged."""
    m = re.fullmatch(r"(?:claude[-:])?(opus|sonnet|haiku|fable)-?(\d+)?-?(\d+)?", str(model or ""))
    if not m:
        return str(model or "")
    return " ".join(x for x in (m.group(1).capitalize(), ".".join(g for g in m.groups()[1:] if g)) if x)


def leader_mode_path(repo):
    return repo.dir / "leader_mode.json"


def leader_mode(repo, cfg=None):
    """Read-only: the leader mode of the repo. A missing or broken file reads as primary; so does a fallback when the
    leader is not a Gemini leader (nothing to fall back from) or, unless forced, when leader_fallback is disabled."""
    cfg = cfg or load_config()
    try:
        raw = read_json(leader_mode_path(repo), {})
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    st = {"mode": raw.get("mode") if raw.get("mode") in ("primary", "fallback") else "primary",
          "since": raw.get("since") if isinstance(raw.get("since"), (int, float)) else 0,
          "until": raw.get("until") if isinstance(raw.get("until"), (int, float)) else None,
          "reason": str(raw.get("reason") or ""), "forced": bool(raw.get("forced"))}
    if raw.get("fallback_session"):
        st["fallback_session"] = str(raw["fallback_session"])
    if st["mode"] == "fallback":
        if not is_agy_agent(cfg.get("leader_agent")):
            st.update(mode="primary", reason="leader_agent is not agy: no fallback")
        elif not fallback_cfg(cfg).get("enabled") and not st["forced"]:
            st.update(mode="primary", reason="leader_fallback disabled")
    # a fallback whose quota reset has passed waits for the dispatcher to switch back (it needs a running dispatcher)
    st["stale"] = st["mode"] == "fallback" and not st["forced"] and bool(st["until"]) and st["until"] < now()
    return st


def write_leader_mode(repo, mode, reason, until=None, forced=False, **extra):
    st = {"mode": mode, "since": now(), "until": until, "reason": reason, "forced": bool(forced), **extra}
    write_json(leader_mode_path(repo), st)
    return st


def leader_effective(cfg, repo=None):
    """Who leads now: {"mode", "agent" (agy|claude), "account" ('' = the default ~/.claude login), "model"}."""
    st = leader_mode(repo, cfg) if repo else {"mode": "primary"}
    if st["mode"] == "fallback":
        fb = fallback_cfg(cfg)
        return {"mode": "fallback", "agent": fb.get("agent") or "claude", "account": fb.get("account") or "",
                "model": fb.get("model") or "opus"}
    if is_agy_agent(cfg.get("leader_agent")):
        return {"mode": "primary", "agent": "agy", "account": primary_leader_account(cfg),
                "model": cfg.get("leader_agy_model") or "gemini-4-neon-high"}
    return {"mode": "primary", "agent": "claude", "account": "", "model": cfg.get("leader_model") or "opus"}


def leader_quota(cfg):
    """Gemini quota of the Gemini leader's account: {"account", "wait" (epoch until it is usable again, 0 = usable),
    "h5", "week" (% used)} or None when unknown. Uses agy_usage's cache (and agy_cli_weekly's 10 min one)."""
    acc = primary_leader_account(cfg)
    if not acc or acc_kind(acc) != "antigravity":
        return None
    u = agy_usage(acc)
    if not isinstance(u, dict) or u.get("error"):
        return None
    g = u.get("gem") or {}
    if g.get("h5") is None and g.get("week") is None:
        return None
    return {"account": acc, "wait": agy_quota_wait(acc, cfg.get("leader_agy_model") or "gemini-4-neon-high"),
            "h5": g.get("h5"), "week": g.get("week")}


def leader_mode_decide(st, q, cfg, t=None):
    """Automatic switch for the state `st` (leader_mode) given the quota `q` (leader_quota, None = unknown):
    (mode, until, reason) or None to stay. Forced states never change; no switch within LEADER_SWITCH_MIN_SEC."""
    t = t or now()
    fb = fallback_cfg(cfg)
    if st.get("forced") or t - (st.get("since") or 0) < LEADER_SWITCH_MIN_SEC:
        return None
    if st["mode"] == "primary":
        if not fb.get("enabled") or not is_agy_agent(cfg.get("leader_agent")) or not q or not q.get("wait"):
            return None
        return ("fallback", q["wait"], f"Gemini quota of {q.get('account')} used up (5h {q.get('h5')}% · week "
                                       f"{q.get('week')}%) until {ts(q['wait'])}")
    if q and q.get("wait"):
        return None  # still used up
    resume = float(fb.get("resume_below_pct") or 90)
    known = [q.get(k) for k in ("h5", "week") if q and q.get(k) is not None]
    if known and all(p < resume for p in known):
        return "primary", None, f"Gemini quota back (5h {q.get('h5')}% · week {q.get('week')}% < {resume:g}%)"
    if st.get("until") and t >= st["until"]:
        return "primary", None, f"Gemini quota window reset at {ts(st['until'])}"
    return None


SHELL_EXES = ("powershell", "pwsh", "cmd", "bash", "zsh", "sh", "nu")


def is_shell_proc(name, argv=None):
    """True when the foreground process (hc get → foreground.name / argv) is a plain shell."""
    exe = name or ((argv or [None])[0])
    if not exe:
        return False
    exe = re.split(r"[\\/]", str(exe).strip('"'))[-1].lower()
    return re.sub(r"\.exe$", "", exe) in SHELL_EXES


QUOTA_RESET_RE = re.compile(r"resets?\s+in\s+((?:\d+\s*[hms]\s*)+)", re.I)


def parse_quota_reset(text):
    """Seconds until the quota resets, from an agy "Individual quota reached. ... Resets in 2h40m34s." message in
    the last 40 lines of `text`, plus the matched line (to recognise the same message later); None if absent."""
    lines = [x for x in (text or "").splitlines() if x.strip()][-40:]
    if not any("quota reached" in x.lower() for x in lines):
        return None
    for line in reversed(lines):
        m = QUOTA_RESET_RE.search(line)
        if m:
            secs = sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u.lower()]
                       for n, u in re.findall(r"(\d+)\s*([hms])", m.group(1), re.I))
            return secs, line.strip()
    return None


def pane_tail(pane, lines=40):
    if is_hc(pane):
        return hc_text("read", "--lines", str(lines), pane, timeout=15)
    r = herdr_run("pane", "read", pane, "--source", "recent-unwrapped", "--lines", str(lines), timeout=15)
    return r.stdout if r else ""


_PANE_QUOTA_SEEN = {}  # matched quota line -> when first seen (a message left on screen keeps its first time)


def leader_pane_quota_wait(repo, t=None):
    """When the agy leader's pane shows "quota reached ... Resets in XhYmZs": the time the quota is back (+60s),
    counted from when that message was first seen. None otherwise (also when the pane runs no agy leader)."""
    t = t or now()
    pane = read_json(repo.session, {}).get("leader_pane")
    if not pane or leader_agent_in_pane(pane) != "agy":
        return None
    hit = parse_quota_reset(pane_tail(pane, 40))
    if not hit:
        return None
    secs, line = hit
    first = _PANE_QUOTA_SEEN.setdefault(line, t)
    if len(_PANE_QUOTA_SEEN) > 50:
        for k in list(_PANE_QUOTA_SEEN)[:-10]:
            _PANE_QUOTA_SEEN.pop(k, None)
    wait = first + secs + 60
    return wait if wait > t else None


def merge_pane_quota(q, wait, cfg):
    """Fold the pane-text quota wait into the usage-based quota `q` (None = unknown)."""
    if not wait:
        return q
    if not q:
        return {"account": primary_leader_account(cfg), "wait": wait, "h5": None, "week": None, "src": "pane"}
    return {**q, "wait": max(q.get("wait") or 0, wait)}


def leader_agent_in_pane(pane):
    """Which leader agent the pane runs: "agy" | "claude" | None. Judged by the executable of each foreground
    process (not the whole command line: the fallback leader's first message talks about Gemini)."""
    if is_hc(pane):
        # hc's `agent` label is sticky: it still says "antigravity" after agy exits and the pane is back at its
        # shell prompt. A plain shell in the foreground means no agent runs, whatever the label says.
        fg = (hc_term(pane) or {}).get("foreground") or {}
        if is_shell_proc(fg.get("name"), fg.get("argv")):
            return None
        a = str((hc_live().get(pane) or {}).get("agent", "")).lower()
        if a.startswith("claude"):
            return "claude"
        if a.startswith(("antigravity", "agy", "gemini")):
            return "agy"
        procs = " ".join(fg.get("argv") or [])
    else:
        procs = pane_procs(pane)
    found = None
    for line in (procs or "").splitlines():
        toks = line.strip().strip('"').split()
        if not toks:
            continue
        names = [re.split(r"[\\/]", x.strip('"'))[-1].lower() for x in toks[:2]]
        exe = re.sub(r"\.(exe|cmd|bat|ps1|js)$", "", names[0])
        if exe in ("agy", "antigravity", "gemini"):
            return "agy"
        if exe == "claude" or (exe in ("node", "bun") and len(toks) > 1 and re.search(r"claude", toks[1], re.I)):
            found = "claude"
    return found


def pane_keys(pane, *keys):
    if is_hc(pane):
        return hc("keys", pane, *keys)[0] is not None
    return herdr("pane", "send-keys", pane, *keys)[0] is not None


def stop_leader(pane, wait=12):
    """End the agent in the leader pane; the pane / terminal itself stays (its shell remains). Claude Code and agy
    exit only on a SECOND ctrl+c / ctrl+d pressed within about a second ("Press Ctrl-C again to exit"), so each
    pair is sent back to back (esc first clears a half-typed prompt or an open menu); True once no leader agent
    runs there."""
    for keys in (("esc", "ctrl+c", "ctrl+c"), ("ctrl+d", "ctrl+d"), ("esc", "ctrl+c", "ctrl+c")):
        for k in keys:
            pane_keys(pane, k)
            time.sleep(0.3)
        end = now() + wait / 2
        while now() < end:
            time.sleep(1)
            if not leader_agent_in_pane(pane):
                return True
    return not leader_agent_in_pane(pane)


def restart_leader(repo, pane, log=print):
    """Replace whatever leader runs in the pane with the one the current mode asks for (`hx leader --continue-last`
    decides: the Gemini leader restarted mid-project, or the fallback leader). An in-flight turn is lost."""
    if not stop_leader(pane):
        log(f"leader: could not stop the agent in pane {pane}")
        return False
    time.sleep(1)  # back at the shell prompt
    res, err = start_leader(pane, pane_cmd(repo, "leader --continue-last", hc=is_hc(pane)))
    if res is None:
        log(f"leader: restart in pane {pane} failed ({err})")
        return False
    return True


def notify_user(repo, msg, log=print):
    """Tell the user (dispatcher log + herdr notification) without messaging the leader, which is being replaced."""
    log(msg)
    if read_json(repo.session, {}).get("mux") == "herdr":
        herdr("notification", "show", "hx", "--body", msg)


_LEADER_WATCH = {"at": 0, "res": None, "thread": None, "pane_at": 0, "retry_at": 0}


def leader_watch(repo, cfg, log=print, sync=False):
    """Dispatcher step: the Gemini leader while its quota lasts, the fallback leader while it is used up, and the
    leader pane running the agent of that mode. The quota lookup runs in a thread so the loop never waits on it."""
    W = _LEADER_WATCH
    if not is_agy_agent(cfg.get("leader_agent")):
        return  # a Claude leader has no fallback (leader_mode reads as primary)
    t = now()
    th = W["thread"]
    if fallback_cfg(cfg).get("enabled") and (th is None or not th.is_alive()) and t - W["at"] >= LEADER_CHECK_SEC:
        W["at"] = t

        def look():
            try:
                q = leader_quota(cfg)
            except Exception:
                q = None
            try:  # the usage API can lag (99.1% shown while agy already says "quota reached"): read the pane too
                q = merge_pane_quota(q, leader_pane_quota_wait(repo), cfg)
            except Exception:
                pass
            W["res"] = (q,)
        if sync:
            look()
        else:
            W["thread"] = threading.Thread(target=look, daemon=True)
            W["thread"].start()
    res, W["res"] = W["res"], None
    switched = None
    if res is not None:
        q = res[0]
        # re-read under the lock: a `hx leader --mode` or a second dispatcher may have changed it meanwhile
        with flock(repo.dir / "leader_mode.lock"):
            st = leader_mode(repo, cfg)
            d = leader_mode_decide(st, q, cfg)
            if d:
                switched = write_leader_mode(repo, d[0], d[2], until=d[1])
            elif st["mode"] == "fallback" and not st["forced"] and q and q.get("wait") and q["wait"] != st["until"]:
                raw = read_json(leader_mode_path(repo), {}) or {}
                raw["until"] = q["wait"]  # used up for longer than first thought (weekly cap after the 5h one)
                write_json(leader_mode_path(repo), raw)
    if switched:
        fb = fallback_cfg(cfg)
        if switched["mode"] == "fallback":
            notify_user(repo, f"leader → fallback: Claude {fb['model']} on {fb['account']} — {switched['reason']}. "
                              f"{fb['account']} also runs workers; they share its Claude quota.", log)
        else:
            notify_user(repo, f"leader → primary: Gemini {cfg.get('leader_agy_model')} on "
                              f"{primary_leader_account(cfg)} — {switched['reason']}", log)
    if switched or (t - W["pane_at"] >= LEADER_PANE_CHECK_SEC and t >= W["retry_at"]):
        W["pane_at"] = t
        sync_leader_pane(repo, cfg, log)


def sync_leader_pane(repo, cfg, log=print):
    """Restart the leader in its pane when it runs the other mode's agent. A pane without a leader (--no-leader,
    exited) is left alone: `hx up` starts the right one."""
    sess = read_json(repo.session, {})
    pane = sess.get("leader_pane")
    if not pane or sess.get("mux") not in ("herdr", "hc"):
        return None
    have = leader_agent_in_pane(pane)
    eff = leader_effective(cfg, repo)
    if not have or have == eff["agent"]:
        return None
    log(f"leader: pane {pane} runs {have}, mode {eff['mode']} wants {eff['agent']} {eff['model']}"
        + (f" on {eff['account']}" if eff["account"] else "") + " — restarting it")
    ok = restart_leader(repo, pane, log)
    if not ok:
        _LEADER_WATCH["retry_at"] = now() + LEADER_RETRY_SEC
    return ok


def set_leader_mode(repo, cfg, mode):
    """`hx leader --mode`: primary / fallback stick (forced) until `--mode auto`."""
    with flock(repo.dir / "leader_mode.lock"):
        cur = leader_mode(repo, cfg)
        if mode == "auto":
            raw = read_json(leader_mode_path(repo), {}) or {}
            raw = raw if isinstance(raw, dict) else {}
            raw.update(mode=cur["mode"], forced=False, reason=f"auto (was {cur['reason'] or cur['mode']})")
            raw.setdefault("since", 0)
            write_json(leader_mode_path(repo), raw)
            return
        if mode == "fallback" and not is_agy_agent(cfg.get("leader_agent")):
            die("leader fallback only applies to a Gemini leader (config leader_agent: agy)")
        extra = {"fallback_session": cur["fallback_session"]} \
            if mode == "fallback" and cur["mode"] == "fallback" and cur.get("fallback_session") else {}
        write_leader_mode(repo, mode, f"forced by the user (hx leader --mode {mode})", forced=True, **extra)


def print_leader_mode(repo, cfg, as_json=False):
    st = leader_mode(repo, cfg)
    eff = leader_effective(cfg, repo)
    if as_json:
        print(json.dumps({**st, "effective": eff}))
        return
    col = C["y"] if st["mode"] == "fallback" else C["g"]
    print(f"{C['B']}leader mode{C['0']} {col}{st['mode']}{C['0']}" + (" (forced — `hx leader --mode auto` to undo)"
                                                                     if st["forced"] else " (auto)"))
    print(f"  leader: {eff['agent']} · {eff['model']}" + (f" · {eff['account']}" if eff["account"] else ""))
    if st["since"]:
        print(f"  since {ts(st['since'])}" + (f" · Gemini quota back at {ts(st['until'])}" if st["until"] else ""))
    if st["reason"]:
        print(f"  reason: {st['reason']}")
    if st["stale"]:
        print(f"  {C['y']}the quota window has reset; the dispatcher switches back within a few minutes{C['0']}")
    if st["mode"] == "fallback" and eff["account"] in cfg["accounts"]:
        print(f"  {C['d']}{eff['account']} also runs workers: they share its Claude quota{C['0']}")
    if not dispatch_pid(repo):
        print(f"  {C['y']}no dispatcher running: automatic switching needs `hx up`{C['0']}")


def cmd_leader_mode(a):
    cfg = load_config()
    print_leader_mode(find_repo(a.repo), cfg, getattr(a, "json", False))


FALLBACK_FIRST = (
    "[hx] You are a TEMPORARY replacement hx team leader ({model} on account {account}): the regular Gemini leader "
    "is out of quota ({reason}). Read the file {pfile} now and follow it as your standing instructions for this "
    "whole session (it is also your system prompt). Then run `hx status` and `hx ls` to recover where the project "
    "stands, and continue the project from there. hx replaces you with the Gemini leader automatically once its "
    "quota is back, possibly mid-task, so keep every decision and plan in hx (tasks, epics, specs), not only in "
    "this conversation.")


# Commands the leader runs unattended. hx itself (approve pushes, opens and merges PRs) plus read-only git / gh.
# Each is allowed for both shell tools: on Windows Claude Code may run them through PowerShell instead of Bash.
LEADER_ALLOW_CMDS = ["hx", "git log", "git diff", "git show", "git status", "git branch", "git rev-parse",
                     "git ls-files", "gh pr view", "gh pr list", "gh pr checks", "gh pr diff", "gh issue view",
                     "gh issue list"]


def leader_allow_rules(cfg):
    cmds = cfg.get("leader_allow_cmds") or LEADER_ALLOW_CMDS
    return [f"{tool}({c}:*)" for c in cmds for tool in ("Bash", "PowerShell")]


def ensure_leader_permissions(repo, cfg):
    """Merge the leader's allow rules into <repo>/.claude/settings.local.json, so an unattended leader is never
    stopped at a permission prompt / auto-mode block for its own hx commands (--allowedTools covers the session,
    this also covers a leader the user resumes by hand). Existing settings and rules are kept; the file is
    git-excluded locally so no worker or approve ever commits it."""
    path = repo.root / ".claude" / "settings.local.json"
    try:
        # strict parse: a file that does not parse is left alone rather than replaced
        data = json.loads(path.read_text(encoding="utf-8-sig") or "{}") if path.exists() else {}
        if not isinstance(data, dict) or not isinstance(data.get("permissions", {}), dict) \
                or not isinstance(data.get("permissions", {}).get("allow", []), list):
            raise ValueError("unexpected layout")
        allow = data.setdefault("permissions", {}).setdefault("allow", [])
        missing = [r for r in leader_allow_rules(cfg) if r not in allow]
        if missing:
            allow.extend(missing)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, data)
        common = git(repo.root, "rev-parse", "--git-common-dir", check=False).stdout.strip()
        if common:
            excl = (repo.root / common if not Path(common).is_absolute() else Path(common)) / "info" / "exclude"
            text = excl.read_text(encoding="utf-8") if excl.exists() else ""
            if ".claude/settings.local.json" not in text.split("\n"):
                excl.parent.mkdir(parents=True, exist_ok=True)
                excl.write_text(text + ("" if not text or text.endswith("\n") else "\n")
                                + ".claude/settings.local.json\n", encoding="utf-8")
    except (OSError, ValueError) as e:
        print(f"{C['y']}hx leader: could not update {path}: {e}{C['0']}", flush=True)


def claude_leader_argv(cfg, pfile, model, name):
    cmd = [cfg["claude_path"], "--model", claude_model(cfg, model), "--name", name, "--append-system-prompt-file", str(pfile),
           "--allowedTools", ",".join(leader_allow_rules(cfg))]
    if cfg.get("leader_permission_mode"):
        cmd += ["--permission-mode", cfg["leader_permission_mode"]]
    return cmd


def run_fallback_leader(a, cfg, repo, pfile, st):
    """The fallback leader: Claude Code under leader_fallback.account's sign-in. Its own session only — never the
    Gemini leader's, never a worker's; resumed (--continue-last) only within the same fallback period."""
    fb = fallback_cfg(cfg)
    acc = fb.get("account") or ""
    if (fb.get("agent") or "claude") != "claude":
        die(f"leader_fallback.agent {fb.get('agent')!r} is not supported (only claude)")
    if acc not in cfg["accounts"] or acc_kind(acc) != "claude":
        die(f"leader_fallback.account {acc!r} is not a Claude account of this hx (`hx auth status`)")
    env = account_env(cfg, acc)
    claude_seed_config(acc, repo.root)
    ensure_leader_permissions(repo, cfg)
    print(f"{C['y']}hx leader (fallback): Claude {fb['model']} on {acc} — {st['reason']}. "
          f"{acc} also runs workers; they share its quota.{C['0']}", flush=True)
    cmd = claude_leader_argv(cfg, pfile, fb["model"], "hx-leader-fallback")
    sid = st.get("fallback_session") or ""
    transcript = Path(env["CLAUDE_CONFIG_DIR"]) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo.root)) \
        / f"{sid}.jsonl"
    first = None
    if a.continue_last and sid and transcript.exists():
        cmd += ["--resume", sid]
    else:
        sid = str(uuid.uuid4())
        with flock(repo.dir / "leader_mode.lock"):
            raw = read_json(leader_mode_path(repo), {}) or {}
            if isinstance(raw, dict) and raw.get("mode") == "fallback":
                raw["fallback_session"] = sid
                write_json(leader_mode_path(repo), raw)
        cmd += ["--session-id", sid]
        first = FALLBACK_FIRST.format(model=fb["model"], account=acc, reason=st["reason"] or "fallback", pfile=pfile)
    cmd += a.claude_args or []
    if a.goal_file:
        a.goal = Path(a.goal_file).read_text(encoding="utf-8").strip()
    msgs = [m for m in (first, a.goal) if m]
    if msgs:
        if WIN:  # sent as chat messages once Claude is up (see deliver_leader), the briefing ahead of older ones
            for m in reversed(msgs):
                deliver_leader(repo, m, first=True)
        else:
            cmd.append("\n\n".join(msgs))
    os.chdir(repo.root)
    replace_process(cmd, env)


# ───────────────────────────── herdr session ─────────────────────────────

def leader_agy_cmd(cfg, repo, pfile, continue_last, goal):
    """Leader on Antigravity (Gemini) instead of Claude Code: (argv, env) for an interactive agy that runs under
    config `leader_account`'s sign-in. Gemini quota is reserved for the leader (tiers hold only third-party models)."""
    acc = primary_leader_account(cfg)
    if not acc:
        die("leader_agent is agy but no Antigravity account is configured (config: leader_account)")
    argv = [agent_bin(cfg, "antigravity"), "--model", cfg.get("leader_agy_model") or "gemini-4-neon-high",
            "--dangerously-skip-permissions", "--add-dir", str(repo.root)]
    # no --continue: it would resume the account's most recent conversation, which is a worker's task. The
    # leader's state lives in the repo (`hx status`, `hx ls`), so a restart just starts fresh and re-reads it.
    first = (f"You are the hx team leader. Read the file {pfile} now and follow it as your standing instructions "
             f"for this whole session (it is your system prompt).")
    if continue_last:
        first += " You are being restarted mid-project: run `hx status` and `hx ls` first to see where things stand."
    if goal and not continue_last:
        first += f"\n\nGoal from the user:\n{goal}"
    argv += ["-i", first]
    return argv, account_env(cfg, acc)


def cmd_leader(a):
    cfg = load_config()
    repo = find_repo(a.repo)
    ensure_main_guard(repo)
    if getattr(a, "mode", None):
        # only changes the state: the dispatcher restarts the leader in its pane to match (within ~30s)
        set_leader_mode(repo, cfg, a.mode)
        print_leader_mode(repo, cfg)
        return
    # the prompt file is rewritten on every start, so a mode switch always gets the current leader.md (it has no
    # agent-specific wording; the fallback leader's briefing is its first message)
    prompt = LEADER_PROMPT.read_text() if LEADER_PROMPT.exists() else ""
    prompt = prompt.replace("{{REPO}}", str(repo.root)).replace("{{WORKERS}}", str(cfg["workers"])).replace("{{TIERS}}", "\n".join(
        f"- {k}: {', '.join(v)}" for k, v in cfg["tiers"].items()))
    # via a file: long multi-line arguments don't survive Windows .cmd shims
    pfile = repo.dir / "leader_prompt.md"
    pfile.write_text(prompt, encoding="utf-8")
    st = leader_mode(repo, cfg)
    if st["mode"] == "fallback":
        return run_fallback_leader(a, cfg, repo, pfile, st)
    if is_agy_agent(cfg.get("leader_agent")):
        if a.goal_file:
            a.goal = Path(a.goal_file).read_text(encoding="utf-8").strip()
        cmd, env = leader_agy_cmd(cfg, repo, pfile, a.continue_last, a.goal)
        os.chdir(repo.root)
        os.environ.update(env)
        if a.goal and a.continue_last:
            deliver_leader(repo, a.goal)
        replace_process(cmd)
        return
    ensure_leader_permissions(repo, cfg)
    cmd = claude_leader_argv(cfg, pfile, cfg["leader_model"], "hx-leader")
    # the leader runs under a known session id, so resuming never picks up another conversation in this repo
    sid_file = repo.dir / "leader_session"
    sid = sid_file.read_text().strip() if sid_file.exists() else ""
    transcript = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo.root)) / f"{sid}.jsonl"
    if a.continue_last and sid and transcript.exists():
        cmd += ["--resume", sid]
    else:
        sid = str(uuid.uuid4())
        sid_file.write_text(sid)
        cmd += ["--session-id", sid]
    cmd += a.claude_args or []
    if a.goal_file:
        a.goal = Path(a.goal_file).read_text(encoding="utf-8").strip()
    if a.goal:
        if WIN:  # sent as the first chat message once Claude is up (see deliver_leader)
            deliver_leader(repo, a.goal)
        else:
            cmd.append(a.goal)
    os.chdir(repo.root)
    replace_process(cmd)


def pane_cmd(repo, args, hc=False):
    """Shell line that runs `hx <args>` in a pane at the repo root (zsh on macOS, PowerShell on Windows).
    hc terminals get the core's environment, which may lack hx on PATH, so they call this script directly."""
    if WIN:
        if hc:
            return (f"Set-Location -LiteralPath '{repo.root}'; "
                    f"& '{sys.executable}' -X utf8 '{Path(__file__).resolve()}' {args}")
        return f"Set-Location -LiteralPath '{repo.root}'; hx {args}"
    return f"cd {shlex.quote(str(repo.root))} && {shlex.quote(str(Path(__file__).resolve()))} {args}"


def ws_label(repo):
    return f"hx · {repo.root.name}"


def find_hx_workspaces(repo):
    """herdr workspaces labelled `hx · <repo>` → [{id, label, panes: {pane label: pane_id}}]."""
    res, _ = herdr("workspace", "list")
    found = []
    for w in (res or {}).get("workspaces", []):
        if w.get("label") != ws_label(repo):
            continue
        pres, _ = herdr("pane", "list", "--workspace", w["workspace_id"])
        panes = {p["label"]: p["pane_id"] for p in (pres or {}).get("panes", []) if p.get("label")}
        found.append({"id": w["workspace_id"], "panes": panes})
    return found


def legacy_cmux_close(sess, repo):
    """Sessions written before the move to herdr point at a cmux workspace. Close it only if it is still
    this repo's hx workspace (short cmux refs get reused)."""
    if sess.get("mux") in ("herdr", "hc") or not sess.get("workspace"):
        return False
    if shutil.which("cmux"):
        env = dict(os.environ, CMUX_QUIET="1")
        r = run(["cmux", "tree", "--workspace", sess["workspace"]], check=False, env=env)
        if r.returncode == 0 and f'"hx · {repo.root.name}"' in (r.stdout or ""):
            run(["cmux", "close-workspace", "--workspace", sess["workspace"]], check=False, env=env)
    return True


def attach_hint(cfg, kind="herdr"):
    if kind == "hc":
        print(f"  open the herdr app: space {C['B']}hx · <repo>{C['0']} (leader + one tab per running task)")
        return
    if os.environ.get("HERDR_ENV") == "1":
        return
    s = os.environ.get("HERDR_SESSION") or cfg.get("herdr_session")
    print(f"  attach: {C['B']}herdr{(' --session ' + s) if s else ''}{C['0']}  (detach with ctrl+b then d)")


def choose_mux(cfg, repo, forced=None):
    """Backend for this start: --mux / config "mux", or (auto) the one the repo's live session uses, else hc if
    the app is running, else herdr."""
    want = forced or cfg.get("mux") or "auto"
    if want in ("herdr", "hc"):
        return want
    old = read_json(repo.session, {}).get("mux")
    if old == "hc" and hc_available():
        return "hc"
    if old == "herdr" and herdr_up():
        return "herdr"
    return "hc" if hc_available() else "herdr"


def leader_running(pane, agent=None):
    """Some leader agent runs in the pane; with agent ("agy" | "claude"): that one (see leader_effective)."""
    if agent:
        return leader_agent_in_pane(pane) == agent
    if is_hc(pane):
        return hc_is_claude(pane)
    # Windows: ...\npm\claude.CMD; a Gemini leader (leader_agent agy) runs as agy / antigravity
    return bool(re.search(r"(^|[\\/\s])(claude|agy|antigravity|gemini)\b", pane_procs(pane), re.M | re.I))


def reattach(a, cfg, repo, found, kind="herdr"):
    """Reuse the existing hx workspace (herdr keeps it while its server runs): restart only what is missing."""
    sess = read_json(repo.session, {})
    ws = next((w for w in found if w["id"] == sess.get("workspace")), found[0])
    if len(found) > 1:
        others = ", ".join(w["id"] for w in found if w is not ws)
        print(f"{C['y']}warning: more than one '{ws_label(repo)}' workspace ({others} too) — using {ws['id']}; "
              f"close the others{C['0']}")
    new = {"mux": kind, "workspace": ws["id"], "leader_pane": None, "repo": str(repo.root),
           "slots": a.workers or sess.get("slots") or cfg["workers"]}
    actions = []
    eff = leader_effective(cfg, repo)  # which leader the mode (.hx/leader_mode.json) asks for
    if eff["mode"] == "fallback":
        actions.append(f"leader mode: fallback ({eff['agent']} · {eff['model']} on {eff['account']}) — `hx leader-mode`")
    if kind == "hc" and "leader" not in ws["panes"] and not a.no_leader:
        # the leader terminal is gone (its tab closed) but the space survives: open a new one
        addr, err = hc_spawn(repo, ws["id"], "leader", repo.root, "leader")
        if addr:
            hc_rename_tab(addr, "leader")
            ws["panes"]["leader"] = addr
        else:
            actions.append(f"leader: could not start a terminal ({err[:120]})")
    for title, pane in sorted(ws["panes"].items()):
        if title == "leader":
            new["leader_pane"] = pane
            if a.no_leader:
                actions.append("leader: skipped (--no-leader)")
            elif leader_running(pane) and (leader_agent_in_pane(pane) or eff["agent"]) != eff["agent"]:
                # the pane runs the other mode's leader (e.g. the dispatcher was down at the switch)
                if a.goal:
                    deliver_leader(repo, a.goal)
                ok = restart_leader(repo, pane)
                actions.append(f"leader: {'switched' if ok else 'could not switch'} to the {eff['mode']} leader "
                               f"({eff['agent']} · {eff['model']})")
            elif leader_running(pane) and getattr(a, "restart_leader", False):
                if a.goal:
                    deliver_leader(repo, a.goal)
                ok = restart_leader(repo, pane)
                actions.append(f"leader: {'restarted' if ok else 'could not restart'} "
                               f"({eff['agent']} · {eff['model']}, resumes its own conversation)")
            elif leader_running(pane):
                if a.goal:
                    deliver_leader(repo, a.goal)
                    actions.append("leader: sent new goal")
                else:
                    actions.append("leader: running")
            else:
                if a.goal:
                    (repo.dir / "goal.txt").write_text(a.goal, encoding="utf-8")
                    start_leader(pane, pane_cmd(repo, "leader --goal-file .hx/goal.txt", hc=is_hc(pane)))
                    actions.append("leader: restarted with goal")
                else:
                    start_leader(pane, pane_cmd(repo, "leader --continue-last", hc=is_hc(pane)))
                    actions.append("leader: restarted (resumes its own conversation)")
        elif re.fullmatch(r"w\d+", title):
            # worker panes from before tasks moved into sub-workspaces: they would compete with the dispatcher
            herdr("pane", "close", pane)
            actions.append(f"{title}: closed old worker pane (tasks now open as sub-workspaces)")
    write_json(repo.session, new)
    actions.append("dispatcher: " + ("started" if start_dispatcher(repo) else "running"))
    print(f"{C['g']}hx up{C['0']}: reusing {'app space' if kind == 'hc' else 'herdr workspace'} {ws['id']} "
          f"({ws_label(repo)}) · {new['slots']} worker slots")
    for x in actions:
        print(f"  {x}")
    attach_hint(cfg, kind)


def cmd_up(a):
    cfg = load_config()
    ensure_global()
    repo = find_repo(a.repo)
    kind = choose_mux(cfg, repo, getattr(a, "mux", None))
    started = ensure_hc() if kind == "hc" else ensure_herdr_server()
    authed = [n for n in cfg["accounts"] if (acc_dir(n) / "authed").exists()]
    if not authed:
        print(f"{C['y']}warning: no signed-in worker account — run `hx auth add`{C['0']}")
    elif len(authed) < len(cfg["accounts"]):
        print(f"{C['y']}warning: only {', '.join(authed)} signed in{C['0']}")
    if repo.mode == "team":
        ok, why = gh_ok(repo)
        if not ok:
            print(f"{C['y']}warning: team mode needs GitHub ({why}). Use `hx mode solo` for local-only.{C['0']}")
    old = read_json(repo.session, {})
    if old and legacy_cmux_close(old, repo):
        repo.session.unlink()
    n = a.workers or cfg["workers"]
    if old.get("mux") in ("herdr", "hc") and old["mux"] != kind:
        print(f"{C['y']}note: this repo's previous session used {old['mux']}; it stays open there "
              f"(`hx --mux` / config \"mux\" decide where new ones go){C['0']}")
    found = hc_find_workspaces(repo) if kind == "hc" else find_hx_workspaces(repo)
    if found and not a.force:
        return reattach(a, cfg, repo, found, kind)
    if kind == "hc":
        ws, leader = hc_new_workspace(repo)
    else:
        res, err = herdr("workspace", "create", "--cwd", str(repo.root), "--label", ws_label(repo), "--focus")
        if not res:
            die(f"could not create herdr workspace: {err}")
        ws, leader = res["workspace"]["workspace_id"], res["root_pane"]["pane_id"]
        herdr("pane", "rename", leader, "leader")
    sess = {"mux": kind, "workspace": ws, "leader_pane": leader, "repo": str(repo.root), "slots": n}
    write_json(repo.session, sess)  # before the leader starts, so early notifications find it
    if not a.no_leader:
        # with a goal: new leader conversation; without: resume the leader's own conversation if there is one
        goal = " --continue-last"
        if a.goal:
            # long/non-ASCII goals go through a file instead of the command line
            (repo.dir / "goal.txt").write_text(a.goal, encoding="utf-8")
            goal = " --goal-file .hx/goal.txt"
        eff = leader_effective(cfg, repo)
        if eff["mode"] == "fallback":  # `hx leader` starts the leader of the current mode
            print(f"  {C['y']}leader mode fallback: {eff['agent']} · {eff['model']} on {eff['account']}{C['0']}")
        start_leader(leader, pane_cmd(repo, f"leader{goal}", hc=is_hc(leader)))
    # task workspaces of an earlier session point at workspaces that are gone
    if task_ws_path(repo).exists():
        task_ws_path(repo).unlink()
    stop_dispatcher(repo)
    time.sleep(0.5)
    start_dispatcher(repo)
    print(f"{C['g']}hx up{C['0']}: {'app space' if kind == 'hc' else 'herdr workspace'} {ws} ({ws_label(repo)}) "
          f"· leader + {n} worker slots · repo {repo.root}")
    print("  tasks open as " + ("tabs of this space" if kind == "hc" else "sub-workspaces under the leader") + " while they run")
    if started:
        print("  started " + ("herdr-core" if kind == "hc" else "a herdr server") + " in the background")
    attach_hint(cfg, kind)


def cmd_down(a):
    repo = find_repo(a.repo)
    sess = read_json(repo.session, {})
    pid = stop_dispatcher(repo)
    if not sess.get("workspace"):
        if pid:
            print("dispatcher stopped")
            return
        die("no session")
    if sess.get("mux") == "hc":
        hc_close_workspace(repo, sess)
    elif not legacy_cmux_close(sess, repo):
        # --group: the task sub-workspaces close with it; their runs go back to the queue
        herdr("workspace", "close", sess["workspace"], "--group")
    repo.session.unlink()
    if task_ws_path(repo).exists():
        task_ws_path(repo).unlink()
    print("session closed (tasks and worktrees kept; running tasks go back to the queue)")


def cmd_peek(a):
    repo = find_repo(a.repo)
    sess = read_json(repo.session, {})
    name = a.name
    if name == "leader":
        p = sess.get("leader_pane")
    else:
        if re.fullmatch(r"w\d+", name):
            name = slot_state(repo, name).get("task") or ""
            if not name:
                die(f"{a.name} is idle")
        p = live_task_ws(repo, norm_tid(name))[1]
        if not p:
            die(f"{norm_tid(name)} has no open workspace — see `hx log {norm_tid(name)}`")
    if not p:
        die(f"unknown pane {a.name}")
    if is_hc(p):
        print(hc_text("read", "--lines", str(a.lines), p))
        return
    r = herdr_run("pane", "read", p, "--source", "recent-unwrapped", "--lines", str(a.lines))
    print(r.stdout if r else "")


def cmd_machines(a):
    cfg = load_config()
    me = this_machine(cfg)
    for k, m in cfg.get("machines", {}).items():
        tag = f"{C['g']}(this machine){C['0']}" if k == me else f"ssh {m.get('ssh')}"
        print(f"  {k:<6} {m.get('os', ''):<8} {tag:<24} repos: {m.get('repos_root', '~')}")
    if a.push:
        # copy this machine's hx (code, leader prompt, README) to the others; their workers restart on idle
        for k, m in cfg.get("machines", {}).items():
            if k == me:
                continue
            r1 = run(["scp", "-q", "-o", "BatchMode=yes", str(Path(__file__).resolve()), f"{m['ssh']}:.hx/src/hx.py"],
                     check=False)
            r2 = run(["scp", "-q", "-o", "BatchMode=yes", str(LEADER_PROMPT), str(SRC_DIR / "README.md"),
                      f"{m['ssh']}:.hx/"], check=False)
            ok = r1.returncode == 0 and r2.returncode == 0
            print(f"  push → {k}: " + (f"{C['g']}ok{C['0']}" if ok else f"{C['r']}failed{C['0']} {r1.stdout}{r2.stdout}"))
        return
    print("\nrun anything there: hx --on <machine> up \"goal\" | status | down | peek w1 …")
    print("copy this hx to the other machines: hx machines --push")


def cmd_init(a):
    ensure_global()
    repo = find_repo(a.repo)
    print(f"initialized {repo.dir} (git-excluded). global config: {CONFIG_PATH}")


# ───────────────────────────── cli ─────────────────────────────

def this_machine(cfg):
    if cfg.get("machine"):
        return cfg["machine"]
    me = "windows" if WIN else "mac" if MAC else "linux"
    return next((k for k, m in cfg.get("machines", {}).items() if m.get("os") == me), "")


def strip_opts(argv, names):
    """Drop global options (with their value) from argv."""
    out, skip = [], False
    for i, x in enumerate(argv):
        if skip:
            skip = False
            continue
        if x in names:
            skip = True
            continue
        if any(x.startswith(n + "=") for n in names if n.startswith("--")):
            continue
        out.append(x)
    return out


def run_remote(cfg, name, a, argv):
    """Run this hx command on another machine over SSH, in the same-named repo under its repos_root."""
    import base64
    m = cfg.get("machines", {}).get(name)
    if not m:
        die(f"unknown machine '{name}' — known: {', '.join(cfg.get('machines', {}))}")
    win = m.get("os") == "windows"
    args = strip_opts(argv, ("--on",))
    if not a.repo:
        here = Path(os.getcwd()).resolve()
        top = run(["git", "-C", str(here), "rev-parse", "--show-toplevel"], check=False)
        if top.returncode == 0:
            here = Path(top.stdout.strip())
        local_root = None
        mine = cfg.get("machines", {}).get(this_machine(cfg), {})
        if mine.get("repos_root"):
            local_root = Path(mine["repos_root"]).expanduser().resolve()
        try:
            rel = here.relative_to(local_root).parts if local_root else (here.name,)
        except ValueError:
            rel = (here.name,)
        root = m.get("repos_root") or "~"
        remote_repo = str((PureWindowsPath(root) if win else PurePosixPath(root)).joinpath(*rel))
        args = ["-C", remote_repo, *args]
    # base64 keeps quotes, spaces and Korean intact through ssh + cmd.exe / sh
    blob = base64.b64encode(json.dumps(args, ensure_ascii=False).encode()).decode()
    if win:
        remote = f"hx --argv64 {blob}"
    else:
        remote = f'PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH" hx --argv64 {blob}'
    ssh = ["ssh"] + (["-t"] if sys.stdin.isatty() and sys.stdout.isatty() else []) + [m["ssh"], remote]
    rc = subprocess.call(ssh)
    if rc == 0 and a.cmd == "up":
        print(f"  view from here: {C['B']}herdr --remote {m['ssh']}{C['0']}")
    sys.exit(rc)


def main():
    if WIN and not sys.flags.utf8_mode:  # git/agy/herdr talk UTF-8; the console code page may not
        sys.exit(subprocess.call([sys.executable, "-X", "utf8", os.path.abspath(__file__), *sys.argv[1:]]))
    if WIN:
        os.system("")  # enable ANSI colours in the classic console
    if len(sys.argv) == 3 and sys.argv[1] == "--argv64":
        import base64
        sys.argv = [sys.argv[0], *json.loads(base64.b64decode(sys.argv[2]).decode())]
    ap = argparse.ArgumentParser(prog="hx", description="leader/worker agent harness on herdr")
    ap.add_argument("-C", "--repo", help="repository path (default: cwd)")
    ap.add_argument("--on", metavar="MACHINE", help="run the command on another machine (config: machines)")
    sp = ap.add_subparsers(dest="cmd", metavar="command")

    def add(name, fn, help_, aliases=()):
        p = sp.add_parser(name, help=help_, aliases=list(aliases))
        p.set_defaults(fn=fn)
        return p

    p = add("auth", cmd_auth, "worker accounts: add | status | login | test | logout | remove | renumber")
    p.add_argument("action", choices=["add", "status", "login", "test", "logout", "remove", "renumber", "plan"])
    p.add_argument("name", nargs="?", help="account (acc1 …); `add` picks the next free one")
    p.add_argument("value", nargs="?", help="`plan`: plan name for the account (config: plans), 'none' to clear")
    p.add_argument("--provider", help="`add`: " + " | ".join(x["id"] for x in PROVIDERS))
    p.add_argument("--via", help="`add`: CLI to run it with when several can (" + " | ".join(AGENTS) + ")")
    p.add_argument("--pi-provider", help="`add --provider api-key`: pi provider id (google, deepseek, …)")
    p.add_argument("--kind", help=argparse.SUPPRESS)
    p.add_argument("--label", help="note, e.g. the email of this account")
    p.add_argument("--plan", help="`add`: plan of the account (config: plans)")
    p.add_argument("--tiers", help="`add`: tiers to use the new agent in, e.g. hard,normal ('' = none)")
    p.add_argument("--model", help="model for `auth test`")

    p = add("accounts", lambda a: cmd_accounts(a), "account usage / balancing stats")
    p.add_argument("--json", action="store_true", help="machine-readable (used by the herdr Usage tab)")
    p.add_argument("--fresh", action="store_true", help="with --json: don't use the 60s usage cache")
    p = add("models", cmd_models, "show tier → model priority")
    p.add_argument("--refresh", action="store_true", help="re-read the model list from agy now")
    add("agy-models", cmd_agy_models, "list models available in Antigravity")
    add("init", cmd_init, "set up .hx in the current repo")
    p = add("machines", cmd_machines, "machines reachable with --on")
    p.add_argument("--push", action="store_true", help="copy hx code + leader prompt to the other machines")

    p = add("up", cmd_up, "open the leader in herdr + start the task dispatcher  (hx up \"goal\")")
    p.add_argument("goal", nargs="?", help="initial goal for the leader to run autonomously")
    p.add_argument("--workers", type=int, help="worker slots (parallel tasks) for this session")
    p.add_argument("--no-leader", action="store_true")
    p.add_argument("--restart-leader", action="store_true",
                   help="stop a running leader and start it again on its own conversation (picks up a new model or "
                        "config; its in-flight turn is lost)")
    p.add_argument("--force", action="store_true", help="always open a new workspace")
    p.add_argument("--mux", choices=["herdr", "hc"], help="terminal backend for this start (default: config \"mux\")")
    add("down", cmd_down, "close the leader + task workspaces, stop the dispatcher")
    p = add("peek", cmd_peek, "print a screen: leader | T-005 | w1 (its current task)")
    p.add_argument("name")
    p.add_argument("--lines", type=int, default=40)

    p = add("leader", cmd_leader, "run the leader here (the agent of the current leader mode)")
    p.add_argument("--goal")
    p.add_argument("--goal-file")
    p.add_argument("--continue-last", action="store_true", help="resume the previous leader conversation")
    p.add_argument("--mode", choices=["primary", "fallback", "auto"],
                   help="only set the leader mode (primary/fallback stick until auto); the dispatcher restarts the "
                        "leader to match")
    p.add_argument("claude_args", nargs=argparse.REMAINDER)
    p = add("leader-mode", cmd_leader_mode, "show the leader mode (Gemini leader or its Claude fallback)")
    p.add_argument("--json", action="store_true")
    p = add("worker", cmd_worker, "headless worker loop in this terminal (instead of the dispatcher)")
    p.add_argument("name")
    add("dispatch", cmd_dispatch, "task dispatcher (hx up starts it in the background)")
    p = add("run", cmd_run, "run one claimed task (the dispatcher starts this in the task's workspace)")
    p.add_argument("id")
    p.add_argument("--slot", required=True)

    p = add("epic", cmd_epic, "long-term plan issues: new|ls|show")
    p.add_argument("action", choices=["new", "ls", "show"])
    p.add_argument("title", nargs="?")
    p.add_argument("-s", "--spec", help="plan text")
    p.add_argument("-f", "--spec-file", help="plan from file ('-' = stdin)")

    p = add("new", cmd_new, "create a task (+ GitHub sub-issue)", aliases=["task"])
    p.add_argument("title", nargs="?")
    p.add_argument("-e", "--epic", type=int, help="parent epic issue number")
    p.add_argument("-i", "--issue", type=int, help="use an existing GitHub issue as the task")
    p.add_argument("--backlog", action="store_true", help="create but don't start (hx start later)")
    p.add_argument("--no-issue", action="store_true", help="don't create a GitHub issue")
    p.add_argument("-t", "--tier", default="normal", help="hard | normal | easy | research (any tier in config)")
    p.add_argument("-m", "--model", help="explicit model, overrides the tier (agy ID or <agent>:<model>)")
    p.add_argument("-w", "--worker", help="pin to a worker (w1..)")
    p.add_argument("-s", "--spec", help="task description text")
    p.add_argument("-f", "--spec-file", help="read description from file ('-' = stdin)")
    p.add_argument("-a", "--after", nargs="+", help="depends on tasks (must be merged first)")
    p.add_argument("-b", "--base", help="base branch (default: current)")
    p.add_argument("-p", "--priority", type=int, default=0)

    p = add("start", cmd_start, "move backlog tasks to the queue")
    p.add_argument("ids", nargs="+")
    p = add("mode", cmd_mode, "show/set approve mode: team (PR) | solo (direct merge)")
    p.add_argument("value", nargs="?", choices=["team", "solo"])
    add("sync", cmd_sync, "check GitHub for merged PRs now")

    p = add("ls", cmd_ls, "list tasks", aliases=["list"])
    p.add_argument("--all", action="store_true")
    p = add("show", cmd_show, "task details + latest worker report")
    p.add_argument("id")
    p.add_argument("--all", action="store_true", help="show every attempt's report")
    p.add_argument("--lines", type=int, default=60)
    p = add("diff", cmd_diff, "git diff of a task branch vs base")
    p.add_argument("id")
    p.add_argument("--stat", action="store_true")
    p = add("log", cmd_log, "raw worker log for a task")
    p.add_argument("id")
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("-n", "--lines", type=int, default=120)
    p = add("approve", cmd_approve, "team: open PR · solo: merge into base", aliases=["merge"])
    p.add_argument("id")
    p.add_argument("-m", "--message")
    p.add_argument("--keep", action="store_true", help="keep worktree/branch")
    p.add_argument("--no-push", action="store_true", help="skip auto_push for this merge")
    p.add_argument("--no-merge", action="store_true", help="team: only open the PR even if auto_merge is on")
    p.add_argument("--partial", action="store_true",
                   help="the task only covers part of its issue: write 'Part of #N', keep the issue open")
    p.add_argument("--force", action="store_true")
    p = add("reject", cmd_reject, "send a task back with feedback")
    p.add_argument("id")
    p.add_argument("feedback", nargs="?")
    p.add_argument("--file")
    p.add_argument("-t", "--tier", help="escalate/de-escalate tier for the revision")
    p.add_argument("-m", "--model", help="use this model for the revision")
    p.add_argument("-w", "--worker")
    p.add_argument("--force", action="store_true")
    p = add("retry", cmd_retry, "re-queue a failed task")
    p.add_argument("id")
    p.add_argument("-t", "--tier")
    p.add_argument("-m", "--model")
    p = add("cancel", cmd_cancel, "cancel a task (kills it if running)")
    p.add_argument("id")
    p.add_argument("--clean", action="store_true", help="also delete worktree + branch")
    p = add("wait", cmd_wait, "block until tasks finish (leader uses this)")
    p.add_argument("ids", nargs="*")
    p.add_argument("--any", action="store_true", help="return when any one is done / any review is ready")
    p.add_argument("--timeout", type=int, default=0, help="seconds")
    p = add("gc", cmd_gc, "delete build caches / finished worktrees in .hx/wt (the dispatcher does it every 10m)")
    p.add_argument("--dry-run", action="store_true", help="only list what would be removed, with sizes")
    add("status", cmd_status, "workers, tasks and accounts overview", aliases=["st"])

    argv = sys.argv[1:]
    a = ap.parse_args()
    if not getattr(a, "fn", None):
        ap.print_help()
        return
    if a.on:
        cfg = load_config()
        if a.on != this_machine(cfg):
            return run_remote(cfg, a.on, a, argv)
    a.fn(a)


if __name__ == "__main__":
    main()
