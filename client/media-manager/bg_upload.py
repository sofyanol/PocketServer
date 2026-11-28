"""Resilient background resumable uploader for PocketServer Media Manager (port 8082)."""
import ctypes
import datetime
import http.client
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse


def _load_env() -> dict[str, str]:
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".env")
    values: dict[str, str] = {}
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        values[k.strip()] = v.strip()
        except OSError:
            pass
    return values


_ENV = _load_env()
_SERVER_IP = os.environ.get("POCKETSERVER_IP") or _ENV.get("POCKETSERVER_IP") or "192.168.1.100"
_MEDIA_PORT = int(os.environ.get("POCKETSERVER_MEDIA_PORT") or _ENV.get("POCKETSERVER_MEDIA_PORT") or "8082")

WIFI_HOST = (_SERVER_IP, _MEDIA_PORT)
USB_HOST = ("127.0.0.1", 18082)
WIFI_CHUNK = 8 * 1024 * 1024    # 8 MB chunks over Wi-Fi for fast recovery
USB_CHUNK = 16 * 1024 * 1024    # 16 MB chunks over USB
MAX_CONSECUTIVE_RETRIES = 60    # ~25+ minutes of consecutive retries before giving up
SOCKET_TIMEOUT = 60

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "upload.log")


def log_msg(msg: str):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as lf:
            lf.write(line + "\n")
    except OSError:
        pass


def prevent_sleep(enable: bool):
    """Prevent Windows from entering sleep/idle mode during transfer."""
    try:
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) if enable else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def set_console_title(title: str):
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(title)
    except Exception:
        pass


def _probe_host(host: tuple[str, int], timeout: float = 2.5) -> bool:
    conn = None
    try:
        conn = http.client.HTTPConnection(host[0], host[1], timeout=timeout)
        conn.request("GET", "/api/list")
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    except Exception:
        return False
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def choose_endpoint() -> tuple[tuple[str, int], int, str]:
    """Prefer USB (ADB forward) if available and responsive, otherwise Wi-Fi."""
    adb_exe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "adb", "adb.exe")
    if os.path.exists(adb_exe):
        try:
            r = subprocess.run([adb_exe, "get-state"], capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and "device" in (r.stdout or ""):
                subprocess.run([adb_exe, "forward", "tcp:18082", "tcp:8082"], capture_output=True, timeout=3)
                if _probe_host(USB_HOST, timeout=2.0):
                    return USB_HOST, USB_CHUNK, "USB"
        except Exception:
            pass
    return WIFI_HOST, WIFI_CHUNK, "Wi-Fi"


def make_conn(host: tuple[str, int]) -> http.client.HTTPConnection:
    conn = http.client.HTTPConnection(host[0], host[1], timeout=SOCKET_TIMEOUT)
    conn.connect()
    if conn.sock:
        try:
            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
    return conn


def get_remote_status(conn: http.client.HTTPConnection, cat: str, rel: str) -> dict:
    path = f"/api/upload_status?cat={urllib.parse.quote(cat)}&rel={urllib.parse.quote(rel)}"
    conn.request("GET", path, headers={"Connection": "keep-alive"})
    resp = conn.getresponse()
    body = resp.read()
    if resp.status != 200:
        raise RuntimeError(f"Status HTTP {resp.status}")
    return json.loads(body.decode("utf-8"))


def fmt_eta(seconds: float) -> str:
    if seconds <= 0 or seconds > 86400 * 7:
        return "--:--"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}" if h > 0 else f"{m:02d}:{sec:02d}"


def upload_file(cat: str, local_path: str, rel: str, idx: int, count: int):
    total = os.path.getsize(local_path)
    host, chunk_size, mode = choose_endpoint()
    conn = None
    attempt = 0
    session_start = time.monotonic()
    session_bytes = 0

    try:
        while True:
            try:
                if conn is None:
                    conn = make_conn(host)

                status = get_remote_status(conn, cat, rel)
                if status.get("done") and status.get("size") == total:
                    print(f"[SKIP] ({idx}/{count}) Already uploaded: {rel}")
                    log_msg(f"SKIP {rel}")
                    return

                offset = int(status.get("offset", 0))
                if offset < 0 or offset > total:
                    offset = 0

                if attempt == 0:
                    if offset > 0:
                        print(f"[RESUME {mode}] ({idx}/{count}) {rel} from {offset / (1024*1024):.1f} / {total / (1024*1024):.1f} MB")
                        log_msg(f"RESUME ({mode}) {rel} at {offset}/{total}")
                    else:
                        print(f"[START {mode}]  ({idx}/{count}) {rel} ({total / (1024*1024):.1f} MB)")
                        log_msg(f"START ({mode}) {rel} ({total} bytes)")

                with open(local_path, "rb") as f:
                    f.seek(offset)
                    while offset < total:
                        data = f.read(chunk_size)
                        if not data:
                            break
                        path = (
                            f"/api/upload?cat={urllib.parse.quote(cat)}"
                            f"&rel={urllib.parse.quote(rel)}&offset={offset}&total={total}"
                        )
                        headers = {
                            "Content-Length": str(len(data)),
                            "Content-Type": "application/octet-stream",
                            "Connection": "keep-alive",
                        }
                        conn.request("PUT", path, body=data, headers=headers)
                        resp = conn.getresponse()
                        resp_body = resp.read()
                        if resp.status == 409:
                            # Server offset changed; re-sync from status
                            raise RuntimeError("Offset mismatch (409)")
                        if resp.status != 200:
                            raise RuntimeError(f"HTTP {resp.status}: {resp_body.decode('utf-8', 'ignore')}")

                        attempt = 0  # Reset retry counter on every successful chunk
                        offset += len(data)
                        session_bytes += len(data)
                        elapsed = max(0.1, time.monotonic() - session_start)
                        speed_bps = session_bytes / elapsed
                        speed_mbs = speed_bps / (1024 * 1024)
                        eta = fmt_eta((total - offset) / speed_bps) if speed_bps > 0 else "--:--"
                        pct = (offset / total * 100.0) if total else 100.0
                        print(
                            f"\r  [{mode}] {pct:5.1f}% | {offset // (1024*1024)}/{total // (1024*1024)} MB | "
                            f"{speed_mbs:5.2f} MB/s | ETA {eta}   ",
                            end="",
                            flush=True,
                        )
                        set_console_title(f"{pct:4.1f}% ({mode}) - {rel}")

                print(f"\n[DONE]   ({idx}/{count}) {rel}")
                log_msg(f"DONE {rel}")
                return

            except KeyboardInterrupt:
                print("\n[CANCELLED] Interrupted by user.")
                log_msg(f"CANCELLED {rel}")
                raise
            except Exception as e:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None

                attempt += 1
                if attempt > MAX_CONSECUTIVE_RETRIES:
                    log_msg(f"FAILED {rel} after {MAX_CONSECUTIVE_RETRIES} retries: {e}")
                    raise RuntimeError(f"Failed after {MAX_CONSECUTIVE_RETRIES} retries: {e}")

                wait_s = min(30, 2 * attempt)
                print(f"\n[RETRY {attempt}/{MAX_CONSECUTIVE_RETRIES}] {rel}: {e} -> waiting {wait_s}s...")
                log_msg(f"RETRY {attempt} {rel}: {e}")
                set_console_title(f"Retrying ({attempt}) - {rel}")
                time.sleep(wait_s)
                host, chunk_size, mode = choose_endpoint()
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def collect_files(paths: list[str]) -> list[tuple[str, str]]:
    items = []
    for p in paths:
        p = os.path.abspath(p)
        if os.path.isfile(p):
            items.append((p, os.path.basename(p)))
        elif os.path.isdir(p):
            parent = os.path.dirname(p)
            for root, _, files in os.walk(p):
                for fn in sorted(files):
                    fp = os.path.join(root, fn)
                    rel = os.path.relpath(fp, parent).replace("\\", "/")
                    items.append((fp, rel))
    return items


def pick_via_dialog() -> list[str]:
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    files = filedialog.askopenfilenames(title="Select movies or series files to upload in background")
    root.destroy()
    return list(files)


def main():
    args = sys.argv[1:]
    cat = "movies"
    if "--cat" in args:
        idx = args.index("--cat")
        if idx + 1 < len(args):
            cat = args[idx + 1]
            args = args[:idx] + args[idx + 2:]

    if not args:
        args = pick_via_dialog()
    if not args:
        return

    items = collect_files(args)
    if not items:
        print("No files found.")
        return

    prevent_sleep(True)
    try:
        host, _, mode = choose_endpoint()
        print(f"Endpoint: http://{host[0]}:{host[1]} ({mode}) | Category: {cat} | Files: {len(items)}")
        failures = 0
        for idx, (local_path, rel) in enumerate(items, 1):
            try:
                upload_file(cat, local_path, rel, idx, len(items))
            except KeyboardInterrupt:
                return
            except Exception as e:
                failures += 1
                print(f"\n[ERROR] {rel}: {e}")
        if failures == 0:
            set_console_title("Upload Completed Successfully - PocketServer")
            print("\nAll uploads completed successfully!")
        else:
            set_console_title(f"Completed with {failures} error(s) - PocketServer")
            print(f"\nCompleted with {failures} error(s). Check upload.log for details.")
    finally:
        prevent_sleep(False)


if __name__ == "__main__":
    main()
