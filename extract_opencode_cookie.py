#!/usr/bin/env python3
"""Resolve OpenCode Go credentials (auth cookie + workspace id).

1. Validate existing OPENCODE_GO_AUTH_COOKIE / OPENCODE_GO_WORKSPACE_ID against
   the live dashboard (no browser).
2. If invalid/missing, extract a fresh `auth` cookie from Brave via CDP and
   discover the workspace id from https://opencode.ai/go.

Stdout: one JSON object
  {"auth_cookie":"...","workspace_id":"wrk_...","source":"env"|"brave","updated":bool}
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

COOKIE_NAME = "auth"
COOKIE_HOST_SUBSTR = "opencode.ai"
DEFAULT_CDP_PORT = 9222
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
WORKSPACE_RE = re.compile(r"wrk_[A-Z0-9]{20,}")
MONTHLY_USAGE_RE = re.compile(r"monthlyUsage")

DEBUG = False
_T0 = 0.0
_T_LAST = 0.0


def eprint(*args: object) -> None:
    print(*args, file=sys.stderr)


def enable_debug() -> None:
    global DEBUG, _T0, _T_LAST
    DEBUG = True
    _T0 = time.perf_counter()
    _T_LAST = _T0
    dbg("debug logging enabled")


def dbg(msg: str) -> None:
    if not DEBUG:
        return
    global _T_LAST
    now = time.perf_counter()
    total_ms = (now - _T0) * 1000.0
    step_ms = (now - _T_LAST) * 1000.0
    _T_LAST = now
    # wall clock for correlating with external observation
    wall = time.strftime("%H:%M:%S")
    ms = int((time.time() % 1) * 1000)
    eprint(f"[dbg {wall}.{ms:03d} +{total_ms:7.0f}ms Δ{step_ms:6.0f}ms] {msg}")


def is_windows() -> bool:
    return os.name == "nt" or sys.platform.startswith("win")


def env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default))


def brave_user_data() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        # Best-effort when running under WSL without LOCALAPPDATA bridged.
        userprofile = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
        if userprofile.startswith("/mnt/c/Users/"):
            # /mnt/c/Users/Name -> C:\Users\Name\AppData\Local
            win_user = userprofile.replace("/mnt/c/Users/", "").strip("/")
            local = rf"C:\Users\{win_user}\AppData\Local"
        elif userprofile:
            local = str(Path(userprofile) / "AppData" / "Local")
        else:
            local = r"C:\Users\Default\AppData\Local"
    return env_path(
        "BRAVE_USER_DATA",
        str(Path(local) / "BraveSoftware" / "Brave-Browser" / "User Data"),
    )


def find_brave_exe() -> Path | None:
    candidates = [
        Path(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
        Path(r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe"),
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "BraveSoftware"
        / "Brave-Browser"
        / "Application"
        / "brave.exe",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def brave_running(*, log: bool = True) -> bool:
    t = time.perf_counter()
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq brave.exe", "/NH"],
            text=True,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        running = "brave.exe" in out.lower()
    except Exception as exc:
        if log:
            dbg(f"brave_running: tasklist failed: {exc}")
        return False
    if log:
        dbg(f"brave_running -> {running} (tasklist {(time.perf_counter()-t)*1000:.0f}ms)")
    return running


def cdp_http_json(port: int, path: str = "/json/version", timeout: float = 2.0):
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, headers={"Host": f"127.0.0.1:{port}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def find_cdp_port(user_data: Path, preferred: int) -> int | None:
    dbg(f"find_cdp_port preferred={preferred}")
    active = user_data / "DevToolsActivePort"
    if active.is_file():
        try:
            port = int(active.read_text(encoding="utf-8").strip().splitlines()[0])
            dbg(f"DevToolsActivePort claims {port}, probing...")
            cdp_http_json(port, timeout=0.5)
            dbg(f"CDP alive on {port} (from DevToolsActivePort)")
            return port
        except Exception as exc:
            dbg(f"DevToolsActivePort probe failed: {exc!r}")
    for port in [preferred, *range(9222, 9232)]:
        try:
            cdp_http_json(port, timeout=0.25)
            dbg(f"CDP alive on {port}")
            return port
        except Exception:
            continue
    dbg("no CDP port found")
    return None


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def wait_for_cdp(port: int, timeout: float = 20.0) -> None:
    dbg(f"wait_for_cdp port={port} timeout={timeout}s")
    deadline = time.time() + timeout
    last_err: Exception | None = None
    attempts = 0
    while time.time() < deadline:
        attempts += 1
        try:
            cdp_http_json(port, timeout=0.4)
            dbg(f"wait_for_cdp: ready after {attempts} attempt(s)")
            return
        except Exception as exc:
            last_err = exc
            time.sleep(0.1)
    raise RuntimeError(f"Brave CDP not ready on port {port}: {last_err}")


def wait_until_brave_stops(timeout: float, label: str = "") -> bool:
    dbg(f"wait_until_brave_stops timeout={timeout}s {label}".rstrip())
    deadline = time.time() + timeout
    polls = 0
    t0 = time.perf_counter()
    while time.time() < deadline:
        polls += 1
        if not brave_running(log=False):
            dbg(
                f"brave stopped after {polls} poll(s) "
                f"in {(time.perf_counter()-t0)*1000:.0f}ms ({label or 'ok'})"
            )
            return True
        time.sleep(0.05)
    still = brave_running(log=False)
    dbg(
        f"wait_until_brave_stops done still_running={still} polls={polls} "
        f"elapsed={(time.perf_counter()-t0)*1000:.0f}ms ({label})"
    )
    return not still


def close_brave_windows() -> None:
    """Ask the main Brave UI process to exit cleanly (saves session)."""
    dbg("close_brave_windows: CloseMainWindow via PowerShell")
    # CloseMainWindow only works on processes that own a top-level window
    # (the browser process), not on --type=gpu/renderer helpers.
    ps = r"""
$procs = Get-Process brave -ErrorAction SilentlyContinue
foreach ($p in $procs) {
  try { [void]$p.CloseMainWindow() } catch {}
}
"""
    t = time.perf_counter()
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        creationflags=_creationflags(),
    )
    dbg(f"close_brave_windows: powershell finished ({(time.perf_counter()-t)*1000:.0f}ms)")


def stop_brave() -> None:
    if not brave_running():
        dbg("stop_brave: already stopped")
        return
    eprint("Stopping Brave...")
    dbg("stop_brave: phase1 graceful CloseMainWindow")
    # 1) Graceful close so Chromium flushes Last Session / tab strip
    close_brave_windows()
    if wait_until_brave_stops(2.5, "after CloseMainWindow"):
        dbg("stop_brave: done (graceful)")
        return
    # 2) Soft taskkill (WM_CLOSE-style) then hard kill
    dbg("stop_brave: phase2 taskkill (soft)")
    t = time.perf_counter()
    subprocess.run(
        ["taskkill", "/IM", "brave.exe"],
        capture_output=True,
        text=True,
        creationflags=_creationflags(),
    )
    dbg(f"stop_brave: soft taskkill returned ({(time.perf_counter()-t)*1000:.0f}ms)")
    if wait_until_brave_stops(1.5, "after soft taskkill"):
        dbg("stop_brave: done (soft taskkill)")
        return
    dbg("stop_brave: phase3 taskkill /F")
    t = time.perf_counter()
    subprocess.run(
        ["taskkill", "/IM", "brave.exe", "/F"],
        capture_output=True,
        text=True,
        creationflags=_creationflags(),
    )
    dbg(f"stop_brave: force taskkill returned ({(time.perf_counter()-t)*1000:.0f}ms)")
    wait_until_brave_stops(1.0, "after force taskkill")
    dbg("stop_brave: finished")


def mark_session_clean(user_data: Path) -> None:
    """Prevent the 'Brave didn't shut down correctly' restore bubble."""
    dbg("mark_session_clean: start")
    profiles = [user_data / "Default", *sorted(user_data.glob("Profile *"))]
    for profile in profiles:
        prefs_path = profile / "Preferences"
        if not prefs_path.is_file():
            continue
        try:
            with open(prefs_path, encoding="utf-8") as f:
                prefs = json.load(f)
            profile_obj = prefs.setdefault("profile", {})
            profile_obj["exit_type"] = "Normal"
            profile_obj["exited_cleanly"] = True
            # Atomic-ish replace to avoid partial writes
            tmp = prefs_path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(prefs, f, separators=(",", ":"), ensure_ascii=False)
            tmp.replace(prefs_path)
            dbg(f"mark_session_clean: patched {profile.name}")
        except Exception as exc:
            eprint(f"Could not mark clean exit for {profile.name}: {exc}")
    dbg("mark_session_clean: done")


def start_brave_with_cdp(port: int, user_data: Path, restore_session: bool) -> None:
    exe = find_brave_exe()
    if not exe:
        raise RuntimeError("brave.exe not found")
    args = [
        str(exe),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data}",
        "--no-first-run",
        "--no-default-browser-check",
        # Hide crash-restore UI if exit still looks unclean
        "--hide-crash-restore-bubble",
    ]
    if restore_session:
        args.append("--restore-last-session")
    else:
        args.append("https://opencode.ai/")
    eprint(f"Starting Brave with --remote-debugging-port={port}")
    dbg(f"start_brave_with_cdp: Popen {args}")
    t = time.perf_counter()
    subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_creationflags(),
    )
    dbg(f"start_brave_with_cdp: Popen returned ({(time.perf_counter()-t)*1000:.0f}ms)")
    wait_for_cdp(port)


def ensure_cdp(port: int, user_data: Path, allow_restart: bool) -> int:
    dbg(f"ensure_cdp port={port} allow_restart={allow_restart}")
    existing = find_cdp_port(user_data, port)
    if existing is not None:
        dbg(f"ensure_cdp: reusing existing CDP on {existing}")
        return existing

    running = brave_running()
    dbg(f"ensure_cdp: brave_running={running}")
    if running and not allow_restart:
        raise RuntimeError(
            "Brave is running without remote debugging.\n"
            "Re-run without --no-restart (will relaunch Brave), or add\n"
            f"  --remote-debugging-port={port}\n"
            "to your Brave shortcut."
        )

    if running:
        stop_brave()
        mark_session_clean(user_data)
        start_brave_with_cdp(port, user_data, restore_session=True)
    else:
        mark_session_clean(user_data)
        start_brave_with_cdp(port, user_data, restore_session=True)
    dbg(f"ensure_cdp: ready on {port}")
    return port


class SimpleWebSocket:
    def __init__(self, host: str, port: int, resource: str):
        self.sock = socket.create_connection((host, port), timeout=15)
        self.sock.settimeout(15)
        key = base64.b64encode(os.urandom(16)).decode()
        path = resource if resource.startswith("/") else "/" + resource
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        self.sock.sendall(handshake.encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP websocket handshake failed")
            data += chunk
        status = data.split(b"\r\n", 1)[0].decode("iso-8859-1", errors="replace")
        if "101" not in status:
            raise ConnectionError(f"Unexpected WS handshake: {status}")
        self._buf = data.split(b"\r\n\r\n", 1)[1]
        self._next_id = 1

    def _recv_frame(self) -> bytes:
        while True:
            while len(self._buf) < 2:
                self._buf += self.sock.recv(4096)
            b0, b1 = self._buf[0], self._buf[1]
            opcode = b0 & 0x0F
            masked = b1 & 0x80
            length = b1 & 0x7F
            idx = 2
            if length == 126:
                while len(self._buf) < 4:
                    self._buf += self.sock.recv(4096)
                length = struct.unpack("!H", self._buf[2:4])[0]
                idx = 4
            elif length == 127:
                while len(self._buf) < 10:
                    self._buf += self.sock.recv(4096)
                length = struct.unpack("!Q", self._buf[2:10])[0]
                idx = 10
            mask_key = b""
            if masked:
                while len(self._buf) < idx + 4:
                    self._buf += self.sock.recv(4096)
                mask_key = self._buf[idx : idx + 4]
                idx += 4
            while len(self._buf) < idx + length:
                self._buf += self.sock.recv(4096)
            payload = self._buf[idx : idx + length]
            self._buf = self._buf[idx + length :]
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise ConnectionError("CDP websocket closed")
            if opcode == 0x9:
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode in (0x0, 0x1, 0x2):
                return payload

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        header = bytearray([0x80 | opcode])
        n = len(payload)
        mask_bit = 0x80
        if n < 126:
            header.append(mask_bit | n)
        elif n < (1 << 16):
            header.append(mask_bit | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(mask_bit | 127)
            header.extend(struct.pack("!Q", n))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def call(self, method: str, params: dict | None = None, timeout: float = 15.0):
        msg_id = self._next_id
        self._next_id += 1
        body: dict = {"id": msg_id, "method": method}
        if params:
            body["params"] = params
        self._send_frame(json.dumps(body).encode())
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.sock.settimeout(max(0.2, deadline - time.time()))
            try:
                raw = self._recv_frame()
            except socket.timeout:
                continue
            data = json.loads(raw.decode())
            if data.get("id") != msg_id:
                continue
            if "error" in data:
                raise RuntimeError(data["error"])
            return data.get("result", {})
        raise TimeoutError(f"CDP call timed out: {method}")

    def close(self) -> None:
        try:
            self._send_frame(b"", opcode=0x8)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def parse_ws_url(ws_url: str) -> tuple[str, int, str]:
    if not ws_url.startswith("ws://"):
        raise ValueError(f"unsupported ws url: {ws_url}")
    rest = ws_url[len("ws://") :]
    host_port, _, resource = rest.partition("/")
    host, _, port_s = host_port.partition(":")
    return host, int(port_s or "80"), "/" + resource


def pick_ws_targets(port: int) -> list[str]:
    urls: list[str] = []
    try:
        version = cdp_http_json(port, "/json/version")
        if version.get("webSocketDebuggerUrl"):
            urls.append(version["webSocketDebuggerUrl"])
    except Exception:
        pass
    try:
        targets = cdp_http_json(port, "/json/list")
    except Exception:
        targets = []
    for t in targets:
        if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
            urls.append(t["webSocketDebuggerUrl"])
    if not any("page" in u for u in urls):
        try:
            # Create a tab pointed at opencode so cookie jar is available.
            created = cdp_http_json(port, "/json/new?https://opencode.ai/", timeout=8)
            if created.get("webSocketDebuggerUrl"):
                urls.append(created["webSocketDebuggerUrl"])
        except Exception:
            pass
    # unique, preserve order
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def cookies_from_result(result: dict) -> list[dict]:
    return list(result.get("cookies") or [])


def find_auth_cookie(cookies: list[dict]) -> str | None:
    for c in cookies:
        if c.get("name") != COOKIE_NAME:
            continue
        domain = c.get("domain") or ""
        if COOKIE_HOST_SUBSTR not in domain:
            continue
        val = c.get("value") or ""
        if val:
            eprint(f"CDP: got {COOKIE_NAME} for {domain}")
            return val
    return None


def extract_from_cdp(port: int) -> str:
    dbg(f"extract_from_cdp port={port}")
    last_err: Exception | None = None
    targets = pick_ws_targets(port)
    dbg(f"extract_from_cdp: {len(targets)} ws target(s)")
    for ws_url in targets:
        ws = None
        try:
            host, port_i, resource = parse_ws_url(ws_url)
            dbg(f"ws connect {resource[:80]}")
            t = time.perf_counter()
            ws = SimpleWebSocket(host, port_i, resource)
            dbg(f"ws connected ({(time.perf_counter()-t)*1000:.0f}ms)")
            cookies: list[dict] = []
            for method, params in (
                ("Network.getAllCookies", None),
                ("Network.getCookies", {"urls": ["https://opencode.ai/", "https://opencode.ai"]}),
                ("Storage.getCookies", None),
            ):
                try:
                    t = time.perf_counter()
                    result = ws.call(method, params)
                    cookies = cookies_from_result(result)
                    dbg(
                        f"{method} -> {len(cookies)} cookie(s) "
                        f"({(time.perf_counter()-t)*1000:.0f}ms)"
                    )
                    if cookies:
                        break
                except Exception as exc:
                    last_err = exc
                    dbg(f"{method} failed: {exc!r}")
            val = find_auth_cookie(cookies)
            if val:
                dbg("extract_from_cdp: auth cookie found")
                return val

            # Page target: enable network, navigate, retry
            if "/page/" in resource or "devtools/page" in resource:
                try:
                    dbg("page navigate fallback to https://opencode.ai/")
                    ws.call("Page.enable")
                    ws.call("Network.enable")
                    ws.call("Page.navigate", {"url": "https://opencode.ai/"})
                    time.sleep(2.0)
                    result = ws.call("Network.getAllCookies")
                    val = find_auth_cookie(cookies_from_result(result))
                    if val:
                        dbg("extract_from_cdp: auth cookie found after navigate")
                        return val
                except Exception as exc:
                    last_err = exc
                    dbg(f"navigate fallback failed: {exc!r}")
        except Exception as exc:
            last_err = exc
            dbg(f"ws target failed: {exc!r}")
        finally:
            if ws:
                ws.close()

    msg = "auth cookie not found via CDP (are you logged into opencode.ai in Brave?)"
    if last_err:
        msg += f" Last error: {last_err}"
    raise RuntimeError(msg)


def http_get(
    url: str,
    cookie: str | None = None,
    timeout: float = 15.0,
    allow_redirects: bool = True,
) -> tuple[int, str, str]:
    """Return (status, final_url, body)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    }
    if cookie:
        headers["Cookie"] = f"auth={cookie}"
    req = urllib.request.Request(url, headers=headers)

    if allow_redirects:
        opener = urllib.request.build_opener()
    else:
        class _NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
                return None

        opener = urllib.request.build_opener(_NoRedir)

    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            status = getattr(resp, "status", None) or resp.getcode() or 0
            return int(status), resp.geturl(), body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp else ""
        return int(exc.code), exc.geturl() if hasattr(exc, "geturl") else url, body


def discover_workspace_id(cookie: str) -> str | None:
    """With a valid auth cookie, /go HTML embeds the workspace id."""
    dbg("discover_workspace_id via https://opencode.ai/go")
    t = time.perf_counter()
    status, final_url, body = http_get("https://opencode.ai/go", cookie=cookie)
    dbg(
        f"discover_workspace_id: status={status} url={final_url} "
        f"({(time.perf_counter()-t)*1000:.0f}ms)"
    )
    if status != 200:
        return None
    ids = WORKSPACE_RE.findall(body)
    if not ids:
        # fallback: path on redirect
        m = re.search(r"/workspace/(wrk_[A-Z0-9]+)", final_url)
        return m.group(1) if m else None
    # most frequent id wins
    best = max(set(ids), key=ids.count)
    dbg(f"discover_workspace_id -> {best} (from {len(ids)} mention(s))")
    return best


def validate_credentials(cookie: str, workspace_id: str) -> bool:
    """True if dashboard accepts cookie+workspace and returns usage SSR data."""
    if not cookie or not workspace_id:
        return False
    if not cookie.startswith("Fe26.2"):
        return False
    if not WORKSPACE_RE.fullmatch(workspace_id):
        # allow slightly different shapes but require wrk_ prefix
        if not workspace_id.startswith("wrk_"):
            return False
    url = f"https://opencode.ai/workspace/{workspace_id}/go"
    dbg(f"validate_credentials GET {url}")
    t = time.perf_counter()
    try:
        status, final_url, body = http_get(url, cookie=cookie)
    except Exception as exc:
        dbg(f"validate_credentials network error: {exc!r}")
        return False
    dbg(
        f"validate_credentials: status={status} final={final_url} "
        f"len={len(body)} ({(time.perf_counter()-t)*1000:.0f}ms)"
    )
    if status != 200:
        return False
    if "login" in final_url.lower() or "/auth" in final_url.lower():
        return False
    if workspace_id not in final_url and workspace_id not in body:
        return False
    if not MONTHLY_USAGE_RE.search(body) and "rollingUsage" not in body:
        return False
    dbg("validate_credentials: OK")
    return True


def extract_cookie_from_brave(
    *,
    user_data: Path,
    cdp_port: int,
    no_start: bool,
    no_restart: bool,
) -> str:
    if no_start:
        port = find_cdp_port(user_data, cdp_port)
        if port is None:
            raise RuntimeError(
                f"No CDP on port {cdp_port}. Start Brave with "
                f"--remote-debugging-port={cdp_port} or drop --no-start."
            )
    else:
        port = ensure_cdp(cdp_port, user_data, allow_restart=not no_restart)
    cookie = extract_from_cdp(port)
    if not cookie.startswith("Fe26.2"):
        raise RuntimeError(f"Unexpected cookie prefix: {cookie[:32]!r}")
    return cookie


def emit_result(cookie: str, workspace_id: str, source: str, updated: bool) -> None:
    payload = {
        "auth_cookie": cookie,
        "workspace_id": workspace_id,
        "source": source,
        "updated": updated,
    }
    print(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))


def find_windows_python() -> Path | None:
    """Locate a Windows CPython usable from WSL or native Win32."""
    explicit = os.environ.get("OPENCODE_COOKIE_WIN_PYTHON") or os.environ.get(
        "WIN_PYTHON"
    )
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p

    candidates: list[Path] = []
    # Native Windows
    for base in filter(
        None,
        [
            os.environ.get("LOCALAPPDATA"),
            os.environ.get("PROGRAMFILES"),
            os.environ.get("ProgramFiles(x86)"),
        ],
    ):
        root = Path(base)
        candidates.extend(root.glob("Programs/Python/Python*/python.exe"))
        candidates.append(root / "Python" / "python.exe")

    # WSL mounts of common install locations (skip inaccessible profiles)
    users = Path("/mnt/c/Users")
    try:
        user_dirs = list(users.iterdir()) if users.is_dir() else []
    except OSError:
        user_dirs = []
    for user_dir in user_dirs:
        try:
            if not user_dir.is_dir():
                continue
            prog = user_dir / "AppData" / "Local" / "Programs" / "Python"
            if not prog.is_dir():
                continue
            candidates.extend(sorted(prog.glob("Python*/python.exe"), reverse=True))
        except OSError:
            continue

    for path in (
        Path("/mnt/c/Windows/py.exe"),
        Path(r"C:\Windows\py.exe"),
    ):
        candidates.append(path)

    seen: set[str] = set()
    for p in candidates:
        key = str(p).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def reexec_on_windows_if_needed(need_brave: bool) -> None:
    """CDP/Brave control requires Windows Python; validation alone can stay on Linux."""
    if is_windows() or not need_brave:
        return
    win_py = find_windows_python()
    if win_py is None:
        eprint(
            "Windows Python not found. Install Python 3 on Windows, or set "
            "OPENCODE_COOKIE_WIN_PYTHON to python.exe (WSL path or Win path)."
        )
        raise SystemExit(2)
    script = Path(__file__).resolve()
    win_script = subprocess.check_output(["wslpath", "-w", str(script)], text=True).strip()
    env = os.environ.copy()
    # Bridge selected vars into the Win32 process (WSL strips most env otherwise).
    share = ["OPENCODE_GO_AUTH_COOKIE/w", "OPENCODE_GO_WORKSPACE_ID/w"]
    existing = env.get("WSLENV", "").strip()
    env["WSLENV"] = ":".join([p for p in existing.split(":") if p] + share)
    dbg(f"reexec -> {win_py} WSLENV={env['WSLENV']}")
    raise SystemExit(subprocess.call([str(win_py), win_script, *sys.argv[1:]], env=env))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cdp-port", type=int, default=DEFAULT_CDP_PORT)
    parser.add_argument(
        "--user-data",
        type=Path,
        default=None,
        help="Brave user data dir (default: %%LOCALAPPDATA%%\\BraveSoftware\\Brave-Browser\\User Data)",
    )
    parser.add_argument(
        "--no-restart",
        action="store_true",
        help="Do not kill an already-running Brave; fail if CDP is unavailable",
    )
    parser.add_argument(
        "--no-start",
        action="store_true",
        help="Do not start/restart Brave; only use an existing CDP endpoint",
    )
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Skip validation; always refresh credentials from Brave",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Only check current env credentials; do not touch Brave",
    )
    parser.add_argument(
        "--debug",
        "-d",
        action="store_true",
        help="Timestamped step timing on stderr",
    )
    args = parser.parse_args()

    if args.debug:
        enable_debug()

    env_cookie = (os.environ.get("OPENCODE_GO_AUTH_COOKIE") or "").strip()
    env_ws = (os.environ.get("OPENCODE_GO_WORKSPACE_ID") or "").strip()
    dbg(f"env cookie_len={len(env_cookie)} workspace={env_ws!r} force={args.force}")

    # Fast path: existing env still works
    if not args.force:
        cookie = env_cookie
        workspace_id = env_ws
        if cookie and not workspace_id:
            workspace_id = discover_workspace_id(cookie) or ""
        if cookie and workspace_id and validate_credentials(cookie, workspace_id):
            updated = workspace_id != env_ws  # discovered missing ws
            eprint(
                "Credentials valid"
                + (" (workspace id discovered)" if updated else " (unchanged)")
            )
            emit_result(cookie, workspace_id, source="env", updated=updated)
            return 0
        if args.validate_only:
            eprint("Credentials missing or invalid")
            return 1
        eprint("Credentials missing or invalid; refreshing from Brave...")
    else:
        if args.validate_only:
            eprint("--validate-only cannot be combined with --force")
            return 2
        eprint("Forcing refresh from Brave...")

    # Brave/CDP path (Windows)
    reexec_on_windows_if_needed(need_brave=True)

    user_data = args.user_data or brave_user_data()
    dbg(f"user_data={user_data}")
    if not user_data.is_dir():
        eprint(f"Brave user data not found: {user_data}")
        return 1

    try:
        cookie = extract_cookie_from_brave(
            user_data=user_data,
            cdp_port=args.cdp_port,
            no_start=args.no_start,
            no_restart=args.no_restart,
        )
        workspace_id = discover_workspace_id(cookie)
        if not workspace_id:
            raise RuntimeError(
                "Got auth cookie but could not discover workspace id from opencode.ai/go"
            )
        if not validate_credentials(cookie, workspace_id):
            raise RuntimeError(
                "Fresh credentials failed validation against the OpenCode Go dashboard"
            )
    except Exception as exc:
        eprint(exc)
        dbg(f"failed: {exc!r}")
        return 1

    updated = cookie != env_cookie or workspace_id != env_ws
    dbg(f"success cookie_len={len(cookie)} workspace={workspace_id} updated={updated}")
    eprint(f"Refreshed from Brave (workspace {workspace_id})")
    emit_result(cookie, workspace_id, source="brave", updated=updated)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
