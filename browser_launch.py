# -*- coding: utf-8 -*-
"""Ensure a dedicated Chrome/Edge with remote debugging on 9222 is running."""
import os, subprocess, sys, time, urllib.request, json

BASE = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(BASE, "profile")
PORT = 9222
CHROME_ARGS = [
    f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
    "--no-first-run", "--no-default-browser-check", "--start-maximized",
    "--window-size=1500,1000", "--disable-sync",
    "--disable-features=msEdgeAutoSignIn,msEdgeSync,msEdgeFirstRunExperience",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
]

def browsers():
    return [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]

def cdp_alive():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2) as r:
            return True, json.loads(r.read().decode("utf-8", "ignore")).get("Browser", "")
    except Exception:
        return False, ""

def browser_version():
    """返回 CDP 版本串（如 Edge/159.0.4402.78）；端口不在线返回 ""。只探测 127.0.0.1:9222。"""
    ok, ver = cdp_alive()
    return ver if ok and isinstance(ver, str) else ""

def ensure():
    ok, ver = cdp_alive()
    if ok:
        return True, ver
    exe = next((b for b in browsers() if os.path.exists(b)), None)
    if not exe:
        raise SystemExit("未找到 Chrome/Edge")
    args = [exe, *CHROME_ARGS]
    flags = 0x00000008 | 0x00000200 | 0x01000000  # DETACHED_PROCESS|NEW_PROCESS_GROUP|BREAKAWAY_FROM_JOB
    try:
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, creationflags=flags)
    except OSError:
        subprocess.Popen(["cmd", "/c", "start", "", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        time.sleep(0.5)
        ok, ver = cdp_alive()
        if ok:
            return True, ver
    raise SystemExit("Chrome 调试端口 9222 未起来")

if __name__ == "__main__":
    print(ensure())
