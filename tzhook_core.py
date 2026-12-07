#!/usr/bin/env python3
"""tzhook_core: macOS display-timezone injector for UI, notifications, and widgets."""

import base64
import fcntl
import json
import os
import plistlib
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

DIR = Path(__file__).resolve().parent
STATE_FILE = DIR / ".state"
PIDS_FILE = DIR / ".pids.json"
LOCK_FILE = DIR / ".inject.lock"
LLDB_BIN = "/usr/bin/lldb"
ZONEINFO_DIR = Path("/usr/share/zoneinfo")
NC_WIDGET_PLIST = Path.home() / "Library/Containers/com.apple.notificationcenterui/Data/Library/Preferences/com.apple.notificationcenterui.plist"

ZONE_RE = re.compile(r"^[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*$")

# Non-suspended UI, daemon, notification, Dock, and Apple time-app targets.
DIRECT_TARGETS: Tuple[str, ...] = (
    "ControlCenter",
    "NotificationCenter",
    "chronod",
    "usernotificationsd",
    "UserNotificationCenter",
    "calaccessd",
    "CalendarNotificationContentExtension_OSX",
    "remindd",
    "mobiletimerd",
    "Dock",
    "com.apple.dock.extra",
    "com.apple.weather.menu",
    "Calendar",
    "Clock",
    "Reminders",
    "Weather",
)

# RunningBoard-managed widget extensions that must be woken via chronod before lldb attach.
STATIC_WIDGET_TARGETS: Tuple[str, ...] = (
    "WorldClockWidget",
    "CalendarWidgetExtension",
    "WeatherWidget",
    "RemindersWidgetExtension",
    "ScreenTimeWidgetExtension",
    "StocksWidget",
)

# Map common static widget process names to bundle identifiers for timeline reload filtering.
KNOWN_WIDGET_EXT_IDS: Dict[str, str] = {
    "WorldClockWidget": "com.apple.clock.WorldClockWidget",
    "CalendarWidgetExtension": "com.apple.iCal.CalendarWidgetExtension",
    "WeatherWidget": "com.apple.weather.widget",
    "RemindersWidgetExtension": "com.apple.reminders.WidgetExtension",
    "ScreenTimeWidgetExtension": "com.apple.ScreenTimeWidgetApplication.ScreenTimeWidgetExtension",
    "StocksWidget": "com.apple.stocks.widget",
}


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        print(f"[{ts}] {msg}", flush=True)
    except BrokenPipeError:
        pass


def validate_zone(zone: str) -> bool:
    if not zone or not ZONE_RE.match(zone) or ".." in zone:
        return False
    return (ZONEINFO_DIR / zone).exists()


def system_timezone() -> str:
    try:
        target = os.readlink("/etc/localtime")
        idx = target.find("zoneinfo/")
        return target[idx + len("zoneinfo/"):] if idx != -1 else target
    except OSError:
        return "unknown"


def read_state() -> str:
    if not STATE_FILE.exists():
        return ""
    return STATE_FILE.read_text(encoding="utf-8").strip()


def load_pids_state() -> Dict[str, Dict[str, str]]:
    if not PIDS_FILE.exists():
        return {}
    try:
        data = json.loads(PIDS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def save_pids_state(data: Dict[str, Dict[str, str]]) -> None:
    tmp = PIDS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(PIDS_FILE)


def acquire_lock():
    f = open(LOCK_FILE, "w", encoding="utf-8")
    fcntl.flock(f.fileno(), fcntl.LOCK_EX)
    return f


def parse_etime_seconds(etime: str) -> int:
    """Parse ps etime format [[dd-]hh:]mm:ss into seconds."""
    etime = etime.strip()
    days = 0
    if "-" in etime:
        d_str, etime = etime.split("-", 1)
        try:
            days = int(d_str)
        except ValueError:
            days = 0
    parts = etime.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 9999
    if len(nums) == 2:
        return days * 86400 + nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return days * 86400 + nums[0] * 3600 + nums[1] * 60 + nums[2]
    return 9999


class ProcInfo:
    __slots__ = ("pid", "etime_sec", "name", "comm", "service_name")

    def __init__(self, pid: int, etime_sec: int, name: str, comm: str, service_name: Optional[str]):
        self.pid = pid
        self.etime_sec = etime_sec
        self.name = name
        self.comm = comm
        self.service_name = service_name


def scan_user_processes() -> List[ProcInfo]:
    """Scan current user's processes once via ps."""
    uid = str(os.getuid())
    res = subprocess.run(
        ["/bin/ps", "-u", uid, "-o", "pid=,etime=,args="],
        capture_output=True,
        text=True,
        check=False,
    )
    procs: List[ProcInfo] = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        etime_sec = parse_etime_seconds(parts[1])
        args_str = parts[2]

        # Extract executable path/name (handle paths with spaces like "Screen Time.app")
        comm = args_str
        svc_name: Optional[str] = None
        if " -LaunchArguments " in args_str:
            comm, rest = args_str.split(" -LaunchArguments ", 1)
            b64_token = rest.split(None, 1)[0]
            try:
                payload = json.loads(base64.b64decode(b64_token).decode("utf-8", "ignore"))
                if isinstance(payload, dict) and isinstance(payload.get("serviceName"), str):
                    svc_name = payload["serviceName"]
            except Exception:
                pass
        else:
            # Strip trailing flags like " -AppleLanguages ..." or " -psn_..."
            m = re.match(r"^(.*?)(?:\s+-[A-Za-z].*)?$", args_str)
            if m:
                comm = m.group(1).strip()

        name = os.path.basename(comm) if "/" in comm else comm.split()[0]
        procs.append(ProcInfo(pid=pid, etime_sec=etime_sec, name=name, comm=comm, service_name=svc_name))
    return procs


def discover_configured_widgets() -> List[Tuple[str, str]]:
    """Return deduplicated list of (extensionBundleIdentifier, kind) from NotificationCenter plist."""
    if not NC_WIDGET_PLIST.exists():
        return []
    try:
        with open(NC_WIDGET_PLIST, "rb") as f:
            data = plistlib.load(f)
    except Exception:
        return []

    def resolve(objs: list, val):
        if isinstance(val, plistlib.UID):
            return objs[val.data]
        return val

    seen: Set[Tuple[str, str]] = set()
    result: List[Tuple[str, str]] = []
    for inst in data.get("widgets", {}).get("instances", []):
        try:
            sub = plistlib.loads(inst)
            w = plistlib.loads(sub["widget"])
            objs = w["$objects"]
            root = resolve(objs, w["$top"]["root"])
            kind = resolve(objs, root.get("kind"))
            ext = resolve(objs, root.get("extensionIdentity"))
            ext_id = resolve(objs, ext.get("extensionBundleIdentifier")) if isinstance(ext, dict) else None
            if isinstance(ext_id, str) and isinstance(kind, str) and ext_id and kind:
                pair = (ext_id, kind)
                if pair not in seen:
                    seen.add(pair)
                    result.append(pair)
        except Exception:
            continue
    return result


def objc_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def process_stat(pid: int) -> str:
    res = subprocess.run(
        ["/bin/ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.stdout.strip()


def ensure_not_stopped(pid: int, name: str = "") -> None:
    """If a target process was left in T (SIGSTOPped) state, immediately resume it with SIGCONT."""
    st = process_stat(pid)
    if "T" in st:
        try:
            os.kill(pid, signal.SIGCONT)
            log(f"recovered stopped process {name or pid} (pid {pid}, stat={st}) via SIGCONT")
        except OSError:
            pass


_active_target_pid: Optional[int] = None
_active_lldb_proc: Optional[subprocess.Popen] = None


def _handle_term(signum, frame) -> None:
    proc = _active_lldb_proc
    pid = _active_target_pid
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    if pid is not None:
        ensure_not_stopped(pid)
    sys.exit(128 + signum)


signal.signal(signal.SIGTERM, _handle_term)
signal.signal(signal.SIGINT, _handle_term)


def run_lldb(pid: int, commands: Sequence[str], timeout: float = 15.0, ensure_running: bool = True) -> Tuple[int, str, str]:
    global _active_target_pid, _active_lldb_proc
    args = [LLDB_BIN, "--batch", "-p", str(pid)]
    for cmd in commands:
        args.extend(["-o", cmd])
    args.extend(["-o", "detach"])
    _active_target_pid = pid
    proc = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    _active_lldb_proc = proc
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        try:
            proc.terminate()
            proc.communicate(timeout=2.0)
        except Exception:
            try:
                proc.kill()
                proc.communicate(timeout=1.0)
            except Exception:
                pass
        return -1, "TIMEOUT", ""
    finally:
        _active_lldb_proc = None
        _active_target_pid = None
        if ensure_running:
            ensure_not_stopped(pid)


def inject_process(name: str, pid: int, zone: str, timeout: float = 15.0) -> Tuple[bool, str]:
    """Inject timezone (or reset when zone=='') into a single running process."""
    if zone:
        ez = objc_escape(zone)
        cmds = [
            f'expr -l objc -- (int)setenv("TZ", "{ez}", 1)',
            "expr -l objc -- (void)tzset()",
            "expr -l objc -- (void)CFTimeZoneResetSystem()",
            "expr -l objc -- (void)[NSTimeZone resetSystemTimeZone]",
            f'expr -l objc -- (void)[NSTimeZone setDefaultTimeZone:[NSTimeZone timeZoneWithName:@"{ez}"]]',
            'expr -l objc -- (void)[[NSNotificationCenter defaultCenter] postNotificationName:@"NSSystemTimeZoneDidChangeNotification" object:nil]',
            'expr -l objc -- (void)[[NSNotificationCenter defaultCenter] postNotificationName:@"NSCalendarDayChangedNotification" object:nil]',
            "expr -l objc -O -- [[NSTimeZone systemTimeZone] name]",
        ]
    else:
        cmds = [
            'expr -l objc -- (int)unsetenv("TZ")',
            "expr -l objc -- (void)tzset()",
            "expr -l objc -- (void)CFTimeZoneResetSystem()",
            "expr -l objc -- (void)[NSTimeZone resetSystemTimeZone]",
            "expr -l objc -- (void)[NSTimeZone setDefaultTimeZone:nil]",
            'expr -l objc -- (void)[[NSNotificationCenter defaultCenter] postNotificationName:@"NSSystemTimeZoneDidChangeNotification" object:nil]',
            'expr -l objc -- (void)[[NSNotificationCenter defaultCenter] postNotificationName:@"NSCalendarDayChangedNotification" object:nil]',
            "expr -l objc -O -- [[NSTimeZone systemTimeZone] name]",
        ]

    rc, out, err = run_lldb(pid, cmds, timeout=timeout)
    if rc == -1:
        return False, "timeout"

    # Extract returned systemTimeZone name from lldb output after the last expr command.
    lines = out.splitlines()
    result_tz = ""
    for i, line in enumerate(lines):
        if "[[NSTimeZone systemTimeZone] name]" in line:
            for j in range(i + 1, min(i + 6, len(lines))):
                cand = lines[j].strip()
                if not cand or cand.startswith("(lldb)") or cand.startswith("note:") or cand.startswith("warning:"):
                    continue
                if cand.startswith("error:"):
                    return False, cand
                result_tz = cand.strip('"')
                break

    if not result_tz:
        err_lines = [l.strip() for l in (out + "\n" + err).splitlines() if "error:" in l]
        return False, (err_lines[0] if err_lines else f"no output (rc={rc})")

    expected = zone if zone else system_timezone()
    ok = (result_tz == expected) or (not zone and bool(result_tz))
    return ok, result_tz


def wake_widget_pids(chronod_pid: int, pids: Sequence[int]) -> bool:
    """Acquire 15s auto-expiring RunningBoard DeliverEvent assertions via chronod."""
    if not pids:
        return True
    parts = []
    rets = []
    for idx, p in enumerate(pids):
        parts.append(
            f'id a{idx} = [[RBSAssertion alloc] initWithExplanation:@"tzhook" '
            f'target:[RBSTarget targetWithPid:{p}] '
            f'attributes:@[[RBSDomainAttribute attributeWithDomain:@"com.apple.chronod" name:@"DeliverEvent" sourceEnvironment:nil]]]; '
            f'id e{idx} = nil; BOOL ok{idx} = (BOOL)[a{idx} acquireWithError:&e{idx}];'
        )
        rets.append(f"@(ok{idx})")
    expr = " ".join(parts) + " @[ " + ", ".join(rets) + " ]"
    rc, out, _ = run_lldb(chronod_pid, [f"expr -l objc -O -- {expr}"], timeout=15.0)
    has_err = any(l.lstrip().startswith("error:") for l in out.splitlines())
    return rc == 0 and not has_err and "Array" in out


def reload_widget_timelines(nc_pid: int, widgets: Sequence[Tuple[str, str]]) -> bool:
    """Ask ChronoServices via NotificationCenter to reload timelines for configured widgets."""
    if not widgets:
        return True
    parts = ["id _conn = [CHSChronoServicesConnection sharedInstance];"]
    rets = []
    for idx, (ext_id, kind) in enumerate(widgets):
        e_ext = objc_escape(ext_id)
        e_kind = objc_escape(kind)
        parts.append(
            f'id _r{idx} = [[CHSTimelineReloadRequest alloc] initWithKind:@"{e_kind}" '
            f'extensionBundleIdentifier:@"{e_ext}" reason:@"tzhook" allowCostOverride:YES]; '
            f'id _e{idx} = nil; BOOL _ok{idx} = (BOOL)[_conn reloadTimeline:_r{idx} error:&_e{idx}];'
        )
        rets.append(f"@(_ok{idx})")
    expr = " ".join(parts) + " @[ " + ", ".join(rets) + " ]"
    rc, out, _ = run_lldb(nc_pid, [f"expr -l objc -O -- {expr}"], timeout=15.0)
    has_err = any(l.lstrip().startswith("error:") for l in out.splitlines())
    return rc == 0 and not has_err and "Array" in out


def select_targets(procs: Sequence[ProcInfo], configured_widgets: Sequence[Tuple[str, str]]) -> Tuple[List[ProcInfo], List[ProcInfo]]:
    """Split running processes into (direct_targets, widget_targets)."""
    direct_set = set(DIRECT_TARGETS)
    widget_name_set = set(STATIC_WIDGET_TARGETS)
    configured_ext_ids = {ext_id for ext_id, _ in configured_widgets}

    direct: List[ProcInfo] = []
    widgets: List[ProcInfo] = []
    seen_pids: Set[int] = set()

    # Preserve DIRECT_TARGETS priority order (ControlCenter, NotificationCenter, chronod first).
    by_name: Dict[str, List[ProcInfo]] = {}
    for p in procs:
        by_name.setdefault(p.name, []).append(p)

    for name in DIRECT_TARGETS:
        for p in by_name.get(name, []):
            if p.pid not in seen_pids:
                seen_pids.add(p.pid)
                direct.append(p)

    for name in STATIC_WIDGET_TARGETS:
        for p in by_name.get(name, []):
            # Match Apple system widget extensions only (avoid unrelated 3rd-party same-basename appexes like Outlook).
            if p.pid not in seen_pids and p.comm.startswith("/System/"):
                seen_pids.add(p.pid)
                widgets.append(p)

    # Dynamic discovery: any running .appex matching a configured widget extensionBundleIdentifier.
    for p in procs:
        if p.pid in seen_pids or p.name in direct_set or p.name in widget_name_set:
            continue
        if p.service_name and p.service_name in configured_ext_ids:
            seen_pids.add(p.pid)
            widgets.append(p)

    return direct, widgets


def apply_all(zone: str, only_changed: bool = False, retry_state: Optional[Dict[int, Tuple[int, float]]] = None) -> int:
    """Apply zone (or reset if zone=='') to all direct targets and widget extensions."""
    lock_fh = acquire_lock()
    try:
        procs = scan_user_processes()
        configured_widgets = discover_configured_widgets()
        direct_procs, widget_procs = select_targets(procs, configured_widgets)
        # Self-heal any direct UI/daemon target accidentally left in T (stopped) state.
        for p in direct_procs:
            ensure_not_stopped(p.pid, p.name)
        pids_state = load_pids_state()
        now = time.time()
        zone_key = zone or "__SYSTEM__"

        def needs_apply(p: ProcInfo) -> bool:
            if not only_changed:
                return True
            entry = pids_state.get(str(p.pid))
            if entry and entry.get("name") == p.name and entry.get("zone") == zone_key:
                return False
            if retry_state is not None and p.pid in retry_state:
                count, last_ts = retry_state[p.pid]
                if count >= 3 or (now - last_ts) < 30.0:
                    return False
            return True

        direct_todo = [p for p in direct_procs if needs_apply(p)]
        widget_todo = [p for p in widget_procs if needs_apply(p)]

        if not direct_todo and not widget_todo:
            return 0

        # If newly spawned processes in watch mode just started (<2s), give them a brief init moment.
        if only_changed and any(p.etime_sec < 2 for p in (direct_todo + widget_todo)):
            time.sleep(1.5)

        rc = 0
        reloaded_needed = False
        reloaded_ext_ids: Set[str] = set()

        for p in direct_todo:
            ok, detail = inject_process(p.name, p.pid, zone)
            status_tag = detail if ok else f"FAIL ({detail})"
            log(f"{p.name} (pid {p.pid}): {status_tag}")
            if ok:
                pids_state[str(p.pid)] = {"name": p.name, "zone": zone_key}
                if retry_state is not None:
                    retry_state.pop(p.pid, None)
                if p.name in ("NotificationCenter", "chronod"):
                    reloaded_needed = True
            else:
                rc = 1
                if retry_state is not None:
                    cnt, _ = retry_state.get(p.pid, (0, 0.0))
                    retry_state[p.pid] = (cnt + 1, time.time())

        # Find chronod PID for waking RunningBoard-suspended widget extensions.
        chronod_pid = next((p.pid for p in procs if p.name == "chronod"), None)
        if widget_todo and chronod_pid:
            # Wake in batches of 2 so 15s DeliverEvent assertion has ample margin.
            for i in range(0, len(widget_todo), 2):
                batch = widget_todo[i : i + 2]
                woke = wake_widget_pids(chronod_pid, [p.pid for p in batch])
                if not woke:
                    log(f"chronod wake failed for {[p.name for p in batch]}")
                for p in batch:
                    ok, detail = inject_process(p.name, p.pid, zone)
                    status_tag = detail if ok else f"FAIL ({detail})"
                    log(f"{p.name} (pid {p.pid}) [widget]: {status_tag}")
                    if ok:
                        pids_state[str(p.pid)] = {"name": p.name, "zone": zone_key}
                        if retry_state is not None:
                            retry_state.pop(p.pid, None)
                        reloaded_needed = True
                        ext_id = p.service_name or KNOWN_WIDGET_EXT_IDS.get(p.name)
                        if ext_id:
                            reloaded_ext_ids.add(ext_id)
                    else:
                        rc = 1
                        if retry_state is not None:
                            cnt, _ = retry_state.get(p.pid, (0, 0.0))
                            retry_state[p.pid] = (cnt + 1, time.time())

        # Reload timelines for configured widgets if any widget host/extension was updated.
        nc_pid = next((p.pid for p in procs if p.name == "NotificationCenter"), None)
        if nc_pid and reloaded_needed and configured_widgets:
            if only_changed and reloaded_ext_ids and not any(p.name in ("NotificationCenter", "chronod") for p in direct_todo):
                to_reload = [w for w in configured_widgets if w[0] in reloaded_ext_ids]
            else:
                to_reload = configured_widgets
            if to_reload:
                ok_reload = reload_widget_timelines(nc_pid, to_reload)
                log(f"widgets reload ({len(to_reload)}): {'ok' if ok_reload else 'failed'}")

        # Prune stale entries for exited PIDs
        alive_pids = {p.pid for p in procs}
        alive_pid_strs = {str(pid) for pid in alive_pids}
        pids_state = {k: v for k, v in pids_state.items() if k in alive_pid_strs}
        if retry_state is not None:
            for dead_pid in list(retry_state.keys()):
                if dead_pid not in alive_pids:
                    retry_state.pop(dead_pid, None)

        save_pids_state(pids_state)
        return rc
    finally:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        lock_fh.close()


def cmd_set(zone: str) -> int:
    if not validate_zone(zone):
        print(f"未知或非法时区: {zone}", file=sys.stderr)
        return 1
    STATE_FILE.write_text(zone + "\n", encoding="utf-8")
    return apply_all(zone, only_changed=False)


def cmd_reset() -> int:
    try:
        STATE_FILE.unlink()
    except FileNotFoundError:
        pass
    return apply_all("", only_changed=False)


def cmd_sync() -> int:
    """One-shot event-driven sync called by tzhook-watch; prints TRACKED_PIDS for kqueue monitoring."""
    zone = read_state()
    rc = 0
    if zone and validate_zone(zone):
        rc = apply_all(zone, only_changed=True)
    procs = scan_user_processes()
    configured = discover_configured_widgets()
    direct_procs, widget_procs = select_targets(procs, configured)
    tracked = sorted({p.pid for p in (direct_procs + widget_procs)})
    print("TRACKED_PIDS:" + ",".join(str(pid) for pid in tracked), flush=True)
    return rc


def cmd_status(verify: bool = False) -> int:
    sys_tz = system_timezone()
    state_tz = read_state()
    print(f"系统时区: {sys_tz}")
    print(f"tzhook 时区: {state_tz or '未设置'}")

    procs = scan_user_processes()
    configured = discover_configured_widgets()
    direct_procs, widget_procs = select_targets(procs, configured)
    pids_state = load_pids_state()
    zone_key = state_tz or "__SYSTEM__"

    print(f"运行中的直接目标 ({len(direct_procs)}):")
    for p in direct_procs:
        st = pids_state.get(str(p.pid), {})
        synced = st.get("name") == p.name and st.get("zone") == zone_key
        mark = "ok" if synced else "pending"
        extra = ""
        if verify:
            rc, out, _ = run_lldb(p.pid, ["expr -l objc -O -- [[NSTimeZone systemTimeZone] name]"], timeout=10.0)
            live = ""
            for i, l in enumerate(out.splitlines()):
                if "systemTimeZone] name" in l and i + 1 < len(out.splitlines()):
                    live = out.splitlines()[i + 1].strip()
                    break
            extra = f" [live={live or f'err({rc})'}]"
        print(f"  - {p.name} (pid {p.pid}): {mark}{extra}")

    print(f"运行中的小组件扩展 ({len(widget_procs)}):")
    for p in widget_procs:
        st = pids_state.get(str(p.pid), {})
        synced = st.get("name") == p.name and st.get("zone") == zone_key
        mark = "ok" if synced else "pending"
        print(f"  - {p.name} (pid {p.pid}): {mark}")

    print(f"已配置桌面/通知中心小组件 ({len(configured)}):")
    for ext_id, kind in configured:
        print(f"  - {ext_id} :: {kind}")
    return 0


def main(argv: Sequence[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "set":
        if len(argv) < 3:
            print("用法: tzhook.sh set <时区ID，如 Asia/Taipei>", file=sys.stderr)
            return 1
        return cmd_set(argv[2])
    if cmd == "reset":
        return cmd_reset()
    if cmd == "sync":
        return cmd_sync()
    if cmd == "status":
        return cmd_status(verify=("--verify" in argv[2:]))
    print("用法: tzhook.sh set <时区>|reset|watch|sync|status [--verify]", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
