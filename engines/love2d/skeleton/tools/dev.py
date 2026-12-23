#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# dev.py  (LÖVE edition)
# Purpose : The ONE command wrapper for this project. Same subcommands on every engine in the Claude Code Game Kit,
#           so humans and Claude never guess flags.
# Usage   : python tools/dev.py <command> [options]      (add -h for help)
#             check    compile every .lua file with LÖVE's LuaJIT (tools/lovecheck), without running it, and
#                      the kit's shader recipes with LÖVE (tools/shadercheck, an off-screen window; --no-shaders)
#             test     run the unit tests in tests/ inside LÖVE (tests/runner.lua), no window
#             smoke    boot the game for N frames in a small off-screen window, fail on errors; --headless runs
#                      without a window; --screenshot FILE / --record DIR capture it; --compare BASELINE diffs;
#                      --drive SCENARIO runs a scripted path through the menus (menus, crash, pseudo,
#                      pseudo-plant, bug, display, show:<screen>) with --data-dir DIR and --locale LANG; without
#                      --data-dir the game's files go to a fresh build/smoke-data/, never the real save folder;
#                      --shaders also draws every kit shader recipe and compares it with its golden image
#             run      launch the game window
#             build    package build/<game>.love, and on Windows a fused build/windows/<game>.exe with LÖVE's DLLs
#             clean    remove build output (--yes is accepted; LÖVE clean never asks)
#             doctor   verify the local environment
#             ship     put the game online (tools/cloud/ship.py): ship --target aws|azure|gcp|linode|do
#                      --kind static|container --plan, then --apply / --destroy; or upload to itch.io:
#                      ship --target itch --project user/game --dry-run, then without it; or to Steam with
#                      steamcmd: ship --target steam --app ID --depot ID --site DIR --dry-run; ship -h for all
# Env     : LOVE_BIN   path to love.exe or lovec.exe (else lovec / love on PATH). On Windows the console build
#                      lovec.exe next to it is used for check, test and smoke (love.exe prints nothing).
# Exit    : 0 ok, 1 task failed, 2 environment/usage problem
# Notes   : Run against LÖVE 11.5 on Windows (2026-11-01). LÖVE's own error screen waits for a key even without a
#           window, so conf.lua replaces it with one that exits 1 in automated runs; every run here also has a
#           timeout. Game options after `--` go to the game (KIT.rest in conf.lua). Python 3.8+, standard library.
#
# Pseudocode:
#   parse args -> locate lovec -> build the command -> run with a timeout, stream or capture output
#   -> demand proof (BOOT_OK + SMOKE_DONE, the TESTS line, CHECK_DONE) and scan for error lines -> 0/1/2
# Authored: Written with Claude (Opus 5.5, claude-opus-5-5)
# Updated : 2026-11-02 with Claude (Opus 5.5, claude-opus-5-5): on Windows a command with a timeout runs in a
#           job object (WinJob), so a timeout also ends a grandchild whose parent already exited
# Updated : 2026-11-02 with Claude (Opus 5.5, claude-opus-5-5): on Linux and macOS, killing an untimed command
#           (Ctrl+C) also kills what it started, found through ps (it shares our process group)
# Updated : 2026-11-02 with Claude (Opus 5.5, claude-opus-5-5): smoke without --data-dir uses a fresh
#           build/smoke-data/, never the real save folder
# Updated : 2026-11-03 with Claude (Opus 5.5, claude-opus-5-5): smoke says the checker cannot read conf.lua /
#           main.lua instead of "does not compile" (lovecheck now opens non-ASCII paths on Windows)
# Updated : 2026-11-06 with Claude (Opus 5.5, claude-opus-5-5): the kit's shader recipes (shaders/kit): `check`
#           compiles them, `smoke --shaders` draws and compares them, `build` packages them
# Updated : 2026-11-11 with Claude (Opus 5.5, claude-opus-5-5): smoke reports the run's FRAME_TIMES line (mean,
#           p95, p99, worst) and fails a p95 over --frame-budget MS, or over the "Smoke frame time" row of
#           docs/ARCHITECTURE.md; a run that measured nothing says so (#90)
# Updated : 2026-11-13 with Claude (Opus 5.5, claude-opus-5-5): smoke --drive show:credits (#284)
# Updated : 2026-11-13 with Claude (Opus 5.5, claude-opus-5-5): `ship --target itch` uploads to itch.io with
#           butler (tools/cloud/ship.py, #86); the engine's web build is its default --site, like a static site
# Updated : 2026-11-13 with Claude (Opus 5.5, claude-opus-5-5): smoke --drive display and show:apply|confirm,
#           the Display tab's Apply and its keep-or-revert confirm; DRIVE_DISPLAY lines (#308)
# Updated : 2026-11-17 with Claude (Opus 5.5, claude-opus-5-5): ship's help names --target steam (SteamPipe, #86)
# Updated : 2026-11-17 with Claude (Opus 5.5, claude-opus-5-5): smoke -h names show:content (the Blood and Clean
#           language rows, #171, #207)
# ---------------------------------------------------------------------------
import argparse
import base64
import os
import re
import shutil
import signal
import subprocess
import sys
import traceback
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# ---- Tunables / constants -----------------------------------------------------
SMOKE_FRAMES = 120                       # frames to run in `smoke`
BOOT_MARKER = "BOOT_OK"                  # printed by main.lua through the Log module
SMOKE_DONE = "SMOKE_DONE"                # printed by main.lua when the frame count is reached
ERROR_PATTERNS = [r"^\[ERROR\]", r"^\[error\]", r"^Error: ", r"^Error\b.*\.lua:\d+"]
SKIP_DIRS = {".git", "build", "captures", "node_modules", ".claude"}   # top-level only: src/game/build/ is code
CHECKER = "tools/lovecheck"              # a separate LÖVE program: a broken conf.lua cannot stop it
CHECK_BATCH = 150                        # files per launch (Windows command line limit)
SHADER_DIR = "shaders/kit"               # the kit's shader recipes, generated by tools/shaders/shader_gen.py
SHADER_CHECKER = "tools/shadercheck"     # compiles and draws them (LÖVE needs a window for shaders)
SHADER_OUT = "build/shader_check"        # smoke --shaders pictures, compared by tools/shaders/shader_ref.py
SHADER_TIMEOUT_S = 120
SMOKE_TIMEOUT_S = 90
SMOKE_DATA = "build/smoke-data"          # the game's data folder in a smoke run without --data-dir (wiped each run)
BUILD_OUTPUT = "build/windows"           # the fused Windows build; smoke refuses a --data-dir inside it (#263)
SMOKE_MIN_FPS = 30                       # --frames adds frames/30 s to the limit
SMOKE_UNMEASURED = "main.lua printed no FRAME_TIMES line (a main.lua from before kit 0.15 does not measure)"
TEST_TIMEOUT_S = 600
CHECK_TIMEOUT_S = 120
KILL_TIMEOUT_S = 10
MIN_LOVE = (11, 4)                       # 11.4 and 11.5 tested by the community; the kit ran 11.5
TESTED_MAJOR = 11                        # LÖVE 12 changes APIs (verify before moving)
NO_EXEC = (126, 127)
# build: what goes into the .love (everything else stays out: tools, tests, docs, sources, captures)
LOVE_INCLUDE = ["main.lua", "conf.lua", "src", "assets", "data", "lib", "shaders", "CREDITS.md"]
LOVE_EXCLUDE_PATHS = ["data/golden", "data/shaders"]   # test data (goldens, shader check inputs); from the root
WINDOWS_RUNTIME = ["love.dll", "lua51.dll", "mpg123.dll", "msvcp120.dll", "msvcr120.dll", "OpenAL32.dll",
                   "SDL2.dll", "license.txt"]
GAME_SLUG = "{{GAME_SLUG}}"

SHIP_SITE = None   # the web build `ship --kind static` publishes unless --site is given (None: none)
DEBUG = False


def dbg(msg):
    """Verbose output, only with --debug."""
    if DEBUG:
        print(f"[debug] {msg}")


def find_love(cli_path=None, console=True):
    """Locate LÖVE. Order: --love flag, LOVE_BIN, PATH. console=True prefers lovec.exe (prints to the pipe)."""
    found = None
    for c in (cli_path, os.environ.get("LOVE_BIN")):
        if not c:
            continue
        p = Path(c)
        if p.is_dir():
            print(f"[warn] {c!r} is a folder: point at love.exe / lovec.exe (or the love binary) inside it",
                  file=sys.stderr)
            continue
        hit = shutil.which(c) or (str(p) if p.is_file() else None)
        if hit:
            found = Path(hit)
            break
        print(f"[warn] {c!r} was not found", file=sys.stderr)
    if found is None:
        for name in (("lovec", "love") if console else ("love", "lovec")):
            hit = shutil.which(name)
            if hit:
                found = Path(hit)
                break
    if found is None:
        return None
    if sys.platform == "win32":
        want = "lovec.exe" if console else "love.exe"
        sibling = found.with_name(want)
        if sibling.is_file():
            return str(sibling)
    return str(found)


NEW_SESSION = sys.platform != "win32"


class WinJob:
    """Windows: a job object holding proc and every process it starts from then on, so kill_tree can end a
    grandchild whose parent already exited (taskkill /T only finds children through living parents). Made for
    commands with a timeout, like the process group on Linux and macOS; elsewhere, or when a call fails, it does
    nothing. A process proc starts before it joins the job (its first moments) stays outside: taskkill /T covers it."""
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_TERMINATE = 0x0001

    def __init__(self, proc, timeout):
        self.handle = None
        if sys.platform != "win32" or timeout is None:
            return
        try:
            k32 = kernel32()
            job = k32.CreateJobObjectW(None, None)
            child = k32.OpenProcess(self.PROCESS_SET_QUOTA | self.PROCESS_TERMINATE, False, proc.pid) if job else None
            if child and k32.AssignProcessToJobObject(job, child):
                self.handle = job
            elif job:
                dbg(f"job object: could not add pid {proc.pid}")
                k32.CloseHandle(job)
            if child:
                k32.CloseHandle(child)
        except (OSError, AttributeError, ImportError) as exc:
            dbg(f"job object: {exc}")

    def kill(self):
        """End every process in the job, then close it."""
        if self.handle:
            kernel32().TerminateJobObject(self.handle, 1)
        self.close()

    def close(self):
        """Let go of the job; its processes keep running (a normal exit changes nothing)."""
        if self.handle:
            kernel32().CloseHandle(self.handle)
            self.handle = None


def kernel32():
    """kernel32 with the job object calls typed (Windows only)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k32


def kill_tree(proc, job=None):
    """Kill proc and everything it started (a hung LÖVE window must not survive the timeout)."""
    if job is not None:
        job.kill()                         # Windows: the whole job, also orphaned grandchildren
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                           timeout=KILL_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as exc:
            dbg(f"taskkill: {exc}")
    else:
        try:
            if os.getpgid(proc.pid) == proc.pid:
                os.killpg(proc.pid, signal.SIGKILL)   # proc leads its group (start_new_session)
            else:
                # An untimed command shares our group (so a terminal's Ctrl+C reaches it as before): kill what it
                # started one by one, found through the parent ids ps lists, or a build server outlives us
                for pid in descendants(proc.pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass                  # it ended on its own meanwhile
        except OSError as exc:
            dbg(f"killpg: {exc}")
    try:
        proc.kill()
    except OSError:
        pass


def ps_pairs():
    """(pid, parent pid) of every process, from ps (Linux and macOS). Empty when ps cannot run."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid="], stdin=subprocess.DEVNULL,
                             capture_output=True, encoding="utf-8", errors="replace", timeout=KILL_TIMEOUT_S).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        dbg(f"ps: {exc}")
        return []
    pairs = []
    for line in out.splitlines():
        cols = line.split()
        if len(cols) == 2 and cols[0].isdigit() and cols[1].isdigit():
            pairs.append((int(cols[0]), int(cols[1])))
    return pairs


def descendants(root):
    """Every process below root (children, grandchildren, ...), parents before their children."""
    children = {}
    for pid, ppid in ps_pairs():
        children.setdefault(ppid, []).append(pid)
    found, todo = [], list(children.get(root, []))
    while todo:
        pid = todo.pop(0)
        if pid != root and pid not in found:
            found.append(pid)
            todo.extend(children.get(pid, []))
    return found


def run(cmd, capture=True, echo="fail", timeout=None):
    """Run a command in the project root. Returns (returncode, combined_output).
    124 = timed out (the output so far is returned and its tail printed), 126 = not executable, 127 = not found."""
    dbg("run: " + " ".join(str(c) for c in cmd))
    sys.stdout.flush()
    try:
        proc = subprocess.Popen([str(c) for c in cmd], cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                                stdin=subprocess.DEVNULL if capture else None,
                                stdout=subprocess.PIPE if capture else None,
                                stderr=subprocess.STDOUT if capture else None,
                                start_new_session=NEW_SESSION and timeout is not None)
    except FileNotFoundError as exc:
        print(f"[error] cannot execute {cmd[0]}: {exc}", file=sys.stderr)
        return 127, ""
    except OSError as exc:
        print(f"[error] cannot execute {cmd[0]}: {exc.strerror or exc}", file=sys.stderr)
        return 126, ""
    job = WinJob(proc, timeout)
    try:
        out, _ = proc.communicate(timeout=timeout)
        job.close()                        # a normal exit: anything it left running keeps running
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        kill_tree(proc, job)
        try:
            out, _ = proc.communicate(timeout=KILL_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            out = ""
        print("\n".join((out or "").splitlines()[-20:]))
        if isinstance(exc, KeyboardInterrupt):
            raise
        print(f"[FAIL] no exit after {timeout} s (an error screen waiting for a key? conf.lua must keep its "
              "love.errorhandler)")
        return 124, out or ""
    out = out or ""
    if capture and (DEBUG or echo == "always" or (echo == "fail" and proc.returncode != 0)):
        print(out)
    return proc.returncode, out


def scan_errors(output):
    return [l for l in output.splitlines() if any(re.search(p, l) for p in ERROR_PATTERNS)]


def top_level_skipped(path):
    """True when path (under ROOT) sits in one of SKIP_DIRS at the project root. Only the first part counts, so a
    game folder such as src/game/build/ is still checked."""
    return path.relative_to(ROOT).parts[0] in SKIP_DIRS


def love_excluded(path):
    """True when path (under ROOT) is LOVE_EXCLUDE_PATHS or inside one, matched from the project root."""
    rel = path.relative_to(ROOT).as_posix()
    return any(rel == ex or rel.startswith(ex + "/") for ex in LOVE_EXCLUDE_PATHS)


def lua_files(paths=None):
    if paths:
        return [Path(p).resolve() for p in paths]
    return sorted(p for p in ROOT.rglob("*.lua") if not top_level_skipped(p))


def compile_check(love, files):
    """(failed paths, ok?, unreadable count) for files, through tools/lovecheck. ok is False when the checker itself
    broke."""
    failed, unreadable = [], 0
    for i in range(0, len(files), CHECK_BATCH):
        batch = files[i:i + CHECK_BATCH]
        rc, out = run([love, ROOT / CHECKER] + [str(f) for f in batch], echo="never", timeout=CHECK_TIMEOUT_S)
        if rc in NO_EXEC:
            return failed, None, unreadable
        if "CHECK_DONE" not in out:
            print(out)
            print(f"[FAIL] the checker did not finish (exit {rc}). Is {CHECKER}/ present?")
            return failed, False, unreadable
        for line in out.splitlines():
            if line.startswith("CHECK_FAIL "):
                print("  " + line[len("CHECK_FAIL "):])
                failed.append(line.split(" ", 2)[1])
                unreadable += line.endswith(" cannot read the file")
    return failed, True, unreadable


# ---- Commands -----------------------------------------------------------------
def cmd_check(args, love):
    files = lua_files(args.files)
    if not files:
        print("[warn] no .lua files found")
        return 0
    failed, ok, _ = compile_check(love, files)
    if ok is None:
        return 2
    if ok is False:
        return 1
    print(f"[{'FAIL' if failed else ' OK '}] checked {len(files)} file(s), {len(failed)} failed")
    rc = 1 if failed else 0
    if not args.files and not getattr(args, "no_shaders", False) and (ROOT / SHADER_DIR).is_dir():
        rc = max(rc, shader_pass(love, False))
    return rc


def shader_pass(love, draw):
    """The shader files current with their recipes, every recipe compiles in LÖVE, and with draw each picture
    matches its golden image (tools/shaders/shader_ref.py). Returns 0, 1 or 2."""
    rc, out = run([sys.executable, ROOT / "tools" / "shaders" / "shader_gen.py", "--check"], echo="never",
                  timeout=60)
    if rc != 0:
        print(out.rstrip())
        if rc == 2:                       # the recipes themselves cannot be read: not a stale file
            print("[error] tools/shaders/shader_gen.py could not read the recipes (see above)")
            return 2
        print("[FAIL] the shader files do not match their recipes: python tools/shaders/shader_gen.py")
        return 1
    cmd = [love, ROOT / SHADER_CHECKER, ROOT.as_posix()] + (["--render"] if draw else [])
    rc, out = run(cmd, echo="never", timeout=SHADER_TIMEOUT_S)
    if rc in NO_EXEC:
        return 2
    done = re.search(r"^SHADER_CHECK_DONE (\d+) (\d+)", out, re.M)
    for line in out.splitlines():
        if line.startswith("SHADER_FAIL "):
            print("[FAIL] shader " + line[len("SHADER_FAIL "):])
    if not done:
        print(out.rstrip()[-2000:])
        print(f"[FAIL] the shader checker did not finish (exit {rc}). Is {SHADER_CHECKER}/ present?")
        return 2 if rc == 2 else 1
    if rc != 0 or done.group(2) != "0":
        return 1
    if not draw:
        print(f"[ OK ] {done.group(1)} shader recipe(s) compile")
        return 0
    out_dir = ROOT / SHADER_OUT
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    for m in re.finditer(r"^SHADER_PNG (\w+) (\S+)", out, re.M):
        (out_dir / f"{m.group(1)}.png").write_bytes(base64.b64decode(m.group(2)))
    rc, out = run([sys.executable, ROOT / "tools" / "shaders" / "shader_ref.py", "compare", out_dir], echo="never",
                  timeout=SHADER_TIMEOUT_S)
    print(out.rstrip())
    if rc:
        print("[FAIL] a shader recipe differs from its golden image (see the lines above)" if rc == 1 else
              "[error] shader_ref.py compare could not run")
    return rc


def cmd_test(args, love):
    if not (ROOT / "tests" / "runner.lua").is_file():
        print("[error] tests/runner.lua is missing (restore it from a fresh scaffold)", file=sys.stderr)
        return 2
    cmd = [love, ".", "--test"] + (["--filter", args.filter] if args.filter else [])
    rc, out = run(cmd, echo="always", timeout=TEST_TIMEOUT_S)
    if rc in NO_EXEC:
        return 2
    m = re.search(r"^TESTS (\d+) passed (\d+) failed (\d+) files (\d+)", out, re.M)
    if not m:
        print(f"[FAIL] the test run printed no summary (exit {rc}); see the output above")
        return 1
    run_n, passed, failed, files = (int(g) for g in m.groups())
    if failed:
        print(f"[FAIL] {failed} test(s) failed of {run_n}")
        return 1
    if run_n == 0:
        print(f"[FAIL] no tests ran ({files} file(s)" + (f", filter {args.filter!r})" if args.filter else ")"))
        return 2
    if rc != 0:                                      # a timeout (124) or a crash after the summary is not a pass
        print(f"[FAIL] the summary says {passed} passed, but LÖVE exited {rc}" +
              (" (timed out)" if rc == 124 else "") + "; see the output above")
        return 1
    print(f"[ OK ] {passed} test(s) passed in {files} file(s)")
    return 0


def cmd_smoke(args, love):
    if data_dir_in_build(getattr(args, "data_dir", "")):
        return 2
    if data_dir_in_pack(getattr(args, "data_dir", "")):   # #271: a folder the .love packs
        return 2
    # a syntax error in conf.lua happens before any handler exists: catch it here, fast and clearly
    boot = [p for p in (ROOT / "conf.lua", ROOT / "main.lua") if p.is_file()]
    failed, ok, unreadable = compile_check(love, boot)
    if ok is None:
        return 2
    if unreadable:
        print("[FAIL] the checker cannot read conf.lua / main.lua (see above)")
        return 1
    if failed or ok is False:
        print("[FAIL] the game does not compile (python tools/dev.py check)")
        return 1
    frames = args.frames
    cmd = [love, ".", "--smoke", str(frames)]
    if args.headless:
        if args.screenshot or args.record or getattr(args, "shaders", False):
            print("[error] --headless has no window to capture or draw shaders in; drop --screenshot / --record / "
                  "--shaders", file=sys.stderr)
            return 2
        cmd.append("--headless")
    shot = (ROOT / args.screenshot).resolve() if args.screenshot else None
    rec = (ROOT / args.record).resolve() if args.record else None
    if shot:
        shot.parent.mkdir(parents=True, exist_ok=True)
        if shot.is_file():
            shot.unlink()                   # #251: a picture from an earlier run must not pass for this one
        cmd += ["--shot", shot.as_posix()]
    if rec:
        rec.mkdir(parents=True, exist_ok=True)
        for old in rec.glob("f*.png"):
            if re.fullmatch(r"f\d{5}\.png", old.name):   # only the game's own frame names
                old.unlink()
        cmd += ["--record", rec.as_posix(), "--every-ms", str(args.record_every)]
    for flag, value in (("--drive", args.drive), ("--locale", args.locale)):
        if value:
            cmd += [flag, value]
    try:
        data = smoke_data_dir(args)
    except OSError as e:
        print(f"[error] {e}", file=sys.stderr)
        return 2
    dbg(f"data folder {data}")
    cmd += ["--data-dir", data.as_posix()]
    if args.debug:
        cmd.append("--debug")
    cmd += args.game_args
    rc, out = run(cmd, echo="never", timeout=SMOKE_TIMEOUT_S + frames // SMOKE_MIN_FPS)
    if rc in NO_EXEC:
        return 2
    if DEBUG:
        print(out)                                   # the whole run (tools/seed_sweep.py reads the game's own lines)
    for line in out.splitlines():                    # the proof lines the shell scenarios print
        if line.startswith(("SETTINGS_WRITTEN", "CRASH_WRITTEN", "PSEUDO_", "DRIVE_", "ACCESS_")):
            print(line)
    errors = scan_errors(out)
    booted, done = BOOT_MARKER in out, SMOKE_DONE in out or "DRIVE_DONE" in out
    if rc != 0 or errors or not booted or not done:
        if errors:
            print("[FAIL] errors during the run:\n  " + "\n  ".join(errors[:10]))
        crash = re.search(r"^CRASH_WRITTEN (.+)$", out, re.M)
        if not booted:
            print(f"[FAIL] marker {BOOT_MARKER!r} not seen (did love.load run?)")
        elif crash:
            print(f"[FAIL] the game crashed; crash report: {crash.group(1).strip()}")
        elif not done:
            print(f"[FAIL] the drive {args.drive!r} did not finish (no DRIVE_DONE)" if args.drive
                  else f"[FAIL] the run ended before {frames} frames")
        if rc not in (0, 124):
            print(f"[FAIL] exit code {rc}")
        return 1
    what = f"drive {args.drive}" if args.drive else f"{frames} frames"
    print(f"[ OK ] smoke passed ({what}{', headless' if args.headless else ''}; data in {data})")
    if shot:
        if not shot.is_file():
            print(f"[FAIL] no screenshot was written to {shot}")
            return 1
        print(f"[ OK ] screenshot: {shot} ({shot.stat().st_size} bytes)")
    if rec:
        count = len([p for p in rec.glob("f*.png") if re.fullmatch(r"f\d{5}\.png", p.name)])
        if count == 0:
            print(f"[FAIL] no frames recorded in {rec} (#251: this was [ OK ] with 0 frames)")
            return 1
        print(f"[ OK ] {count} frame(s) in {rec} (GIF: python tools/art/frames_to_gif.py {args.record} out.gif)")
    rc = frame_budget_report(out, getattr(args, "frame_budget", None), SMOKE_UNMEASURED)   # #90
    if rc:
        return rc
    if args.compare:
        rc = compare(args, shot)
        if rc:
            return rc
    if getattr(args, "shaders", False):
        return shader_pass(love, True)
    return 0


def data_dir_in_build(given):
    """#263: print an error and return True when --data-dir lies inside build/windows/ (the fused build `build`
    writes, shipped as a whole folder). Letter case is ignored (build/ and Build/ are one folder on Windows and
    macOS)."""
    if not given:
        return False
    p = Path(given)
    where = os.path.realpath(str(p if p.is_absolute() else ROOT / p)).lower()
    folder = os.path.realpath(str(ROOT / BUILD_OUTPUT)).lower()
    if where == folder or where.startswith(folder.rstrip("\\/") + os.sep):
        print(f"[error] --data-dir {given} is inside {BUILD_OUTPUT}/, the build output: its files would ship with the "
              f"game. Use a folder of its own, e.g. captures/{p.name or 'run'}", file=sys.stderr)
        return True
    return False


def data_dir_in_pack(given):
    """#271: print an error and return True when --data-dir lies inside a folder `build` packs into the .love
    (LOVE_INCLUDE, less LOVE_EXCLUDE_PATHS, the list love_members() reads), where its files would ship with the next
    build. Letter case is ignored."""
    if not given:
        return False
    p = Path(given)
    where = os.path.realpath(str(p if p.is_absolute() else ROOT / p)).lower()

    def inside(rel):
        folder = os.path.realpath(str(ROOT / rel)).lower()
        return where == folder or where.startswith(folder.rstrip("\\/") + os.sep)
    packed = next((rel for rel in LOVE_INCLUDE if inside(rel)), None)
    if packed is None or any(inside(rel) for rel in LOVE_EXCLUDE_PATHS):
        return False
    print(f"[error] --data-dir {given} is inside {packed}/, which `build` packs into the .love: its files would ship "
          f"with the game. Use a folder of its own, e.g. captures/{p.name or 'run'}", file=sys.stderr)
    return True


def smoke_data_dir(args):
    """The game's data folder for this smoke run: --data-dir as given (never wiped), else a fresh build/smoke-data/.
    A test run never touches the player's save folder (logs, crash files, settings)."""
    if args.data_dir:
        d = Path(args.data_dir)
        d = (d if d.is_absolute() else ROOT / d).resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d
    d = ROOT / SMOKE_DATA
    if d.exists():
        why = remove_tree(d)
        if why:
            raise OSError(f"{SMOKE_DATA} could not be emptied: {why}")
    d.mkdir(parents=True)
    return d


def compare(args, shot):
    """Visual regression: the screenshot against a baseline through tools/image_diff.py."""
    if not shot:
        print("[error] --compare needs --screenshot", file=sys.stderr)
        return 2
    base = (ROOT / args.compare).resolve()
    if not base.is_file():
        print(f"[error] baseline {base} does not exist; review the screenshot, then copy it there to make it the "
              "baseline", file=sys.stderr)
        return 2
    cmd = [sys.executable, ROOT / "tools" / "image_diff.py", shot, base, "--tolerance", str(args.tolerance),
           "--max-pixels", str(args.max_pixels), "--diff", shot.with_name(shot.stem + "_diff.png")]
    rc, out = run(cmd, echo="always", timeout=120)
    return rc if rc in (0, 1, 2) else 2


def cmd_run(args, love):
    gui = find_love(args.love, console=False) or love
    cmd = [gui, "."] + (["--debug"] if args.debug else []) + args.game_args
    rc, _ = run(cmd, capture=False)
    return 2 if rc in NO_EXEC else 0 if rc == 0 else 1


def love_members():
    """Relative paths of the files that go into the .love."""
    files = []
    for name in LOVE_INCLUDE:
        p = ROOT / name
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files += [f for f in p.rglob("*") if f.is_file() and not love_excluded(f)]
    return sorted(files)


def cmd_build(args, love):
    out_dir = ROOT / "build"
    out_dir.mkdir(parents=True, exist_ok=True)
    package = out_dir / f"{GAME_SLUG}.love"
    members = love_members()
    if not any(f.name == "main.lua" for f in members):
        print("[error] main.lua is missing: nothing to package", file=sys.stderr)
        return 2
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as z:      # main.lua must sit at the zip's root
        for f in members:
            z.write(f, f.relative_to(ROOT).as_posix())
    print(f"[ OK ] {package.relative_to(ROOT).as_posix()} ({len(members)} files, {package.stat().st_size} bytes)")
    if sys.platform != "win32" or args.love_only:
        if sys.platform != "win32":
            print("[info] single-file builds for Linux, and macOS (verify): docs/ENGINE_FLOW.md 'Packaging'")
        return 0
    gui = find_love(args.love, console=False)
    runtime = Path(gui).parent if gui else None
    if not runtime or not (runtime / "love.exe").is_file():
        print("[FAIL] love.exe not found next to LOVE_BIN: only the .love was built")
        return 1
    win = out_dir / "windows"
    win.mkdir(parents=True, exist_ok=True)
    exe = win / f"{GAME_SLUG}.exe"
    exe.write_bytes((runtime / "love.exe").read_bytes() + package.read_bytes())   # LÖVE's fusing: exe + zip
    missing = []
    for dll in WINDOWS_RUNTIME:
        src = runtime / dll
        if src.is_file():
            shutil.copy2(src, win / dll)
        else:
            missing.append(dll)
    for f in sorted(win.iterdir()):
        print(f"  {f.relative_to(ROOT).as_posix()}  {f.stat().st_size} bytes")
    if missing:
        print(f"[FAIL] not next to love.exe: {', '.join(missing)} (the fused exe will not start without them)")
        return 1
    print(f"[ OK ] fused Windows build: {exe.relative_to(ROOT).as_posix()} (ship the whole build/windows/ folder; "
          "license.txt is LÖVE's zlib license and must go with it)")
    return 0


def remove_tree(path):
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        return "it is a link/junction; remove the link by hand if that is what you want"
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        return f"{sum(1 for _ in path.rglob('*'))} item(s) could not be deleted (close the game holding them)"
    return None


def cmd_clean(args, love):
    target = ROOT / "build"
    if not target.exists():
        print("[ OK ] nothing to clean")
        return 0
    why = remove_tree(target)
    if why:
        print(f"[FAIL] build not removed: {why}")
        return 1
    print("[ OK ] removed build")
    return 0


def cmd_doctor(args, love):
    problems = 0
    print(f"[info] python {sys.version.split()[0]}")
    if love:
        rc, out = run([love, "--version"], echo="never", timeout=60)
        text = out.strip() or "(no output)"
        m = re.search(r"LOVE (\d+)\.(\d+)", out)
        ver = (int(m.group(1)), int(m.group(2))) if m else None
        if rc != 0:
            print(f"[FAIL] love: {love} --version exited {rc}: {text}")
            problems += 1
        elif not ver:
            print(f"[WARN] love: {love} --version printed no LÖVE version (is it LÖVE?): {text}")
        elif ver < MIN_LOVE:
            print(f"[FAIL] {text} is older than {MIN_LOVE[0]}.{MIN_LOVE[1]}")
            problems += 1
        elif ver[0] > TESTED_MAJOR:
            print(f"[WARN] {text}: the kit is tested on LÖVE 11.5; 12.x changes APIs (verify)")
        else:
            print(f"[ OK ] love: {love} ({text})")
    else:
        print("[FAIL] LÖVE not found. Set LOVE_BIN to love.exe / lovec.exe, or add love to PATH.")
        problems += 1
    for rel, hint in [("main.lua", "wrong directory?"), ("conf.lua", "keeps the automated runs from hanging"),
                      (CHECKER + "/main.lua", "dev.py check needs it"), ("tests/runner.lua", "dev.py test needs it")]:
        ok = (ROOT / rel).exists()
        print(f"[{' OK ' if ok else 'WARN'}] {rel}" + ("" if ok else f"  ({hint})"))
    doctor = ROOT / "tools" / "doctor.py"
    if doctor.exists():
        rc, _ = run([sys.executable, doctor], capture=False)
        problems += 1 if rc else 0
    return 1 if problems else 0


# ---- Frame-time budget (#90): the same block in every engine's dev.py -----------------------------------------
# The game (or smoke.mjs) prints one line at the end of a smoke run:
#   FRAME_TIMES frames=N mean=MS p95=MS p99=MS worst=MS mode=render|software|logic
# smoke prints it as numbers, and fails a run whose p95 is over the budget (--frame-budget, else the "Smoke frame
# time" row of docs/ARCHITECTURE.md). A run that measured nothing says so, and why, instead of passing a budget.
FRAME_LINE = re.compile(r"\bFRAME_TIMES((?:[ \t]+\w+=[^\s=]+)+)")
FRAME_MODES = {                           # what the numbers mean, by the mode= the game reported
    "render": "drawn in a window: a render budget",
    "software": "drawn on the CPU without a display: not a GPU budget",
    "logic": "headless, nothing drawn: a logic budget, not a render budget",
}
BUDGET_DOC = "docs/ARCHITECTURE.md"       # its Budgets table: smoke reads the "Smoke frame time" row
BUDGET_ROW = re.compile(r"^\|\s*Smoke frame time[^|]*\|([^|]*)\|", re.M | re.I)
FRAME_BUDGET_HELP = (f"fail the run when its p95 frame time is over MS milliseconds (default: the 'Smoke frame time' row "
                     f"in {BUDGET_DOC}, when it holds a number); the run prints mean, p95, p99 and worst frame time "
                     "whenever the game measured them")


def frame_times(text):
    """The last FRAME_TIMES line in text as a dict: frames, mean, p95, p99, worst (ms) and mode. None without one."""
    found = None
    for m in FRAME_LINE.finditer(text or ""):
        fields = dict(pair.split("=", 1) for pair in m.group(1).split())
        try:
            stats = {"frames": int(fields["frames"]), "mode": fields.get("mode", "render")}
            for key in ("mean", "p95", "worst"):
                stats[key] = float(fields[key])
            stats["p99"] = float(fields.get("p99", fields["worst"]))
        except (KeyError, ValueError):
            continue                          # a broken line is no measurement
        if stats["frames"] > 0:
            found = stats
    return found


def doc_frame_budget():
    """The frame budget in ms from BUDGET_DOC's "Smoke frame time" row, or None: no file, no row, the template's
    "e.g." placeholder, or no "<number> ms" in the cell."""
    try:
        text = (ROOT / BUDGET_DOC).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = BUDGET_ROW.search(text)
    cell = m.group(1).strip() if m else ""
    if not cell or cell.lower().startswith("e.g"):
        return None
    n = re.search(r"(\d+(?:\.\d+)?)\s*ms\b", cell)
    return float(n.group(1)) if n and float(n.group(1)) > 0 else None


def frame_budget_report(text, budget=None, unmeasured=""):
    """Print the run's frame times and check the p95 against the budget (budget from --frame-budget, else
    doc_frame_budget()). Returns 1 when the p95 is over it, else 0. Without a FRAME_TIMES line it prints why nothing
    was measured (unmeasured) and, with a budget, that the budget was not checked: never a silent pass."""
    source = "--frame-budget" if budget else BUDGET_DOC
    budget = budget or doc_frame_budget()
    stats = frame_times(text)
    if not stats:
        print(f"[info] frame time: not measured ({unmeasured or 'the game printed no FRAME_TIMES line'})")
        if budget:
            print(f"[WARN] frame budget {budget:g} ms ({source}) not checked: this run measured no frame time")
        return 0
    mode = stats["mode"]
    numbers = (f"mean {stats['mean']:.2f} ms, p95 {stats['p95']:.2f} ms, p99 {stats['p99']:.2f} ms, "
               f"worst {stats['worst']:.2f} ms")
    print(f"[info] frame time over {stats['frames']} frames ({mode}, {FRAME_MODES.get(mode, 'unknown mode')}): {numbers}")
    if not budget:
        return 0
    if stats["p95"] > budget:
        print(f"[FAIL] frame budget: p95 {stats['p95']:.2f} ms is over {budget:g} ms ({source}); {numbers}")
        return 1
    print(f"[ OK ] frame budget: p95 {stats['p95']:.2f} ms within {budget:g} ms ({source})")
    return 0


def frame_ms(text):
    """argparse type: a frame budget in milliseconds, above 0 and at most 10000."""
    try:
        n = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of milliseconds")
    if not 0 < n <= 10000:
        raise argparse.ArgumentTypeError("must be above 0 and at most 10000 ms")
    return n


def positive_int(text):
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number")
    if not 1 <= n <= 100000:
        raise argparse.ArgumentTypeError("must be between 1 and 100000")
    return n



# ---- Cloud deployments (#252) ------------------------------------------------------------
SHIP_TOOL = "tools/cloud/ship.py"


def split_ship(parser, argv):
    """`dev.py [global options] ship <anything>`: what follows `ship` goes to tools/cloud/ship.py untouched (its own
    --target, --plan ... would trip this parser). Returns (argv for this parser, the ship arguments)."""
    takes_value = {s for a in parser._actions if a.option_strings and a.nargs != 0 for s in a.option_strings}
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok.startswith("-"):
            i += 2 if tok in takes_value else 1
            continue
        return (argv[:i + 1], argv[i + 1:]) if tok == "ship" else (argv, [])
    return argv, []


def cmd_ship(args, *_):
    """Put the game online with tools/cloud/ship.py; a static site and an itch.io push (--target itch) default to this
    engine's web build (SHIP_SITE)."""
    tool = ROOT / SHIP_TOOL
    if not tool.is_file():
        print(f"[error] {SHIP_TOOL} is missing (python scripts/new_game.py --upgrade adds it)", file=sys.stderr)
        return 2
    rest = list(getattr(args, "ship_args", []))
    kind = next((r.split("=", 1)[1] for r in rest if r.startswith("--kind=")), "")
    if "--kind" in rest[:-1]:
        kind = rest[rest.index("--kind") + 1]
    target = next((r.split("=", 1)[1] for r in rest if r.startswith("--target=")), "")
    if "--target" in rest[:-1]:
        target = rest[rest.index("--target") + 1]
    has_site = any(r == "--site" or r.startswith("--site=") for r in rest)   # both spellings argparse takes
    itch = target == "itch" and "--status" not in rest                       # a push or dry run uploads a folder
    if (kind == "static" or itch) and not has_site:
        if SHIP_SITE is None:
            what = "the build folder to push" if itch else "a web build folder"
            print(f"[error] this engine makes no web build of its own: pass --site <{what}>", file=sys.stderr)
            return 2
        rest += ["--site", str(ROOT / SHIP_SITE)]
    try:
        return subprocess.call([sys.executable, str(tool), *rest], cwd=ROOT)
    except OSError as exc:
        print(f"[error] cannot run {SHIP_TOOL}: {exc}", file=sys.stderr)
        return 2


def build_parser():
    ap = argparse.ArgumentParser(
        prog="dev.py",
        description="Project command wrapper (LÖVE 11). Same commands on every engine in the Claude Code Game Kit.",
        epilog="Set LOVE_BIN to love.exe or lovec.exe. Game options go after `--`. Exit codes: 0 ok, 1 failed, "
               "2 environment/usage problem.",
    )
    ap.add_argument("--debug", action="store_true", help="verbose output; the game also gets --debug")
    ap.add_argument("--love", metavar="PATH", help="path to love.exe / lovec.exe (overrides LOVE_BIN)")
    sub = ap.add_subparsers(dest="command", metavar="<command>")
    sub.required = True

    p = sub.add_parser("check", help="compile every .lua file with LÖVE's LuaJIT (nothing runs) and the kit's "
                       "shader recipes")
    p.add_argument("files", nargs="*", help="limit to these .lua files (skips the shaders)")
    p.add_argument("--no-shaders", action="store_true", help="skip the shader compile (it opens an off-screen window)")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("test", help="run the unit tests in tests/ inside LÖVE, no window")
    p.add_argument("--filter", help="only test files whose name contains this, e.g. coyote")
    p.set_defaults(fn=cmd_test)

    p = sub.add_parser("smoke", help="boot for N frames in a small off-screen window; fail on errors")
    p.add_argument("--frames", type=positive_int, default=SMOKE_FRAMES, help=f"frames to run (default {SMOKE_FRAMES})")
    p.add_argument("--headless", action="store_true", help="no window at all (logic only; graphics calls fail)")
    p.add_argument("--screenshot", default="", help="save a PNG of the last frame (path relative to the project)")
    p.add_argument("--record", default="", help="save PNG frames to this folder (GIF: tools/art/frames_to_gif.py)")
    p.add_argument("--record-every", type=positive_int, default=66, help="milliseconds between frames (default 66)")
    p.add_argument("--compare", default="", metavar="BASELINE", help="after --screenshot, diff it against this PNG "
                   "(tools/image_diff.py); a difference fails the run")
    p.add_argument("--tolerance", type=int, default=0, help="--compare: per-channel difference allowed (0-255)")
    p.add_argument("--max-pixels", type=int, default=0, help="--compare: differing pixels allowed")
    p.add_argument("--drive", default="", metavar="SCENARIO",
                   help="a scripted path through the shell: menus (change two settings, save, quit; prints "
                        "SETTINGS_WRITTEN), crash (a planted error: CRASH_WRITTEN, exit 1), pseudo (with --locale "
                        "pseudo: checks every label on every screen), pseudo-plant (the same plus a label too small: "
                        "must fail), bug (F8 bug report), display (the Display tab's Apply: stage, warn, apply, "
                        "let the 15 s confirm revert in real time; DRIVE_DISPLAY lines), "
                        "show:<title|settings|content|pause|subtitle|juice|credits|apply|confirm> (opens that "
                        "screen; add --screenshot)")
    p.add_argument("--data-dir", default="", help="keep settings, saves, logs, crashes, telemetry and bug reports "
                   f"in this folder (relative to the project; kept between runs); default: a fresh {SMOKE_DATA}/ "
                   "each run, never the real save folder")
    p.add_argument("--locale", default="", help="language for the run (pseudo = the pseudo-locale)")
    p.add_argument("--shaders", action="store_true",
                   help="also draw every kit shader recipe and compare it with its golden image (tools/shaders/)")
    p.add_argument("--frame-budget", type=frame_ms, metavar="MS", help=FRAME_BUDGET_HELP)
    p.set_defaults(fn=cmd_smoke)

    sub.add_parser("run", help="launch the game window").set_defaults(fn=cmd_run)

    p = sub.add_parser("build", help="package build/<game>.love (+ a fused Windows exe on Windows)")
    p.add_argument("--love-only", action="store_true", help="only the .love, no fused exe")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("clean", help="remove build output")
    p.add_argument("--yes", action="store_true", help="accepted on every engine; LÖVE clean never asks anyway")
    p.set_defaults(fn=cmd_clean)

    sub.add_parser("ship", help="put the game online with OpenTofu, or upload it to itch.io (butler) or Steam "
                   "(steamcmd; tools/cloud/ship.py; ship -h for its options)").set_defaults(fn=cmd_ship)
    sub.add_parser("doctor", help="verify the local environment").set_defaults(fn=cmd_doctor)
    return ap


def hoist_global_options(parser, argv):
    """Let global options sit anywhere: `dev.py smoke --debug` works like `dev.py --debug smoke`. Moves every
    top-level option (and its value) to the front; game options after `--` are left alone."""
    try:
        takes_value = {}
        for action in parser._actions:
            if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
                continue
            for opt in action.option_strings:
                takes_value[opt] = action.nargs != 0
    except AttributeError:
        return argv
    front, rest, i = [], [], 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            rest += argv[i:]
            break
        name = tok.split("=", 1)[0]
        if name in takes_value:
            front.append(tok)
            if takes_value[name] and "=" not in tok and i + 1 < len(argv):
                front.append(argv[i + 1])
                i += 1
        else:
            rest.append(tok)
        i += 1
    return front + rest


def main(argv=None):
    global DEBUG
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else list(argv)
    argv, ship_args = split_ship(parser, argv)   # ship's own options go to tools/cloud/ship.py untouched
    game_args = []
    if "--" in argv:
        cut = argv.index("--")
        argv, game_args = argv[:cut], argv[cut + 1:]
    args = parser.parse_args(hoist_global_options(parser, argv))
    args.ship_args = ship_args
    args.game_args = game_args
    DEBUG = args.debug
    love = find_love(args.love)
    if not love and args.command not in ("clean", "doctor", "ship"):
        print("[error] LÖVE not found. Set LOVE_BIN to love.exe / lovec.exe or use --love PATH.", file=sys.stderr)
        return 2
    try:
        return args.fn(args, love)
    except KeyboardInterrupt:
        print("\n[abort] interrupted")
        return 1
    except OSError as exc:
        where = f" {exc.filename}" if exc.filename else ""
        print(f"[error] {exc.strerror or exc}{where} (close any program holding it and retry)", file=sys.stderr)
        if DEBUG:
            traceback.print_exc()
        return 2
    except Exception as exc:
        print(f"[error] unexpected failure in '{args.command}': {exc!r}. Re-run with --debug.", file=sys.stderr)
        if DEBUG:
            traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
