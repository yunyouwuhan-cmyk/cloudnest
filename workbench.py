#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云巢智协（CloudNest）· 云AI江湖 · 本地后端（纯 Python 标准库，无第三方依赖）。

职责：
  - 只监听 127.0.0.1，默认端口 8765（被占用自动顺延），启动后打开 Edge app 窗口；
  - 提供本地 API：status / sites / templates / runs / run / progress / ask / retry /
    stop / export / download / open；
  - 通过 subprocess 调用同目录的 cloudnest.py（子进程，不阻塞请求，同一时刻仅允许一轮）。

启动：
  python workbench.py              # 默认 8765，自动开 Edge app 窗口
  python workbench.py --no-browser --port 8767   # 调试用
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hmac
import html as _html
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template

APP_NAME = "cloudnest-workbench"
VERSION = "2.6.0"

BASE = Path(__file__).resolve().parent
OUT_DIR = BASE / "out"
UI_FILE = BASE / "ui" / "index.html"
PUSH_CONFIG_FILE = BASE / "push_config.json"
TEMPLATES_DIR = BASE / "templates"
CLOUDNEST_SCRIPT = BASE / "cloudnest.py"
SITES_FILE = BASE / "sites.json"
PYTHON = sys.executable or "python"

# 手机端（v2.6）：监听地址 / 访问口令 / 端口
HOST = "127.0.0.1"        # --host：对外监听时用 0.0.0.0（局域网/热点/Tailscale 可达）
SERVER_PORT = 8765        # 实际监听端口（绑定成功后回填）
AUTH_ENABLED = False      # 是否启用访问口令（对外监听或显式 --token 时启用）
AUTH_TOKEN = ""           # 当前访问口令（本机/局域网内明文校验）

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

DEFAULT_FOUR = ["doubao", "yuanbao", "kimi", "tongyi"]

FALLBACK_SITES = [
    {"id": "doubao", "name": "豆包", "default": True},
    {"id": "yuanbao", "name": "腾讯元宝", "default": True},
    {"id": "kimi", "name": "Kimi", "default": True},
    {"id": "tongyi", "name": "通义千问", "default": True},
    {"id": "deepseek", "name": "DeepSeek", "default": False},
]

STATUS_LABEL = {
    "ok": "完成",
    "incomplete": "未完成",
    "timeout": "超时",
    "empty": "空回答",
    "not_logged_in": "未登录",
    "nav_error": "导航失败",
    "ready_timeout": "页面未就绪",
    "blocked": "需人工验证",
    "error": "出错",
}

PHASE_LABEL = {
    "queued": "排队中",
    "navigating": "打开页面",
    "ready": "等待就绪",
    "sending": "发送问题",
    "generating": "生成回答",
    "extracting": "提取回答",
    "done": "完成",
}

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
# 运行目录名：<ts>、<ts>-2（普通/追问/重试冲突）、<ts>-converge、<ts>-converge-2（协同收敛）
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}(?:-converge)?(?:-\d+)?$")

_WRITE_LOCK = threading.Lock()
_CAPS_LOCK = threading.Lock()
_CAPS_CACHE: dict = {"mtime": None, "caps": None}
_STATUS_LOCK = threading.Lock()
_STATUS_CACHE: dict = {"t": 0.0, "data": None}
_SITES_LOCK = threading.Lock()       # 站点管理写 sites.json 时串行化（进程内）
_STATE_LOCK = threading.Lock()
_ACTIVE: dict | None = None          # 当前正在跑的子进程（ask / retry）
_ALIASES: dict[str, str] = {}        # 请求的 run_id -> 实际 out 目录名（如 cloudnest 自动加了 -2）


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def _log(msg: str) -> None:
    try:
        print(f"[workbench] {msg}", flush=True)
    except Exception:
        pass


def _now_str() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class WBError(Exception):
    def __init__(self, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra


# --------------------------------------------------------------------------
# 手机端（v2.6）：访问口令 / 局域网地址 / 二维码 / 通知推送
# --------------------------------------------------------------------------

_TOKEN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 去掉容易看错的 0/O/1/I


def gen_access_token(n: int = 6) -> str:
    """生成 6 位访问口令。"""
    return "".join(secrets.choice(_TOKEN_ALPHABET) for _ in range(n))


def resolve_auth(host: str, token: str) -> tuple[bool, str]:
    """根据 --host / --token 决定是否启用口令，以及口令是什么。

    - 只监听本机且没给 --token：不启用（老的本地用法完全不变）；
    - 对外监听（0.0.0.0 / 局域网 IP / Tailscale IP）且没给 --token：自动生成 6 位口令；
    - 显式给了 --token：始终启用（即使只监听本机）。
    """
    h = (host or "127.0.0.1").strip().lower()
    tk = (token or "").strip()
    if tk:
        return True, tk
    if h in ("127.0.0.1", "localhost", "::1"):
        return False, ""
    return True, gen_access_token()


def token_matches(value: str) -> bool:
    """校验口令；未启用口令时永远通过。"""
    if not AUTH_ENABLED:
        return True
    if not value or not AUTH_TOKEN:
        return False
    return hmac.compare_digest(str(value), str(AUTH_TOKEN))


def auth_cookie_header() -> str:
    return "cn_auth=%s; Path=/; Max-Age=2592000; SameSite=Lax; HttpOnly" % urllib.parse.quote(AUTH_TOKEN, safe="")


_PUBLIC_PATHS = ("/api/ping", "/favicon.ico", "/m", "/m.html", "/manifest.webmanifest", "/sw.js",
                 "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png")


def _auth_page_html(error: bool = False) -> str:
    """口令输入页（401 时返回）：白底墨字朱砂红，输入口令后带 ?k= 跳回首页。"""
    msg = "口令不对，或者这次访问没带口令。请重新输入：" if error else "这台云巢智协开了访问口令。输入口令后进入："
    page = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>云巢智协 · 输入访问口令</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px;
 background:#f8f8f5;color:#1f2328;font-family:"Microsoft YaHei","PingFang SC","Noto Sans SC",sans-serif}
.card{width:100%;max-width:380px;background:#fff;border:1px solid #e7e3da;border-radius:14px;padding:26px 22px;
 box-shadow:0 10px 30px rgba(60,40,20,.08)}
.brand{display:flex;align-items:center;gap:10px;margin-bottom:4px}
.seal{width:38px;height:38px;border-radius:9px;background:#bc372b;color:#fff;display:flex;align-items:center;
 justify-content:center;font:700 22px/1 "KaiTi","STKaiti",serif;box-shadow:0 0 0 2px #fff,0 0 0 3px #e2b93b}
.brand b{font:700 19px/1.2 "KaiTi","STKaiti","Microsoft YaHei",serif;letter-spacing:.06em}
.sub{color:#6b6f76;font-size:12px;margin:0 0 16px 48px}
p{font-size:13.5px;line-height:1.7;margin:0 0 12px}
input{width:100%;padding:12px 14px;border:1px solid #dcd6ca;border-radius:10px;font-size:18px;letter-spacing:.12em;
 text-align:center;background:#fcfbf8;outline:none}
input:focus{border-color:#bc372b;box-shadow:0 0 0 3px rgba(188,55,43,.12)}
button{width:100%;margin-top:12px;padding:12px;border:0;border-radius:10px;background:#bc372b;color:#fff;
 font-size:15px;font-weight:700;cursor:pointer;letter-spacing:.08em}
.warn{color:#bc372b;font-size:12.5px;min-height:18px;margin-top:8px}
.foot{margin-top:16px;padding-top:12px;border-top:1px dashed #e7e3da;color:#8a8f96;font-size:11.5px;line-height:1.7}
</style></head><body>
<div class="card">
  <div class="brand"><div class="seal">云</div><b>云巢智协</b></div>
  <p class="sub">云AI江湖 · 多AI武林大会</p>
  <p>__MSG__</p>
  <form method="get" action="/">
    <input name="k" placeholder="6 位访问口令" autocomplete="off" autocapitalize="characters" maxlength="24" autofocus>
    <button type="submit">进入江湖</button>
  </form>
  <div class="warn">__WARN__</div>
  <div class="foot">口令在电脑上的工作台窗口里显示。手机上也可以直接扫电脑窗口里的二维码进入，不用手动输口令。</div>
</div></body></html>"""
    return page.replace("__MSG__", msg).replace("__WARN__", "口令不对，请重试。" if error else "")


def get_lan_ips() -> list[str]:
    """返回本机可被局域网/热点访问的 IPv4 列表（失败时返回 []）。"""
    ips: list[str] = []
    for host, port in (("223.5.5.5", 80), ("8.8.8.8", 80), ("10.255.255.255", 1)):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((host, port))
                ip = s.getsockname()[0]
            finally:
                s.close()
        except OSError:
            continue
        if ip and ip not in ips and not ip.startswith("127.") and not ip.startswith("169.254."):
            ips.append(ip)
    return ips


def make_qr_svg(text: str) -> str | None:
    """生成二维码 SVG（可选依赖 qrcode；没装时返回 None，不报错）。"""
    try:
        import io
        import qrcode
        import qrcode.image.svg
        qr = qrcode.QRCode(border=2, box_size=10, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(text)
        qr.make(fit=True)
        img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return buf.getvalue().decode("utf-8")
    except Exception:
        return None


def make_qr_ascii(text: str) -> str:
    """终端里的二维码（没装 qrcode 时返回空串）。"""
    try:
        import qrcode
        qr = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_L)
        qr.add_data(text)
        qr.make(fit=True)
        out = []
        m = qr.get_matrix()
        for row in m:
            # 黑窗口里用反色：亮块代表“白模块”，空白代表“黑模块”
            out.append("".join("  " if v else "██" for v in row))
        return "\n".join(out)
    except Exception:
        return ""


def _hostname_from_header(host_header: str | None) -> str:
    try:
        return (urllib.parse.urlsplit("//" + str(host_header or "")).hostname or "").strip()
    except Exception:
        return ""


def _connect_urls(request_host: str | None = None) -> dict:
    """手机连接信息：本机/局域网/手机页 URL（带口令）、口令、二维码目标。"""
    port = SERVER_PORT
    ips = get_lan_ips()
    req_host = _hostname_from_header(request_host)
    if req_host and req_host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0") and req_host not in ips:
        ips = [req_host] + ips
    suffix = ("?k=" + urllib.parse.quote(AUTH_TOKEN, safe="")) if AUTH_ENABLED else ""
    local = f"http://127.0.0.1:{port}/{suffix}"
    lan = [f"http://{ip}:{port}/{suffix}" for ip in ips]
    mobile = [f"http://{ip}:{port}/m{suffix}" for ip in ips]
    target = (mobile[0] if mobile else None)
    return {
        "local": local, "lan": lan, "mobile": mobile, "target": target,
        "lan_ips": ips, "port": port, "host": HOST,
        "auth_enabled": AUTH_ENABLED, "token": AUTH_TOKEN if AUTH_ENABLED else "",
    }


def api_connect(request_host: str | None = None) -> dict:
    """GET /api/connect：手机连接信息（二维码、地址、口令、通知状态）。"""
    info = _connect_urls(request_host)
    cfg = load_push_config()
    chans = push_channels(cfg)
    tips = []
    if not info["lan_ips"]:
        tips.append("没找到可用局域网 IP：先确认电脑连上了 WiFi/热点；人在外面可用 Tailscale。")
    if not info["lan_ips"] and info["host"] in ("127.0.0.1", "localhost", "::1"):
        tips.append("现在只监听了本机：要手机访问，请用 启动云巢智协-手机访问.bat（--host 0.0.0.0）启动。")
    if info["lan_ips"]:
        tips.append("手机与电脑连同一个 WiFi（或手机开热点给电脑连），然后用手机扫上面二维码。")
    tips.append("人在外面：两台设备都装 Tailscale 并登录同一账号，手机用 http://<电脑Tailscale IP>:%d/m 打开（口令同上）。" % info["port"])
    tips.append("手机访问要口令；别在公共 WiFi 下长期开着对外监听，用完关掉黑窗口即可。")
    return {
        "ok": True,
        "urls": {"local": info["local"], "lan": info["lan"], "mobile": info["mobile"]},
        "qr_target": info["target"],
        "qr_svg": make_qr_svg(info["target"]) if info["target"] else None,
        "auth_enabled": info["auth_enabled"],
        "token": info["token"],
        "lan_ips": info["lan_ips"],
        "host": info["host"],
        "port": info["port"],
        "push_channels": chans,
        "tips": tips,
    }


# ---- 通知推送（Bark / ntfy / 通用 webhook） ----

def _default_push_config() -> dict:
    return {
        "bark_key": "", "bark_server": "https://api.day.app",
        "ntfy_topic": "", "ntfy_server": "https://ntfy.sh", "ntfy_token": "",
        "webhook_url": "", "webhook_headers": {},
        "public_base_url": "",
    }


def load_push_config() -> dict:
    """读取程序目录下的 push_config.json（不存在或损坏时返回空配置）。"""
    cfg = _default_push_config()
    try:
        p = PUSH_CONFIG_FILE
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in list(cfg.keys()):
                    if k in raw and raw[k] is not None:
                        if k == "webhook_headers":
                            cfg[k] = raw[k] if isinstance(raw[k], dict) else {}
                        else:
                            cfg[k] = raw[k]
    except Exception as e:
        _log(f"读取 push_config.json 失败：{e}")
    for k in ("bark_key", "bark_server", "ntfy_topic", "ntfy_server", "ntfy_token", "webhook_url", "public_base_url"):
        cfg[k] = str(cfg.get(k) or "").strip()
    if not cfg["bark_server"]:
        cfg["bark_server"] = "https://api.day.app"
    if not cfg["ntfy_server"]:
        cfg["ntfy_server"] = "https://ntfy.sh"
    return cfg


def push_channels(cfg: dict | None = None) -> list[str]:
    """返回已配置的通知渠道（bark / ntfy / webhook）。"""
    cfg = load_push_config() if cfg is None else {**_default_push_config(), **cfg}
    out = []
    if str(cfg.get("bark_key") or "").strip():
        out.append("bark")
    if str(cfg.get("ntfy_topic") or "").strip():
        out.append("ntfy")
    if str(cfg.get("webhook_url") or "").strip():
        out.append("webhook")
    return out


def _push_http(url: str, data: bytes | None = None, headers: dict | None = None,
               method: str = "POST", timeout: float = 8.0) -> tuple[int, str]:
    """发送一个 HTTP 请求（优先系统 curl，失败退回 urllib）；返回 (状态码, 响应片段)。"""
    headers = dict(headers or {})
    curl = shutil.which("curl")
    if not curl and os.name == "nt":
        cand = r"C:\Windows\System32\curl.exe"
        if os.path.isfile(cand):
            curl = cand
    if curl:
        cmd = [curl, "-sS", "-m", str(int(timeout)), "-o", "-", "-w", "\n%{http_code}", "-X", method]
        for k, v in headers.items():
            cmd += ["-H", f"{k}: {v}"]
        if data is not None:
            cmd += ["--data-binary", "@-"]
        cmd.append(url)
        try:
            cp = subprocess.run(cmd, input=data or b"", capture_output=True, timeout=timeout + 5,
                                creationflags=CREATE_NO_WINDOW)
            out = (cp.stdout or b"").decode("utf-8", errors="replace")
            cut = out.rfind("\n")
            if cut >= 0:
                body, code_s = out[:cut], out[cut + 1:].strip()
            else:
                body, code_s = "", out.strip()
            try:
                code = int(code_s)
            except ValueError:
                code = 0
            err = (cp.stderr or b"").decode("utf-8", errors="replace").strip()
            return code, (body + (" " + err if err else "")).strip()
        except Exception as e:
            return 0, str(e)[:300]
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return int(r.status), r.read(300).decode("utf-8", errors="replace")
    except Exception as e:
        detail = ""
        try:
            if hasattr(e, "read"):
                detail = e.read(300).decode("utf-8", errors="replace")
        except Exception:
            pass
        return 0, (str(e) + (" · " + detail if detail else ""))[:300]


def send_push(title: str, body: str, url: str = "", cfg: dict | None = None,
              only: list[str] | None = None) -> list[dict]:
    """按已配置的渠道推送一条通知；返回每个渠道的结果。"""
    cfg = load_push_config() if cfg is None else {**_default_push_config(), **cfg}
    title = (title or "云巢智协")[:80]
    body = (body or "")[:600]
    results: list[dict] = []

    def _want(ch: str) -> bool:
        return not only or ch in only

    if str(cfg.get("bark_key") or "").strip() and _want("bark"):
        srv = str(cfg["bark_server"]).rstrip("/")
        target = "%s/%s/%s/%s" % (srv, urllib.parse.quote(str(cfg["bark_key"]), safe=""),
                                  urllib.parse.quote(title, safe=""), urllib.parse.quote(body, safe=""))
        if url:
            target += "?url=" + urllib.parse.quote(url, safe="") + "&group=cloudnest"
        code, text = _push_http(target, None, None, "GET")
        results.append({"channel": "bark", "ok": 200 <= code < 300, "code": code, "detail": (text or str(code))[:160]})
    if str(cfg.get("ntfy_topic") or "").strip() and _want("ntfy"):
        srv = str(cfg["ntfy_server"]).rstrip("/")
        payload = {"topic": str(cfg["ntfy_topic"]), "title": title, "message": body, "tags": ["bell"]}
        if url:
            payload["click"] = url
        headers = {"Content-Type": "application/json"}
        if str(cfg.get("ntfy_token") or "").strip():
            headers["Authorization"] = "Bearer " + str(cfg["ntfy_token"]).strip()
        code, text = _push_http(srv + "/", json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers, "POST")
        results.append({"channel": "ntfy", "ok": 200 <= code < 300, "code": code, "detail": (text or str(code))[:160]})
    if str(cfg.get("webhook_url") or "").strip() and _want("webhook"):
        payload = {"app": "cloudnest", "title": title, "message": body, "url": url, "ts": time.time()}
        headers = {"Content-Type": "application/json"}
        try:
            headers.update({str(k): str(v) for k, v in (cfg.get("webhook_headers") or {}).items()})
        except Exception:
            pass
        code, text = _push_http(str(cfg["webhook_url"]), json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                headers, "POST")
        results.append({"channel": "webhook", "ok": 200 <= code < 300, "code": code, "detail": (text or str(code))[:160]})
    return results


def api_push_test() -> dict:
    """POST /api/push/test：按当前 push_config.json 发一条测试推送。"""
    cfg = load_push_config()
    chans = push_channels(cfg)
    if not chans:
        raise WBError("还没有配置通知渠道：在程序目录新建 push_config.json（可照抄 push_config.example.json），"
                      "填 Bark / ntfy / webhook 任一项后重试。", 400)
    results = send_push("云巢智协 · 测试推送", "如果你在手机上看到这条，说明通知已经打通。",
                        _best_base_url(None), cfg)
    return {"ok": True, "sent": any(r["ok"] for r in results), "channels": chans, "results": results}


def _best_base_url(host_header: str | None = None) -> str:
    """推送里给手机点开的基地址：public_base_url > 请求 Host（非本机）> 局域网 IP > 127.0.0.1。"""
    cfg = load_push_config()
    pub = str(cfg.get("public_base_url") or "").strip().rstrip("/")
    if pub:
        return pub
    port = SERVER_PORT
    host = _hostname_from_header(host_header)
    if host and host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        try:
            return "http://" + str(host_header)
        except Exception:
            pass
    ips = get_lan_ips()
    if ips:
        return f"http://{ips[0]}:{port}"
    return f"http://127.0.0.1:{port}"


def _run_link(base_url: str, dirname: str) -> str:
    """手机点开的报告链接：带口令（若启用）并直接打开这一轮。"""
    base = (base_url or "").rstrip("/")
    q = ("/?k=" + urllib.parse.quote(AUTH_TOKEN, safe="")) if AUTH_ENABLED else "/"
    return base + q + "#/run/" + urllib.parse.quote(str(dirname or ""), safe="")


def compose_push_message(prog: dict) -> tuple[str, str]:
    """根据 _progress_payload() 的结果生成推送标题与正文。"""
    prog = prog or {}
    state = str(prog.get("state") or "")
    results = [r for r in (prog.get("results") or []) if isinstance(r, dict)]
    total = len(results) or len(prog.get("sites") or [])
    ok_n = sum(1 for r in results if (r.get("status") or "") == "ok")
    q = str(prog.get("question") or "").strip().replace("\n", " ")
    if len(q) > 36:
        q = q[:36] + "…"
    elapsed = prog.get("total_elapsed")
    if elapsed is None:
        elapsed = prog.get("elapsed_now")
    el = ""
    try:
        if elapsed is not None:
            el = f"{round(float(elapsed))}s"
    except Exception:
        el = ""
    mode = "华山论剑" if (prog.get("mode") == "converge" or "-converge" in str(prog.get("dir") or "")) else "请教"
    if state == "done":
        if total and ok_n == total:
            title = "云巢智协 · 本轮完成"
            body = f"{mode} {ok_n}/{total} · 用时 {el}\n问：{q}"
        elif ok_n > 0:
            title = "云巢智协 · 部分完成"
            body = f"{mode} 成功 {ok_n}/{total} · 用时 {el}\n问：{q}"
        else:
            title = "云巢智协 · 本轮结束（全部失败）"
            body = f"{mode} 成功 0/{total} · 用时 {el}\n问：{q}"
    elif state == "stopped":
        title = "云巢智协 · 本轮已停止"
        body = f"{mode} 成功 {ok_n}/{total}\n问：{q}"
    else:
        title = "云巢智协 · 本轮未完成"
        body = (str(prog.get("error") or "子进程没有生成结果") + f"\n问：{q}")[:300]
    return title, body


_PUSH_WATCH_LOCK = threading.Lock()
_PUSH_WATCHING: set[str] = set()


def start_push_watcher(run_id: str, base_url: str | None = None) -> bool:
    """后台线程：等这一轮结束，把结果推送到已配置的渠道。没配通知时直接跳过。"""
    cfg = load_push_config()
    if not push_channels(cfg):
        return False
    rid = str(run_id or "").strip()
    if not rid:
        return False
    with _PUSH_WATCH_LOCK:
        if rid in _PUSH_WATCHING:
            return False
        _PUSH_WATCHING.add(rid)

    def _watch():
        try:
            deadline = time.time() + 45 * 60
            while time.time() < deadline:
                with _STATE_LOCK:
                    a = _ACTIVE
                alive = a is not None and a["proc"].poll() is None
                if alive:
                    time.sleep(1.2)
                    continue
                time.sleep(0.8)
                try:
                    prog = _progress_payload(rid)
                except Exception:
                    prog = {}
                st = str(prog.get("state") or "")
                if st in ("done", "error", "stopped"):
                    title, body = compose_push_message(prog)
                    link = _run_link(base_url or _best_base_url(None), str(prog.get("dir") or rid))
                    send_push(title, body, link, cfg)
                    return
                time.sleep(1.2)
        except Exception as e:
            _log(f"推送监控异常：{e}")
        finally:
            with _PUSH_WATCH_LOCK:
                _PUSH_WATCHING.discard(rid)

    t = threading.Thread(target=_watch, daemon=True, name=f"wb-push-{rid}")
    t.start()
    return True


def _read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _env_for_child() -> dict:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _hive_cmd(*args: str) -> list[str]:
    return [PYTHON, "-u", str(CLOUDNEST_SCRIPT), *args]


def _tail_text(path: Path, limit: int = 3000) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > 12000:
                f.seek(size - 12000)
            raw = f.read()
        text = raw.decode("utf-8", errors="replace")
        # 去掉 ANSI 控制序列与孤立的控制字符
        text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
        text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
        text = text.strip()
        return text[-limit:]
    except Exception:
        return ""


# --------------------------------------------------------------------------
# 站点配置 / 能力探测 / 模板
# --------------------------------------------------------------------------

def site_config() -> list[dict]:
    """读取 sites.json，返回 [{id,name,url,default,configured,fast,enabled,calibrated,calibrated_at}]。

    sites.json 里还没有 deepseek 时补一个“待配置”的占位席位（不可选），
    这样界面始终能看到 5 个席位；等 sites.json 加上后自动变为可选。
    fast 是 sites.json 里的「快问」标记（cloudnest --fast 只问 fast=true 的站）。
    enabled 与 default 同值：站点管理里的「默认参与」开关；calibrated=false
    表示刚加进来的骨架站（选择器还没校准，暂时不能上场）。
    """
    data = _read_json(SITES_FILE)
    rows = []
    if isinstance(data, dict) and isinstance(data.get("sites"), list):
        for s in data["sites"]:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            sid = str(s["id"]).strip()
            name = str(s.get("name") or sid).strip()
            default = s.get("default")
            if not isinstance(default, bool):
                default = sid != "deepseek"
            rows.append({"id": sid, "name": name, "url": str(s.get("url") or ""),
                         "default": default, "configured": True,
                         "fast": bool(s.get("fast")),
                         "enabled": default,
                         "calibrated": s.get("calibrated") is True,
                         "calibrated_at": str(s.get("calibrated_at") or "")})
    if not rows:
        rows = [dict(x, configured=True, fast=False, enabled=bool(x.get("default")),
                     calibrated=True, calibrated_at="") for x in FALLBACK_SITES]
    else:
        have = {r["id"] for r in rows}
        for fb in FALLBACK_SITES:
            if fb["id"] == "deepseek" and fb["id"] not in have:
                rows.append({"id": "deepseek", "name": "DeepSeek",
                             "url": "https://chat.deepseek.com/", "default": False,
                             "configured": False, "fast": False, "enabled": False,
                             "calibrated": False, "calibrated_at": ""})
    # 去重保序
    seen, out = set(), []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append(r)
    return out


def _read_sites_raw() -> dict:
    """读 sites.json 原文（保留 _说明 等其它顶层键与条目顺序，写回时原样保留）。

    文件存在但 JSON 读不出来时直接报错，避免把用户手改坏的配置覆盖掉。
    """
    data = _read_json(SITES_FILE)
    if data is None and SITES_FILE.exists():
        raise WBError("sites.json 读不出来（可能被改坏了）；请先修好 sites.json 再管理站点。", 500)
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("sites"), list):
        data["sites"] = []
    return data


def _write_sites_raw(data: dict) -> None:
    """原子写 sites.json：临时文件 + fsync + os.replace。

    读方要么看到旧文件、要么看到完整的新文件，不会读到写了一半的 JSON；
    临时文件与目标同目录，Windows 上 os.replace 也能原子覆盖。
    """
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = SITES_FILE.with_name(f"{SITES_FILE.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, SITES_FILE)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _find_site_raw(data: dict, sid: str):
    for s in data.get("sites", []):
        if isinstance(s, dict) and str(s.get("id") or "").strip() == sid:
            return s
    return None


def _new_site_skeleton(sid: str, name: str, url: str) -> dict:
    """新增站骨架：选择器留空、未校准；默认不参与、不进快问。键序与现有条目一致。"""
    return {
        "id": sid, "name": name, "url": url,
        "input": "", "send": "enter", "scope": "", "answer": "",
        "drop_sel": "", "busy": "", "captcha_sel": "",
        "stable": 4.0, "clean_prefix": "", "clean_cut": [],
        "calibrated": False, "calibrated_at": "", "fast": False, "default": False,
    }


def _site_id_ok(sid: str) -> bool:
    # id 会进 --sites= 参数与界面 data 属性，只允许字母/数字/短横线/下划线
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", sid))


def _site_url_ok(url: str) -> bool:
    return bool(re.match(r"^https?://[^\s/]+", url, re.I))


def _site_name_map() -> dict:
    return {s["id"]: s["name"] for s in site_config()}


def default_site_ids() -> list[str]:
    return [s["id"] for s in site_config() if s.get("default") and s.get("configured", True)]


def fast_site_ids() -> list[str]:
    """快问站点：sites.json 里 fast=true 且已配置的站（cloudnest --fast 的实际席位）。"""
    return [s["id"] for s in site_config() if s.get("fast") and s.get("configured", True)]


def hive_caps(refresh: bool = False) -> dict:
    """探测 cloudnest.py 支持的参数/子命令（兼容 v1 与 v2，按帮助文本自动适配）。"""
    try:
        mtime = CLOUDNEST_SCRIPT.stat().st_mtime
    except OSError:
        return {"hive_ok": False}
    with _CAPS_LOCK:
        if not refresh and _CAPS_CACHE["caps"] is not None and _CAPS_CACHE["mtime"] == mtime:
            return dict(_CAPS_CACHE["caps"])

        def _help(args):
            try:
                r = subprocess.run(
                    _hive_cmd(*args, "--help"),
                    cwd=str(BASE), capture_output=True, timeout=15,
                    env=_env_for_child(), creationflags=CREATE_NO_WINDOW,
                )
                return (r.stdout + b"\n" + r.stderr).decode("utf-8", errors="replace")
            except Exception:
                return ""

        top = _help([])
        run_help = _help(["run"])
        converge_help = _help(["converge"])
        status_help = _help(["status"])
        caps = {
            "hive_ok": bool(run_help.strip()),
            "followup": "--followup" in run_help,
            "retry_sub": bool(re.search(r"(^|[\s,{])retry([\s,}]|$)", top)),
            "retry_flag": "--retry" in run_help,
            "progress_flag": "--progress" in run_help,
            "template": "--template" in run_help,
            "tag": "--tag" in run_help,
            "with_sources": "--with-sources" in run_help,
            "no_retry": "--no-retry" in run_help,
            "timeout": "--timeout" in run_help,
            "status_json": "--json" in status_help,
            "export_sub": bool(re.search(r"(^|[\s,{])export([\s,}]|$)", top)),
            "converge": bool(re.search(r"(^|[\s,{])converge([\s,}]|$)", top)),
            "fast": "--fast" in run_help,
            "converge_fast": "--fast" in converge_help,
            "converge_judge": "--judge" in converge_help,
            "converge_skip_critique": "--skip-critique" in converge_help,
            "converge_timeout": "--timeout" in converge_help,
            "converge_out": "--out" in converge_help,
        }
        _CAPS_CACHE["mtime"] = mtime
        _CAPS_CACHE["caps"] = caps
        return dict(caps)


def list_templates() -> list[dict]:
    rows = []
    try:
        if TEMPLATES_DIR.is_dir():
            for p in sorted(TEMPLATES_DIR.glob("*.md"), key=lambda x: x.name.casefold()):
                if p.is_file():
                    rows.append({"name": p.stem, "file": p.name})
    except Exception:
        pass
    return rows


def _resolve_template(tpl: str) -> Path | None:
    tpl = (tpl or "").strip()
    if not tpl:
        return None
    p = Path(tpl)
    cands = []
    if p.is_absolute() or ("/" in tpl or "\\" in tpl):
        cands.append(p if p.is_absolute() else (BASE / p))
    else:
        cands.append(TEMPLATES_DIR / (tpl if tpl.lower().endswith(".md") else tpl + ".md"))
    for c in cands:
        try:
            if c.is_file():
                return c
        except OSError:
            pass
    return None


# --------------------------------------------------------------------------
# 登录态 status
# --------------------------------------------------------------------------

def _norm_login_value(v) -> str:
    if isinstance(v, bool):
        return "logged_in" if v else "not_logged_in"
    if v is None:
        return "unknown"
    if isinstance(v, dict):
        for k in ("state", "status", "login_state", "login", "logged_in", "ok"):
            if k in v:
                return _norm_login_value(v[k])
        return "unknown"
    s = str(v).strip()
    sl = s.lower()
    if sl in ("logged_in", "login_ok", "ok", "true", "yes", "online", "ready", "已登录"):
        return "logged_in"
    if sl in ("not_logged_in", "not_login", "false", "no", "login_required", "未登录"):
        return "not_logged_in"
    if sl in ("no_page", "no_tab", "not_open", "未打开", "页面没打开"):
        return "no_page"
    if sl in ("not_connected", "offline", "cdp_offline", "未启动"):
        return "not_connected"
    if "未登录" in s or "not_log" in sl:
        return "not_logged_in"
    if "已登录" in s:
        return "logged_in"
    if "未打开" in s or "没打开" in s:
        return "no_page"
    if "未启动" in s or "offline" in sl:
        return "not_connected"
    return "unknown"


def _normalize_status(data, cfg: list[dict]) -> dict:
    browser = {"alive": None, "version": ""}
    b = data.get("browser") if isinstance(data, dict) else None
    if isinstance(b, dict):
        alive = None
        for k in ("alive", "online", "ok", "cdp", "running"):
            if k in b:
                alive = b[k]
                break
        browser["alive"] = bool(alive) if alive is not None else None
        browser["version"] = str(b.get("version") or b.get("ver") or b.get("name") or "")
    elif isinstance(b, bool):
        browser["alive"] = b
    elif isinstance(b, str):
        browser["version"] = b
        browser["alive"] = ("在线" in b) or bool(re.search(r"Edg/|Chrome/", b))
    for k in ("browser_alive", "edge_alive", "cdp_alive", "alive"):
        if isinstance(data, dict) and isinstance(data.get(k), bool):
            browser["alive"] = data[k]
    for k in ("edge", "browser_version", "version"):
        if isinstance(data, dict) and isinstance(data.get(k), str) and data[k]:
            browser["version"] = data[k]

    raw = []
    if isinstance(data, dict):
        for k in ("sites", "results", "stations"):
            if isinstance(data.get(k), (list, dict)):
                raw = data[k]
                break
    entries = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            e = {"id": k}
            if isinstance(v, dict):
                e.update(v)
            else:
                e["state"] = v
            entries.append(e)
    elif isinstance(raw, list):
        for v in raw:
            if isinstance(v, dict):
                entries.append(v)
            elif isinstance(v, str):
                entries.append({"id": v})

    by_id = {}
    for e in entries:
        sid = str(e.get("id") or e.get("site") or e.get("key") or "").strip()
        if not sid and e.get("name"):
            for c in cfg:
                if c["name"] == e["name"]:
                    sid = c["id"]
                    break
        if not sid:
            continue
        val = None
        for k in ("logged_in", "login", "ok", "state", "status", "login_state", "ready"):
            if k in e and e[k] is not None:
                val = e[k]
                break
        by_id[sid] = _norm_login_value(val)

    states = {}
    for c in cfg:
        sid = c["id"]
        if sid in by_id:
            states[sid] = by_id[sid]
        elif browser["alive"] is False:
            states[sid] = "not_connected"
        else:
            states[sid] = "unknown"
    return {"browser": browser, "states": states}


def _parse_status_text(text: str, cfg: list[dict]) -> dict:
    browser = {"alive": None, "version": ""}
    first = ""
    for line in text.splitlines():
        if line.strip():
            first = line.strip()
            break
    m = re.search(r"(Edg/[\w.]+|Chrome/[\w.]+)", first)
    if m:
        browser["version"] = m.group(1)
    if "在线" in first:
        browser["alive"] = True
    elif "未启动" in first or "离线" in first:
        browser["alive"] = False
    states = {}
    for c in cfg:
        name = c["name"]
        pat = re.compile(
            r"(?:" + re.escape(name) + r"|" + re.escape(c["id"]) + r")\s*[:：]?\s*"
            r"(已登录|未登录|未打开标签页|页面没打开|状态未知)"
        )
        m = pat.search(text)
        if m:
            w = m.group(1)
            states[c["id"]] = {
                "已登录": "logged_in",
                "未登录": "not_logged_in",
                "未打开标签页": "no_page",
                "页面没打开": "no_page",
                "状态未知": "unknown",
            }[w]
        elif browser["alive"] is False:
            states[c["id"]] = "not_connected"
        else:
            states[c["id"]] = "unknown"
    return {"browser": browser, "states": states}


def get_status(force: bool = False) -> dict:
    """调用 cloudnest.py status（支持 --json 时优先 JSON，否则解析文本），失败则返回 unknown。"""
    # 未配置的占位站点（如 sites.json 里还没有 deepseek）不参与登录态统计与展示
    cfg = [c for c in site_config() if c.get("configured", True)]
    if not cfg:
        cfg = site_config()
    now = time.time()
    with _STATUS_LOCK:
        if not force and _STATUS_CACHE["data"] is not None and now - _STATUS_CACHE["t"] < 6.0:
            return _STATUS_CACHE["data"]

    caps = hive_caps()
    result = {
        "ok": True, "available": False, "source": "fallback",
        "browser": {"alive": None, "version": ""},
        "sites": [{"id": c["id"], "name": c["name"], "state": "unknown"} for c in cfg],
        "checked_at": _now_str(), "error": "",
    }
    if caps.get("hive_ok"):
        cmd = _hive_cmd("status") + (["--json"] if caps.get("status_json") else [])
        try:
            r = subprocess.run(
                cmd, cwd=str(BASE), capture_output=True, timeout=25,
                env=_env_for_child(), creationflags=CREATE_NO_WINDOW,
            )
            out = (r.stdout or b"").decode("utf-8", errors="replace")
            err = (r.stderr or b"").decode("utf-8", errors="replace")
            parsed = None
            source = ""
            if caps.get("status_json"):
                txt = out.strip()
                obj = None
                try:
                    obj = json.loads(txt)
                except Exception:
                    a, b = txt.find("{"), txt.rfind("}")
                    if a >= 0 and b > a:
                        try:
                            obj = json.loads(txt[a:b + 1])
                        except Exception:
                            obj = None
                if isinstance(obj, (dict, list)):
                    parsed = _normalize_status(obj, cfg)
                    source = "cloudnest-json"
            if parsed is None and out.strip():
                parsed = _parse_status_text(out, cfg)
                source = "cloudnest-text"
                # 文本模式若浏览器未启动，v1 只打印一行，这里补全状态
                if parsed["browser"]["alive"] is False:
                    for c in cfg:
                        if parsed["states"].get(c["id"]) in (None, "unknown"):
                            parsed["states"][c["id"]] = "not_connected"
            if parsed is not None:
                result["available"] = True
                result["source"] = source
                result["browser"] = parsed["browser"]
                result["sites"] = [
                    {"id": c["id"], "name": c["name"], "state": parsed["states"].get(c["id"], "unknown")}
                    for c in cfg
                ]
                if r.returncode not in (0,):
                    result["error"] = (err or out).strip()[-400:]
            else:
                result["error"] = ((err or out).strip() or "cloudnest.py status 没有输出")[-400:]
        except subprocess.TimeoutExpired:
            result["error"] = "cloudnest.py status 响应超时（专用浏览器可能正忙）"
        except Exception as e:
            result["error"] = f"调用 cloudnest.py status 失败：{e}"
    else:
        result["error"] = "cloudnest.py 尚未就绪（未找到或无法解析）"

    with _STATUS_LOCK:
        _STATUS_CACHE["t"] = time.time()
        _STATUS_CACHE["data"] = result
    return result


def _cached_login_states() -> dict:
    """各站登录态：只读 get_status 的缓存（缺省 unknown），不为了站点管理另起 cloudnest 进程。"""
    with _STATUS_LOCK:
        data = _STATUS_CACHE["data"]
    states = {}
    if isinstance(data, dict) and isinstance(data.get("sites"), list):
        for s in data["sites"]:
            if isinstance(s, dict) and s.get("id"):
                states[str(s["id"])] = str(s.get("state") or "unknown")
    return states


# --------------------------------------------------------------------------
# 结果摘要 / 速览
# --------------------------------------------------------------------------

def _bigrams(text: str) -> set:
    t = re.sub(r"\s+", "", text or "")
    if len(t) < 2:
        return set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    u = len(a | b)
    return round(len(a & b) / u, 3) if u else 0.0


def _structure(text: str) -> dict:
    t = text or ""
    sep_rows = len(re.findall(r"(?m)^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$", t))
    pipe_rows = len(re.findall(r"(?m)^\s*\|.*\|\s*$", t))
    table = sep_rows if sep_rows else (1 if pipe_rows >= 2 else 0)
    code = len(re.findall(r"(?m)^\s*```", t)) // 2
    lst = len(re.findall(r"(?m)^\s*(?:[-*+]|\d+[.)、])\s+\S", t))
    return {"table": table, "code": code, "list": lst}


def _result_rows(data: dict) -> list:
    """取要展示的结果行：普通轮次用 results；协同收敛用 phase1.results（各站初答）。"""
    rows = data.get("results")
    if isinstance(rows, list):
        return rows
    p1 = data.get("phase1")
    if isinstance(p1, dict) and isinstance(p1.get("results"), list):
        return p1["results"]
    if str(data.get("mode") or "") == "converge" and isinstance(p1, list):
        return p1
    return []


def compute_summary(data: dict) -> dict:
    """把 result.json（v1 或 v2，含协同收敛 phase1）整理成前端可直接渲染的摘要 + 速览。"""
    results = _result_rows(data)
    sites = []
    answers = []
    ok_count = 0
    total_chars = 0
    failed = []
    sources_count = 0
    max_elapsed = 0.0
    has_elapsed = False
    for r in results:
        if not isinstance(r, dict):
            continue
        sid = str(r.get("site") or "")
        name = str(r.get("name") or sid)
        answer = r.get("answer") or ""
        if not isinstance(answer, str):
            answer = str(answer)
        status = str(r.get("status") or ("ok" if answer.strip() else "error"))
        chars = r.get("chars")
        if not isinstance(chars, int) or chars < 0:
            chars = len(re.sub(r"\s+", "", answer))
        elapsed = r.get("elapsed")
        if not isinstance(elapsed, (int, float)):
            elapsed = None
        else:
            elapsed = round(float(elapsed), 1)
            max_elapsed = max(max_elapsed, elapsed)
            has_elapsed = True
        st = _structure(answer)
        srcs = r.get("sources") if isinstance(r.get("sources"), list) else []
        srcs = [s for s in srcs if isinstance(s, dict) and s.get("href")]
        sources_count += len(srcs)
        conv = str(r.get("conversation_url") or r.get("url") or "")
        status_lbl = STATUS_LABEL.get(status, status)
        if status == "ok":
            ok_count += 1
        else:
            failed.append({"site": sid, "name": name, "status": status, "label": status_lbl,
                           "error": str(r.get("error") or "")})
        total_chars += chars
        sites.append({
            "site": sid, "name": name, "status": status, "status_label": status_lbl,
            "elapsed": elapsed, "chars": chars,
            "end_reason": str(r.get("end_reason") or ""),
            "truncated": bool(r.get("truncated", False)),
            "busy_at_end": bool(r.get("busy_at_end", False)),
            "attempts": r.get("attempts") if isinstance(r.get("attempts"), int) else 1,
            "retried_at": r.get("retried_at") or None,
            "conversation_url": conv,
            "error": str(r.get("error") or ""),
            "sources": srcs,
            "flags": {"has_table": st["table"] > 0, "has_code": st["code"] > 0, "has_list": st["list"] > 0},
            "stages": r.get("stages") if isinstance(r.get("stages"), dict) else {},
        })
        answers.append(answer)

    total_elapsed = data.get("total_elapsed")
    if not isinstance(total_elapsed, (int, float)):
        total_elapsed = round(max_elapsed, 1) if has_elapsed else None
    else:
        total_elapsed = round(float(total_elapsed), 1)

    # 相似度矩阵（字符 bigram Jaccard）
    names = [s["name"] for s in sites]
    grams = [_bigrams(a) for a in answers]
    n = len(sites)
    matrix = [[0.0] * n for _ in range(n)]
    pairs = []
    for i in range(n):
        for j in range(n):
            if i == j:
                matrix[i][j] = 1.0 if grams[i] else 0.0
            elif j > i:
                v = _jaccard(grams[i], grams[j])
                matrix[i][j] = matrix[j][i] = v
                pairs.append({"a": sites[i]["site"], "b": sites[j]["site"],
                              "a_name": sites[i]["name"], "b_name": sites[j]["name"], "score": v})
    pairs.sort(key=lambda x: x["score"], reverse=True)

    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    with_sources = bool(meta.get("with_sources")) or sources_count > 0
    parent = data.get("parent")
    return {
        "ok_count": ok_count, "total": len(sites), "failed": failed,
        "retryable": [f["site"] for f in failed],
        "total_elapsed": total_elapsed, "total_chars": total_chars,
        "sources_count": sources_count, "with_sources": with_sources,
        "sites": sites,
        "lengths": {s["site"]: s["chars"] for s in sites},
        "structure": {s["site"]: _structure(answers[i] if i < len(answers) else "") for i, s in enumerate(sites)},
        "similarity": {"names": names, "ids": [s["site"] for s in sites], "matrix": matrix, "pairs": pairs},
        "mode": data.get("mode") or "ask",
        "parent": parent,
        "parent_question": data.get("parent_question") or "",
        "question": data.get("question") or "",
        "raw_question": data.get("raw_question") or data.get("question") or "",
        "tag": data.get("tag") or "",
        "template": data.get("template") or "",
        "time": data.get("time") or "",
        "hive_version": data.get("hive_version") or "",
        "final": data.get("final") if isinstance(data.get("final"), dict) else None,
        "main_site": data.get("main_site") or "",
        "judge": data.get("judge") or "",
        "critiques": data.get("critiques") if isinstance(data.get("critiques"), list) else [],
    }


# --------------------------------------------------------------------------
# 目录解析 / 历史
# --------------------------------------------------------------------------

def _safe_id(raw: str) -> str:
    s = str(raw or "").strip()
    if not s or s in (".", ".."):
        return ""
    if "/" in s or "\\" in s or "\x00" in s:
        return ""
    return s


def _dir_mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def resolve_dir(run_id: str) -> Path | None:
    """把 run_id 解析为 out 下的目录（兼容 cloudnest 自动加 -2、追问自动建目录等）。"""
    rid = _safe_id(run_id)
    if not rid:
        return None
    # 协同收敛：UI 拿到的是预期目录名 <ts>-converge，但 cloudnest 自建目录时可能跨过一秒，
    # 真实目录变成 <ts+1>-converge；此时按“去后缀的基名”找 active/别名。
    base = rid[:-len("-converge")] if rid.endswith("-converge") else rid
    with _STATE_LOCK:
        active = _ACTIVE
        alias = _ALIASES.get(rid) or _ALIASES.get(base)
    d = OUT_DIR / rid
    if d.is_dir():
        return d
    if active and (active.get("run_id") == rid
                   or (active.get("kind") == "converge" and active.get("run_id") == base)):
        ad = active.get("dir")
        if ad and Path(ad).is_dir():
            return Path(ad)
    cands = []
    if alias:
        cands.append(OUT_DIR / alias)
    try:
        if OUT_DIR.is_dir():
            for p in OUT_DIR.iterdir():
                if p.is_dir() and p.name.startswith(rid + "-") and RUN_ID_RE.match(p.name):
                    cands.append(p)
                elif p.is_dir() and rid.endswith("-converge") and _CONVERGE_DIR_RE.match(p.name):
                    # 跨秒容错：预期 <ts>-converge，实际 <ts±2s>-converge（工作台与子进程取时差 1 秒）
                    try:
                        t0 = _dt.datetime.strptime(base, "%Y%m%d-%H%M%S")
                        t1 = _dt.datetime.strptime(p.name[:15], "%Y%m%d-%H%M%S")
                    except ValueError:
                        continue
                    if abs((t1 - t0).total_seconds()) <= 2:
                        cands.append(p)
    except OSError:
        pass
    for c in cands:
        if c.is_dir():
            return c
    return None


def _display_time(data: dict, dirname: str) -> str:
    t = data.get("time") if isinstance(data, dict) else ""
    if isinstance(t, str) and t.strip():
        return t.strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})", dirname)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}:{m.group(6)}"
    return ""


def _short_q(q: str, limit: int = 120) -> str:
    q = re.sub(r"\s+", " ", (q or "").strip())
    return q if len(q) <= limit else q[:limit - 1] + "…"


_CONVERGE_DIR_RE = re.compile(r"^\d{8}-\d{6}-converge(?:-\d+)?$")
_MODE_SUFFIX_RE = re.compile(r"-(converge|batch|eval|followup)(?:-\d+)?$")


def _mode_from_name(name: str) -> str:
    """从目录名猜模式（cloudnest 自建目录时 result/progress 里可能没写 mode）。"""
    m = _MODE_SUFFIX_RE.search(str(name or ""))
    return m.group(1) if m else "ask"


_UPDATE_CACHE = {"at": 0.0, "info": None}
UPDATE_CACHE_TTL = 600


def api_update_check(force: bool = False) -> dict:
    """检查有没有新版本：调用 `cloudnest.py update-check --json`，结果缓存 10 分钟。"""
    now = time.time()
    if (not force and _UPDATE_CACHE["info"] is not None
            and now - _UPDATE_CACHE["at"] < UPDATE_CACHE_TTL):
        info = dict(_UPDATE_CACHE["info"])
        info["cached"] = True
        return info
    info = {
        "ok": False, "current": VERSION, "latest": "", "has_update": None,
        "error": "cloudnest.py 还没就绪，暂时查不了新版本", "repo": "", "prompt": "",
        "checked_at": "",
    }
    if CLOUDNEST_SCRIPT.exists():
        try:
            r = subprocess.run(
                _hive_cmd("update-check", "--json", "--timeout", "6"),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=25, cwd=str(BASE),
            )
            out = (r.stdout or "").strip()
            j = out[out.find("{"):] if "{" in out else ""
            obj = json.loads(j) if j else None
            if isinstance(obj, dict) and "current" in obj:
                info.update(obj)
                info["ok"] = bool(obj.get("ok"))
                info["current"] = str(obj.get("current") or VERSION)
                info["latest"] = str(obj.get("latest") or "")
                info["has_update"] = (bool(obj.get("has_update"))
                                      if obj.get("has_update") is not None else None)
                info["prompt"] = str(obj.get("prompt") or "")
                info["error"] = str(obj.get("error") or "")
            else:
                info["error"] = "当前 cloudnest.py 还不会查新版本（升级到 v2.5+ 才有 update-check）"
        except Exception as e:
            info["error"] = f"检查新版本失败：{e}"
    info["cached"] = False
    _UPDATE_CACHE["at"] = now
    _UPDATE_CACHE["info"] = info
    return dict(info)


def scan_runs() -> list[dict]:
    rows = []
    try:
        if not OUT_DIR.is_dir():
            return rows
        children = [p for p in OUT_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")]
    except OSError:
        return rows
    for d in children:
        res_path = d / "result.json"
        prog_path = d / "progress.json"
        has_result = res_path.is_file()
        has_prog = prog_path.is_file()
        if not has_result and not has_prog:
            continue
        data = _read_json(res_path) if has_result else None
        if has_result and not isinstance(data, dict):
            continue
        if has_result:
            results = _result_rows(data)
            ok = 0
            for r in results:
                if isinstance(r, dict) and (r.get("status") or "") == "ok":
                    ok += 1
            te = data.get("total_elapsed")
            if not isinstance(te, (int, float)):
                els = [r.get("elapsed") for r in results if isinstance(r, dict) and isinstance(r.get("elapsed"), (int, float))]
                te = round(max(els), 1) if els else None
            rows.append({
                "id": d.name, "dir": d.name, "name": d.name,
                "time": _display_time(data, d.name),
                "question": _short_q(data.get("question") or "", 300),
                "tag": data.get("tag") or "",
                "mode": data.get("mode") or _mode_from_name(d.name),
                "parent": data.get("parent") or None,
                "ok": ok, "total": len(results),
                "total_elapsed": round(float(te), 1) if isinstance(te, (int, float)) else None,
                "has_result": True, "mtime": _dir_mtime(res_path),
            })
        else:
            prog = _read_json(prog_path) or {}
            results = prog.get("results") if isinstance(prog.get("results"), list) else []
            ok = sum(1 for r in results if isinstance(r, dict) and r.get("status") == "ok")
            te = prog.get("total_elapsed")
            # progress 里的 running 只对"当前真正在跑的那一轮"有效；
            # 被停止/中断的轮次 progress.json 仍停在 running，这里按状态机改写，避免历史栏显示成"进行中"。
            st = prog.get("state") or "unknown"
            if st == "running":
                with _STATE_LOCK:
                    a = _ACTIVE
                    live = bool(a is not None and a["proc"].poll() is None)
                    aname = Path(a.get("dir") or "").name if a is not None else ""
                if live and aname == d.name:
                    st = "running"
                elif aname == d.name:
                    st = "stopped"
                else:
                    st = "interrupted"
            rows.append({
                "id": d.name, "dir": d.name, "name": d.name,
                "time": _display_time({}, d.name),
                "question": _short_q(prog.get("question") or "", 300),
                "tag": prog.get("tag") or "",
                "mode": prog.get("mode") or _mode_from_name(d.name),
                "parent": prog.get("parent") or None,
                "ok": ok, "total": len(prog.get("sites") or results),
                "total_elapsed": round(float(te), 1) if isinstance(te, (int, float)) else None,
                "has_result": False, "state": st,
                "mtime": _dir_mtime(prog_path),
            })
    rows.sort(key=lambda r: (r.get("time") or "", r.get("id") or ""), reverse=True)
    return rows


# --------------------------------------------------------------------------
# 运行管理（单进程）
# --------------------------------------------------------------------------

def _new_run_id() -> str:
    base = _dt.datetime.now()
    for i in range(0, 120):
        rid = (base + _dt.timedelta(seconds=i)).strftime("%Y%m%d-%H%M%S")
        # 同时避开 <rid>-converge：协同收敛的预期目录名不能和旧轮次撞车
        if (not (OUT_DIR / rid).exists() and not (OUT_DIR / f"{rid}-converge").exists()
                and rid not in _ALIASES):
            return rid
    return base.strftime("%Y%m%d-%H%M%S") + "-wb"


def _update_alias(active: dict) -> None:
    """子进程可能自己决定 out 目录（如追问自动建目录）；发现后记录别名。"""
    rid = active["run_id"]
    expected = active["out_dir"]
    if expected.is_dir() and ((expected / "progress.json").is_file() or (expected / "result.json").is_file()):
        with _STATE_LOCK:
            active["dir"] = expected
            _ALIASES[rid] = expected.name
        return
    before = active.get("before") or set()
    found = []
    try:
        if OUT_DIR.is_dir():
            for p in OUT_DIR.iterdir():
                if not p.is_dir() or p.name in before or p.name.startswith("."):
                    continue
                if p.name in (expected.name + "-2", expected.name + "-3") or p.name.startswith(expected.name):
                    found.append(p)
                    continue
                if _CONVERGE_DIR_RE.match(p.name):
                    # 协同收敛由 cloudnest 自己建 out/<ts>-converge/（mtime 可能与 workbench 记录差 1 秒）
                    found.append(p)
                    continue
                prog = _read_json(p / "progress.json")
                if isinstance(prog, dict) and str(prog.get("run_id") or "") == rid:
                    found.append(p)
                    continue
                if active.get("kind") == "ask" and active.get("parent"):
                    res = _read_json(p / "result.json")
                    if isinstance(res, dict) and str(res.get("parent") or "") == active.get("parent"):
                        found.append(p)
    except OSError:
        return
    if found:
        p = max(found, key=_dir_mtime)
        with _STATE_LOCK:
            if active.get("dir") is None or not Path(active["dir"]).is_dir() or not ((Path(active["dir"]) / "progress.json").is_file() or (Path(active["dir"]) / "result.json").is_file()):
                active["dir"] = p
                _ALIASES[rid] = p.name


def _monitor(active: dict) -> None:
    proc = active["proc"]
    rid = active["run_id"]
    while True:
        try:
            _update_alias(active)
        except Exception:
            pass
        if proc.poll() is not None:
            break
        time.sleep(0.35)
    for _ in range(6):  # 进程退出后再补扫几轮，确保别名落定
        try:
            _update_alias(active)
        except Exception:
            pass
        time.sleep(0.12)
    if active.get("kind") == "converge":
        _relocate_log(active)
    with _STATE_LOCK:
        active["returncode"] = proc.poll()
        active["ended"] = time.time()
    if active.get("kind") != "retry":
        _ACTIVE_CLEANUP(active)


def _relocate_log(active: dict) -> None:
    """协同收敛的日志先落在 out/ 根下，等 cloudnest 自建好 <ts>-converge/ 后收进运行目录。"""
    try:
        log = Path(active.get("log") or "")
        d = Path(active.get("dir") or "")
        if not log.is_file() or not d.is_dir() or d == log.parent:
            return
        target = d / "run.log"
        if target.is_file():
            with open(target, "a", encoding="utf-8") as dst, open(log, "r", encoding="utf-8", errors="replace") as src:
                dst.write(src.read())
            log.unlink()
        else:
            log.replace(target)
        with _STATE_LOCK:
            active["log"] = target
    except OSError:
        pass


def _ACTIVE_CLEANUP(active: dict) -> None:  # 保留引用，便于后续扩展（如自动通知）
    pass


def _launch(kind: str, cmd: list[str], run_id: str, out_dir: Path, log_path: Path,
            question: str, sites: list[str], parent: str | None = None,
            make_out_dir: bool = True) -> dict:
    """启动子进程并登记为当前运行；返回 active 信息。调用方需持有 _STATE_LOCK 或保证串行。"""
    global _ACTIVE
    try:
        before = {p.name for p in OUT_DIR.iterdir() if p.is_dir()}
    except OSError:
        before = set()
    if make_out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    else:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as lf:
        lf.write(f"\n===== [workbench] {_now_str()} 启动 {kind} · run_id={run_id} =====\n")
        lf.write("命令: " + " ".join(cmd) + "\n")
        lf.flush()
        proc = subprocess.Popen(
            cmd, cwd=str(BASE), stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
            env=_env_for_child(), creationflags=CREATE_NO_WINDOW,
        )
    active = {
        "run_id": run_id, "kind": kind, "cmd": cmd, "proc": proc,
        "out_dir": out_dir, "dir": out_dir, "log": log_path,
        "started": time.time(), "question": question, "sites": sites,
        "parent": parent, "before": before, "stopped": False,
        "returncode": None, "ended": None,
    }
    with _STATE_LOCK:
        _ACTIVE = active
    t = threading.Thread(target=_monitor, args=(active,), daemon=True, name=f"wb-monitor-{run_id}")
    t.start()
    _log(f"启动 {kind}: run_id={run_id} pid={proc.pid} sites={','.join(sites)}")
    return active


def _active_alive() -> dict | None:
    with _STATE_LOCK:
        a = _ACTIVE
    if a and a["proc"].poll() is None:
        return a
    return None


def _kill_proc_tree(proc: subprocess.Popen, timeout: float = 6.0) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


# --------------------------------------------------------------------------
# 站点管理 API（v2.2）：GET /api/sites、POST /api/sites/{toggle,remove,add}
# --------------------------------------------------------------------------

def api_sites_list() -> dict:
    """GET /api/sites：实时读 sites.json，附登录态（取状态缓存，不另起 cloudnest 进程）。

    sites 行字段：id/name/url/enabled/fast/calibrated/calibrated_at/login，
    另保留旧前端用的 default/configured；login 取值同 /api/status 的 state：
    logged_in / not_logged_in / no_page / not_connected / unknown。
    """
    login = _cached_login_states()
    rows = []
    for s in site_config():
        rows.append({
            "id": s["id"], "name": s["name"], "url": s.get("url") or "",
            "enabled": bool(s.get("default")),
            "fast": bool(s.get("fast")),
            "calibrated": bool(s.get("calibrated")),
            "calibrated_at": s.get("calibrated_at") or "",
            "login": login.get(s["id"], "unknown"),
            "configured": bool(s.get("configured", True)),
            "default": bool(s.get("default")),
        })
    return {
        "ok": True, "sites": rows,
        "defaults": [r["id"] for r in rows if r["enabled"] and r["configured"]],
        "capabilities": hive_caps(refresh=True),
        "templates": list_templates(),
    }


def _site_not_found(sid: str) -> WBError:
    return WBError(f"站点不存在：{sid or '（空 id）'}", 404)


def api_site_toggle(body: dict) -> dict:
    """POST /api/sites/toggle {id, enabled}：改 sites.json 里该站的 default（= 默认参与）。"""
    body = body or {}
    sid = str(body.get("id") or "").strip()
    enabled = body.get("enabled")
    if not sid:
        raise WBError("缺少站点 id。")
    if not isinstance(enabled, bool):
        raise WBError("enabled 必须是 true 或 false。")
    with _SITES_LOCK:
        data = _read_sites_raw()
        s = _find_site_raw(data, sid)
        if s is None:
            raise _site_not_found(sid)
        s["default"] = enabled
        _write_sites_raw(data)
    _log(f"站点管理：{sid} 默认参与 -> {enabled}")
    return {"ok": True, "id": sid, "enabled": enabled, "defaults": default_site_ids()}


def api_site_remove(body: dict) -> dict:
    """POST /api/sites/remove {id}：从 sites.json 删掉该站；至少保留 1 个站。"""
    body = body or {}
    sid = str(body.get("id") or "").strip()
    if not sid:
        raise WBError("缺少站点 id。")
    with _SITES_LOCK:
        data = _read_sites_raw()
        s = _find_site_raw(data, sid)
        if s is None:
            raise _site_not_found(sid)
        real = [x for x in data["sites"]
                if isinstance(x, dict) and str(x.get("id") or "").strip()]
        if len(real) <= 1:
            raise WBError("至少保留 1 个站点，不能把最后一个站点也删掉。", 400)
        data["sites"] = [x for x in data["sites"]
                         if not (isinstance(x, dict)
                                 and str(x.get("id") or "").strip() == sid)]
        _write_sites_raw(data)
    _log(f"站点管理：删除站点 {sid}")
    return {"ok": True, "id": sid, "removed": True, "count": len(real) - 1,
            "defaults": default_site_ids()}


def api_site_add(body: dict) -> dict:
    """POST /api/sites/add {id, name, url}：新增骨架站（未校准、默认不参与、不进快问）。"""
    body = body or {}
    def _text(key: str) -> str:
        v = body.get(key)
        return v.strip() if isinstance(v, str) else ""

    sid, name, url = _text("id"), _text("name"), _text("url")
    if not sid or not name or not url:
        raise WBError("id、名称、网址都要填。")
    if not _site_id_ok(sid):
        raise WBError("站点 id 只能用字母、数字、短横线或下划线（如 zhihu、my-site），最长 32 个字符。", 400)
    if len(name) > 40:
        raise WBError("站点名称太长了（上限 40 字）。", 400)
    if not _site_url_ok(url):
        raise WBError("网址要以 http:// 或 https:// 开头，例如 https://www.zhihu.com/。", 400)
    with _SITES_LOCK:
        data = _read_sites_raw()
        if _find_site_raw(data, sid) is not None:
            raise WBError(f"站点 id 已存在：{sid}（换一个 id，或先删掉原来的再加）。", 400)
        data["sites"].append(_new_site_skeleton(sid, name, url))
        _write_sites_raw(data)
    _log(f"站点管理：新增站点 {sid}（{url}）")
    row = next((r for r in site_config() if r["id"] == sid), None)
    return {
        "ok": True, "added": True, "id": sid, "site": row,
        "message": "站点已添加；新增站需在浏览器登录并校准后才能用，可以先在站点管理里开着它、它标为未校准。",
        "defaults": default_site_ids(),
    }


def api_ask(body: dict) -> dict:
    global _ACTIVE
    question = body.get("question")
    if not isinstance(question, str) or not question.strip():
        raise WBError("问题不能为空，先写点什么吧。")
    question = question.strip()
    if len(question) > 20000:
        raise WBError("问题太长了（上限约 20000 字），请精简后再发送。")

    cfg = site_config()
    names = {c["id"]: c["name"] for c in cfg}
    configured = {c["id"] for c in cfg if c.get("configured", True)}
    fast = _parse_bool(body.get("fast"))
    raw_sites = body.get("sites")
    if isinstance(raw_sites, str):
        raw_sites = [s.strip() for s in raw_sites.split(",") if s.strip()]
    if fast:
        # 快问：cloudnest 的 --fast 只问 sites.json 里 fast=true 的站（与 --sites 互斥），
        # 请求里勾选的席位不生效；给了 sites 只做 id 合法性校验。
        if isinstance(raw_sites, list):
            for s in raw_sites:
                sid = str(s).strip()
                if sid and sid not in names:
                    raise WBError(f"未知站点：{sid}")
        sites = fast_site_ids()
        if not sites:
            raise WBError("sites.json 里还没有 fast=true 的站点，无法快问（给站点加 \"fast\": true，或取消勾选「快问」）。")
    else:
        if not isinstance(raw_sites, list) or not raw_sites:
            raise WBError("至少选择一个站点（席位）。")
        sites = []
        for s in raw_sites:
            sid = str(s).strip()
            if not sid:
                continue
            if sid not in names:
                raise WBError(f"未知站点：{sid}")
            if sid not in configured:
                raise WBError(f"站点 {names[sid]} 还没在 sites.json 里配置好，暂时不能上场。")
            if sid not in sites:
                sites.append(sid)
        if not sites:
            raise WBError("至少选择一个站点（席位）。")

    mode = str(body.get("mode") or "ask").strip().lower()
    if mode not in ("ask", "followup"):
        raise WBError("mode 只能是 ask 或 followup。")

    caps = hive_caps()
    if not caps.get("hive_ok"):
        raise WBError("cloudnest.py 还没就绪（找不到或无法解析），请确认程序目录完整。", 500)
    if fast and not caps.get("fast"):
        raise WBError("当前 cloudnest.py 还不支持快问（未检测到 --fast），请更新 cloudnest.py 后再试。")

    template = str(body.get("template") or "").strip()
    tag = str(body.get("tag") or "").strip()[:60]
    with_sources = bool(body.get("with_sources"))
    no_retry = bool(body.get("no_retry"))

    if template and not _resolve_template(template):
        raise WBError(f"模板不存在：{template}（请把 .md 模板放进 templates/ 目录）")

    parent_dir = None
    if mode == "followup":
        parent_raw = body.get("parent")
        if not parent_raw:
            raise WBError("追问需要先选定上一轮结果（parent）。")
        if not caps.get("followup"):
            raise WBError("当前 cloudnest.py 还不支持追问（未检测到 --followup），请更新 cloudnest.py 后再试。")
        parent_dir = resolve_dir(str(parent_raw))
        if parent_dir is None or not (parent_dir / "result.json").is_file():
            raise WBError("找不到要追问的上一轮结果，先在左侧点开一轮结果再追问。")
        # 协同收敛结果没有各站独立的会话地址（cloudnest followup 只读顶层 results），
        # 追问必然失败，这里提前给出明确提示，而不是让子进程报「没有会话地址」。
        parent_res = _read_json(parent_dir / "result.json") or {}
        if (parent_res.get("mode") or _mode_from_name(parent_dir.name)) == "converge":
            raise WBError("协同收敛结果不支持追问（最终答案没有各站的会话地址）；请基于最终答案另开一轮提问。")

    if template and not caps.get("template"):
        raise WBError("当前 cloudnest.py 还不支持模板（未检测到 --template）。")
    if tag and not caps.get("tag"):
        raise WBError("当前 cloudnest.py 还不支持标签（未检测到 --tag）。")
    if with_sources and not caps.get("with_sources"):
        raise WBError("当前 cloudnest.py 还不支持带来源（未检测到 --with-sources）。")
    if no_retry and not caps.get("no_retry"):
        no_retry = False  # 静默忽略，不影响主流程

    with _WRITE_LOCK:
        live = _active_alive()
        if live is not None:
            raise WBError("圆桌正在会谈中，请等这一轮结束（或点击“停止”）。", 409)
        run_id = _new_run_id()
        out_dir = OUT_DIR / run_id
        args = ["run", f"--question={question}", f"--out={out_dir}"]
        if fast:
            args += ["--fast"]
        else:
            args += [f"--sites={','.join(sites)}"]
        if mode == "followup" and parent_dir is not None:
            args += [f"--followup={parent_dir}"]
        if template:
            args += [f"--template={template}"]
        if tag:
            args += [f"--tag={tag}"]
        if with_sources:
            args += ["--with-sources"]
        if no_retry:
            args += ["--no-retry"]
        if caps.get("progress_flag"):
            args += ["--progress"]
        cmd = _hive_cmd(*args)
        active = _launch("ask", cmd, run_id, out_dir, out_dir / "run.log",
                         question, sites, parent=(parent_dir.name if parent_dir else None))
        actual = active["dir"].name
        return {
            "ok": True, "run_id": run_id, "dir": actual, "state": "running",
            "mode": mode, "fast": fast,
            "sites": [{"id": s, "name": names[s]} for s in sites],
            "parent": parent_dir.name if parent_dir else None,
            "message": "圆桌会谈已开始",
        }


CONVERGE_TIMEOUT_MIN = 10
CONVERGE_TIMEOUT_MAX = 1800


def _parse_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return False


def _parse_converge_timeout(v) -> int | None:
    """timeout 可省略；给了就必须是 10–1800 之间的整数秒（数字或数字字符串）。"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise WBError(f"超时时间必须是 {CONVERGE_TIMEOUT_MIN}–{CONVERGE_TIMEOUT_MAX} 之间的整数秒。")
    if isinstance(v, int):
        n = v
    elif isinstance(v, float) and v.is_integer():
        n = int(v)
    elif isinstance(v, str) and re.fullmatch(r"\d+", v.strip()):
        n = int(v.strip())
    else:
        raise WBError(f"超时时间必须是 {CONVERGE_TIMEOUT_MIN}–{CONVERGE_TIMEOUT_MAX} 之间的整数秒。")
    if n < CONVERGE_TIMEOUT_MIN or n > CONVERGE_TIMEOUT_MAX:
        raise WBError(f"超时时间必须在 {CONVERGE_TIMEOUT_MIN}–{CONVERGE_TIMEOUT_MAX} 秒之间。")
    return n


def api_converge(body: dict) -> dict:
    """协同收敛：POST /api/converge → spawn `cloudnest.py converge ...`。

    目录由 cloudnest 自己 unique_dir 建（out/<ts>-converge/，冲突时 -2/-3），
    这里复用的 spawn/日志/进程管理与 /api/ask 完全一致，只是日志先落在 out/ 根下，
    _monitor 结束后收进运行目录。
    """
    global _ACTIVE
    question = body.get("question")
    if not isinstance(question, str) or not question.strip():
        raise WBError("问题不能为空，先写点什么吧。")
    question = question.strip()
    if len(question) > 20000:
        raise WBError("问题太长了（上限约 20000 字），请精简后再发送。")

    cfg = site_config()
    names = {c["id"]: c["name"] for c in cfg}
    configured = {c["id"] for c in cfg if c.get("configured", True)}
    fast = _parse_bool(body.get("fast"))
    raw_sites = body.get("sites")
    if isinstance(raw_sites, str):
        raw_sites = [s.strip() for s in raw_sites.split(",") if s.strip()]
    if fast:
        # 快问：cloudnest 的 --fast 只问 sites.json 里 fast=true 的站（与 --sites 互斥），
        # 请求里的 sites 不生效；给了只做 id 合法性校验。
        if isinstance(raw_sites, list):
            for s in raw_sites:
                sid = str(s).strip()
                if sid and sid not in names:
                    raise WBError(f"未知站点：{sid}")
        sites = fast_site_ids()
        if not sites:
            raise WBError("sites.json 里还没有 fast=true 的站点，无法快问（给站点加 \"fast\": true，或取消勾选「快问」）。")
    else:
        if raw_sites is None or raw_sites == []:
            raw_sites = default_site_ids() or [c["id"] for c in cfg if c.get("configured", True)]
        if not isinstance(raw_sites, list):
            raise WBError("sites 必须是站点 ID 列表（或逗号分隔的字符串）。")
        sites = []
        for s in raw_sites:
            sid = str(s).strip()
            if not sid:
                continue
            if sid not in names:
                raise WBError(f"未知站点：{sid}")
            if sid not in configured:
                raise WBError(f"站点 {names[sid]} 还没在 sites.json 里配置好，暂时不能上场。")
            if sid not in sites:
                sites.append(sid)
        if not sites:
            raise WBError("至少选择一个站点（席位）。")

    skip_critique = _parse_bool(body.get("skip_critique"))
    keep_raw = _parse_bool(body.get("keep_raw"))
    timeout = _parse_converge_timeout(body.get("timeout"))
    tag = str(body.get("tag") or "").strip()[:60]
    judge = str(body.get("judge") or "").strip()
    if judge:
        if judge not in names:
            raise WBError(f"未知的主站：{judge}")
        if judge not in configured:
            raise WBError(f"主站 {names[judge]} 还没在 sites.json 里配置好，暂不能担任主站。")
        if judge not in sites:
            if fast:
                raise WBError(f"快问模式下主站必须是 sites.json 里 fast=true 的站点，{names[judge]} 不在其中。")
            raise WBError(f"主站 {names[judge]} 必须在已选席位里（sites）。")

    caps = hive_caps()
    if not caps.get("hive_ok"):
        raise WBError("cloudnest.py 还没就绪（找不到或无法解析），请确认程序目录完整。", 500)
    if caps.get("converge") is False:
        raise WBError("当前 cloudnest.py 还不支持协同收敛（未检测到 converge 子命令），请更新 cloudnest.py 后再试。")
    if fast and not caps.get("converge_fast"):
        raise WBError("当前 cloudnest.py 的 converge 还不支持快问（未检测到 --fast），请更新 cloudnest.py 后再试。")
    if judge and not caps.get("converge_judge"):
        raise WBError("当前 cloudnest.py 的 converge 还不支持指定主站（未检测到 --judge），请更新 cloudnest.py 后再试。")
    if skip_critique and not caps.get("converge_skip_critique"):
        raise WBError("当前 cloudnest.py 的 converge 还不支持跳过互评（未检测到 --skip-critique），请更新 cloudnest.py 后再试。")

    with _WRITE_LOCK:
        live = _active_alive()
        if live is not None:
            raise WBError("圆桌正在会谈中，请等这一轮结束（或点击“停止”）。", 409)
        run_id = _new_run_id()
        expected_dir = OUT_DIR / f"{run_id}-converge"  # 仅作别名/预期目录；真实目录由 cloudnest unique_dir 建
        log_path = OUT_DIR / f"{run_id}-converge.log"
        caps = hive_caps()
        args = ["converge", f"--question={question}"]
        if caps.get("converge_out"):
            # 让 cloudnest 直接写预期目录，避免跨秒时 cloudnest 自建 <ts+1>-converge 与预期 id 错位
            args += [f"--out={expected_dir}"]
        if fast:
            args += ["--fast"]
        else:
            args += [f"--sites={','.join(sites)}"]
        if timeout is not None:
            args += [f"--timeout={timeout}"]
        if judge:
            args += [f"--judge={judge}"]
        if skip_critique:
            args += ["--skip-critique"]
        if tag:
            args += [f"--tag={tag}"]
        if keep_raw:
            args += ["--keep-raw"]
        cmd = _hive_cmd(*args)
        active = _launch("converge", cmd, run_id, expected_dir, log_path,
                         question, sites, make_out_dir=False)
        actual = active["dir"].name
        # id 与 out/ 目录名、/api/runs 的 id 保持同一口径（<ts>-converge / -converge-2），
        # 重启后拿这个 id 也能被 resolve_dir/_safe_id 解析到结果目录。
        return {
            "ok": True, "id": actual, "run_id": actual, "dir": actual, "started": True,
            "state": "running", "mode": "converge",
            "sites": [{"id": s, "name": names[s]} for s in sites],
            "fast": fast, "judge": judge or None, "skip_critique": skip_critique,
            "timeout": timeout,
            "message": "协同收敛已开始",
        }


def api_retry(body: dict) -> dict:
    d = resolve_dir(str(body.get("dir") or ""))
    if d is None or not (d / "result.json").is_file():
        raise WBError("找不到这一轮结果，无法重试。", 404)
    data = _read_json(d / "result.json") or {}
    results = data.get("results") if isinstance(data.get("results"), list) else []
    names = _site_name_map()
    failed = [str(r.get("site")) for r in results
              if isinstance(r, dict) and (r.get("status") or "") != "ok" and r.get("site")]
    if not failed:
        raise WBError("这一轮全部站点都成功了，没有需要重试的站点。")
    caps = hive_caps()
    if not caps.get("hive_ok"):
        raise WBError("cloudnest.py 还没就绪，无法重试。", 500)
    if caps.get("retry_sub"):
        args = ["retry", str(d)]
    elif caps.get("retry_flag"):
        args = ["run", f"--retry={d}"]
    else:
        raise WBError("当前 cloudnest.py 还不支持重试（未检测到 retry 子命令或 --retry），请更新 cloudnest.py 后再试。")

    with _WRITE_LOCK:
        live = _active_alive()
        if live is not None:
            raise WBError("圆桌正在会谈中，请等这一轮结束（或点击“停止”）后再重试。", 409)
        active = _launch("retry", _hive_cmd(*args), d.name, d, d / "retry.log",
                         str(data.get("question") or ""), failed, parent=None)
        return {
            "ok": True, "run_id": d.name, "dir": d.name, "state": "running",
            "sites": [{"id": s, "name": names.get(s, s)} for s in failed],
            "message": "正在重试失败的站点：" + "、".join(names.get(s, s) for s in failed),
        }


def api_stop() -> dict:
    with _STATE_LOCK:
        a = _ACTIVE
        live = a is not None and a["proc"].poll() is None
        if live:
            a["stopped"] = True
            proc = a["proc"]
            rid = a["run_id"]
    if not live:
        return {"ok": False, "stopped": False, "message": "当前没有正在进行的会谈。"}
    _kill_proc_tree(proc)
    _log(f"已停止 {rid}（pid={proc.pid}）")
    return {"ok": True, "stopped": True, "run_id": rid, "message": "已停止本轮会谈。"}


def _progress_payload(run_id: str) -> dict:
    rid = _safe_id(run_id)
    base = rid[:-len("-converge")] if rid.endswith("-converge") else rid
    # 子进程可能自己决定 out 目录（追问/重试）；先把别名刷新一遍再解析
    with _STATE_LOCK:
        a0 = _ACTIVE
    if a0 is not None and (a0.get("run_id") == rid
                           or (a0.get("kind") == "converge" and a0.get("run_id") == base)):
        try:
            _update_alias(a0)
        except Exception:
            pass
    d = resolve_dir(rid)
    with _STATE_LOCK:
        a = _ACTIVE
        alias = _ALIASES.get(rid) or _ALIASES.get(base)
        active_for = None
        if a is not None:
            ad = Path(a.get("dir") or "")
            if (a.get("run_id") == rid
                    or (a.get("kind") == "converge" and a.get("run_id") == base)
                    or (d is not None and ad == d)
                    or (a.get("kind") == "converge" and ad.name == rid)):
                active_for = {
                    "run_id": a["run_id"], "kind": a["kind"], "pid": a["proc"].pid,
                    "returncode": a["proc"].poll(), "started_at": _iso_from_ts(a["started"]),
                    "stopped": bool(a.get("stopped")), "sites": list(a.get("sites") or []),
                    "question": a.get("question") or "", "log": str(a.get("log") or ""),
                    "dir": ad.name,
                }
    running = bool(active_for and active_for["returncode"] is None)
    key = rid
    if d is not None and alias:
        key = alias

    out = {
        "ok": True, "run_id": rid,
        "dir": d.name if d is not None else ((active_for or {}).get("dir") or rid),
        "state": "unknown", "running": running, "results": [], "sites": [],
        "total_elapsed": None, "started_at": "", "question": "", "elapsed_now": None,
        "log_tail": "", "error": "", "process": active_for,
    }
    if d is None:
        if running and active_for:
            out.update({
                "state": "running", "question": active_for["question"],
                "sites": active_for["sites"],
                "results": [{"site": s, "name": _site_name_map().get(s, s), "phase": "queued",
                             "status": "", "elapsed": 0, "chars": 0, "end_reason": "", "error": ""}
                            for s in active_for["sites"]],
                "started_at": active_for["started_at"],
                "elapsed_now": round(time.time() - _ts_from_iso(active_for["started_at"]), 1),
                "log_tail": _tail_text(Path(active_for["log"])) if active_for.get("log") else "",
            })
        return out

    prog = _read_json(d / "progress.json")
    res = _read_json(d / "result.json")
    has_result = isinstance(res, dict)
    log_path = d / "run.log"
    retry_log = d / "retry.log"
    if active_for and active_for.get("kind") == "retry" and retry_log.is_file():
        log_path = retry_log
    elif (not log_path.is_file()) and retry_log.is_file():
        log_path = retry_log
    elif (not log_path.is_file()) and active_for and active_for.get("log"):
        # 协同收敛：目录刚建好、日志还没收进 run.log 时，先读 active 里记录的外部日志
        cand_log = Path(active_for["log"])
        if cand_log.is_file():
            log_path = cand_log

    if isinstance(prog, dict):
        results = prog.get("results") if isinstance(prog.get("results"), list) else []
        out.update({
            "results": results,
            "sites": prog.get("sites") if isinstance(prog.get("sites"), list) else [],
            "total_elapsed": prog.get("total_elapsed"),
            "started_at": prog.get("started_at") or "",
            "question": prog.get("question") or "",
            "state": prog.get("state") or "running",
        })
    else:
        out["results"] = []
        out["sites"] = []

    if running and active_for:
        out["state"] = "running"
        out["started_at"] = out["started_at"] or active_for["started_at"]
        if not out["question"]:
            out["question"] = active_for["question"]
        if not out["results"]:
            # cloudnest 没写/还没来得及写 progress.json：用已知信息兜底
            names = _site_name_map()
            phase = "generating" if active_for["kind"] == "retry" else "queued"
            out["results"] = [
                {"site": s, "name": names.get(s, s), "phase": phase, "status": "",
                 "elapsed": 0, "chars": 0, "end_reason": "", "error": ""}
                for s in active_for["sites"]
            ]
            out["sites"] = list(active_for["sites"])
        out["elapsed_now"] = round(max(0.0, time.time() - active_for["started_at_raw"]), 1) \
            if "started_at_raw" in active_for else None
    else:
        # 非运行中
        if isinstance(prog, dict) and out["state"] == "done":
            pass
        elif isinstance(prog, dict) and out["state"] == "stopped":
            out["error"] = out.get("error") or "本轮会谈已被手动停止。"
        elif active_for:
            if has_result:
                out["state"] = "done"
            elif active_for.get("stopped"):
                out["state"] = "stopped"
                out["error"] = "本轮会谈已被手动停止。"
            elif active_for.get("returncode") is not None:
                out["state"] = "error"
                out["error"] = f"cloudnest 进程提前退出（退出码 {active_for['returncode']}），未生成结果。"
            else:
                out["state"] = "done" if has_result else "error"
                out["error"] = "" if has_result else "cloudnest 进程未生成结果。"
        elif has_result:
            out["state"] = "done"
            if not out["question"]:
                out["question"] = str(res.get("question") or "")
            if out["total_elapsed"] is None:
                te = res.get("total_elapsed")
                if isinstance(te, (int, float)):
                    out["total_elapsed"] = te
            if not out["results"]:
                summary = compute_summary(res)
                out["results"] = [
                    {"site": s["site"], "name": s["name"], "phase": "done", "status": s["status"],
                     "elapsed": s["elapsed"] or 0, "chars": s["chars"],
                     "end_reason": s["end_reason"], "error": s["error"]}
                    for s in summary["sites"]
                ]
                out["sites"] = [s["site"] for s in summary["sites"]]
        else:
            if isinstance(prog, dict) and out["state"] == "running":
                # progress.json 还停在 running，但进程已不在：多半是被中断
                out["state"] = "error"
                out["error"] = "本轮没有正在运行的 cloudnest 进程，也没有生成结果（可能被中断）。"
            else:
                out["state"] = "unknown"
    if not out["question"] and has_result:
        out["question"] = str(res.get("question") or "")
    if log_path.is_file():
        out["log_tail"] = _tail_text(log_path, 2500)
    if not out["total_elapsed"] and has_result and isinstance(res.get("total_elapsed"), (int, float)):
        out["total_elapsed"] = res.get("total_elapsed")
    return out


def _iso_from_ts(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")


def _ts_from_iso(s: str) -> float:
    try:
        return _dt.datetime.fromisoformat(str(s)).timestamp()
    except Exception:
        return time.time()


# --------------------------------------------------------------------------
# 导出 / 下载 / 打开
# --------------------------------------------------------------------------

def _load_report():
    try:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        import importlib
        rep = sys.modules.get("report")
        if rep is None:
            rep = importlib.import_module("report")
        return rep
    except Exception:
        return None


def _demote_headings(text: str) -> str:
    out = []
    in_fence = False
    for line in (text or "").split("\n"):
        if re.match(r"^\s*```", line):
            in_fence = not in_fence
            out.append(line)
            continue
        if not in_fence:
            m = re.match(r"^(#{1,5})(\s+.*)$", line)
            if m:
                line = "####" + m.group(2)
        out.append(line)
    return "\n".join(out)


def _esc(s) -> str:
    return _html.escape(str(s if s is not None else ""), quote=True)


def _md_inline(text: str) -> str:
    codes = []

    def _stash(m):
        codes.append(m.group(1))
        return "\x01%d\x01" % (len(codes) - 1)

    t = re.sub(r"`([^`\n]+)`", _stash, text or "")
    t = _esc(t)

    def _link(m):
        label, url = m.group(1), m.group(2)
        u = _html.unescape(url).strip()
        if re.match(r"^(https?://|mailto:)", u, re.I):
            return f'<a href="{_esc(u)}" target="_blank" rel="noopener noreferrer">{label}</a>'
        return m.group(0)

    t = re.sub(r"\[([^\]]{1,160})\]\(([^)\s]{1,600})\)", _link, t)
    t = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"<em>\1</em>", t)
    for i, c in enumerate(codes):
        t = t.replace("\x01%d\x01" % i, f"<code>{_esc(c)}</code>")
    return t


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _md_to_html(text: str) -> str:
    """极简、安全（先转义）的 Markdown -> HTML，用于内置导出兜底。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    n = len(lines)
    out = []
    i = 0
    sep_re = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
    while i < n:
        line = lines[i]
        if re.match(r"^\s*```", line):
            i += 1
            buf = []
            while i < n and not re.match(r"^\s*```", lines[i]):
                buf.append(lines[i])
                i += 1
            if i < n:
                i += 1
            out.append(f'<pre class="code"><code>{_esc(chr(10).join(buf))}</code></pre>')
            continue
        if not line.strip():
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            lv = len(m.group(1))
            out.append(f"<h{lv}>{_md_inline(m.group(2).strip())}</h{lv}>")
            i += 1
            continue
        if re.match(r"^\s*([-*_])\s*(?:\1\s*){2,}$", line):
            out.append("<hr>")
            i += 1
            continue
        if "|" in line and i + 1 < n and sep_re.match(lines[i + 1]):
            heads = _split_table_row(line)
            i += 2
            rows = []
            while i < n and "|" in lines[i] and lines[i].strip():
                rows.append(_split_table_row(lines[i]))
                i += 1
            th = "".join(f"<th>{_md_inline(c)}</th>" for c in heads)
            body = "".join("<tr>" + "".join(f"<td>{_md_inline(c)}</td>" for c in r) + "</tr>" for r in rows)
            out.append(f'<div class="tbl-wrap"><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>')
            continue
        if line.lstrip().startswith(">"):
            buf = []
            while i < n and lines[i].lstrip().startswith(">"):
                buf.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            out.append("<blockquote>" + _md_to_html("\n".join(buf)) + "</blockquote>")
            continue
        lm = re.match(r"^\s*([-*+]|\d+[.)、])\s+", line)
        if lm:
            ordered = bool(re.match(r"^\s*\d+[.)、]\s+", line))
            items = []
            while i < n:
                mm = re.match(r"^\s*([-*+]|\d+[.)、])\s+(.*)$", lines[i])
                if not mm:
                    break
                parts = [mm.group(2)]
                i += 1
                while i < n and lines[i].strip() and not re.match(r"^\s*([-*+]|\d+[.)、])\s+", lines[i]) \
                        and not lines[i].lstrip().startswith(("#", "```", ">")):
                    parts.append(lines[i].strip())
                    i += 1
                items.append("<li>" + _md_inline("\n".join(parts)).replace("\n", "<br>") + "</li>")
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue
        para = [line]
        i += 1
        while i < n and lines[i].strip() and not re.match(r"^(#{1,6}\s|```|>)", lines[i]) \
                and not re.match(r"^\s*([-*+]|\d+[.)、])\s+", lines[i]) \
                and not (i + 1 < n and "|" in lines[i] and sep_re.match(lines[i + 1])):
            para.append(lines[i])
            i += 1
        out.append("<p>" + _md_inline("\n".join(para)).replace("\n", "<br>") + "</p>")
    return "\n".join(out)


def _render_md(data: dict, summary: dict | None = None) -> str:
    summary = summary or compute_summary(data)
    L = []
    L.append("# 云巢智协 · 多AI圆桌会谈")
    L.append("")
    L.append(f"- 时间：{data.get('time') or ''}")
    if data.get("tag"):
        L.append(f"- 标签：{data['tag']}")
    L.append(f"- 模式：{'追问' if (data.get('mode') or 'ask') == 'followup' else '提问'}"
             + (f"（上一轮：{data.get('parent')}）" if data.get('parent') else ""))
    L.append(f"- 问题：{data.get('question') or ''}")
    L.append(f"- 成功：{summary['ok_count']}/{summary['total']}　总耗时：{summary['total_elapsed'] if summary['total_elapsed'] is not None else '—'}s　总字数：{summary['total_chars']}")
    L.append("")
    L.append("## 状态表")
    L.append("")
    L.append("| 站点 | 状态 | 用时(s) | 字数 | 截断 | 重试 | 来源数 |")
    L.append("| --- | --- | --- | --- | --- | --- | --- |")
    for s in summary["sites"]:
        L.append(f"| {s['name']} | {s['status_label']} | {s['elapsed'] if s['elapsed'] is not None else '—'} | {s['chars']} | "
                 f"{'是' if s['truncated'] else '否'} | {s['attempts']} | {len(s['sources'])} |")
    L.append("")
    L.append("## 速览")
    L.append("")
    L.append("- 字数：" + "；".join(f"{s['name']} {s['chars']} 字" for s in summary["sites"]))
    st = summary["structure"]
    L.append("- 结构：" + "；".join(
        f"{s['name']} 表格 {st.get(s['site'], {}).get('table', 0)} / 代码 {st.get(s['site'], {}).get('code', 0)} / 列表 {st.get(s['site'], {}).get('list', 0)}"
        for s in summary["sites"]))
    sim = summary["similarity"]
    if sim["names"]:
        L.append("- 相似度矩阵（字符 bigram Jaccard）：")
        L.append("")
        L.append("| | " + " | ".join(sim["names"]) + " |")
        L.append("| --- | " + " | ".join("---" for _ in sim["names"]) + " |")
        for i, nm in enumerate(sim["names"]):
            L.append(f"| {nm} | " + " | ".join(f"{sim['matrix'][i][j]:.2f}" for j in range(len(sim["names"]))) + " |")
        L.append("")
    L.append("## 各站回答")
    L.append("")
    for r in data.get("results") or []:
        if not isinstance(r, dict):
            continue
        s = next((x for x in summary["sites"] if x["site"] == r.get("site")), None)
        L.append(f"## {r.get('name') or r.get('site')}")
        L.append("")
        if s:
            L.append(f"> 状态：{s['status_label']}　用时：{s['elapsed'] if s['elapsed'] is not None else '—'}s　字数：{s['chars']}"
                     + (f"　截断：是" if s["truncated"] else "")
                     + (f"　重试：{s['attempts']} 次" if s["attempts"] > 1 else ""))
            if s["conversation_url"]:
                L.append(f"> 原对话：{s['conversation_url']}")
            L.append("")
        ans = r.get("answer") or ""
        if ans.strip():
            L.append(_demote_headings(ans))
        else:
            L.append(f"（无回答）{(r.get('error') or '').strip()}")
        L.append("")
        srcs = r.get("sources") if isinstance(r.get("sources"), list) else []
        if srcs:
            L.append("### 来源")
            L.append("")
            for k, src in enumerate(srcs, 1):
                if isinstance(src, dict) and src.get("href"):
                    L.append(f"{k}. [{src.get('title') or src.get('href')}]({src.get('href')})")
            L.append("")
    L.append("---")
    L.append("")
    L.append("由云巢智协导出；语义共识/分歧请由会话里的 AI 读结果补充。")
    L.append("")
    return "\n".join(L)


_FALLBACK_CSS = """
:root{--bg:#0f0e0c;--card:#1a1815;--line:#2d2921;--text:#f1ece1;--muted:#a79f8f;--amber:#f5b942;--amber2:#e09b2d;--ok:#5fd38d;--bad:#f07167;--warn:#f5b942}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif;line-height:1.75;font-size:15px}
.wrap{max-width:980px;margin:0 auto;padding:36px 22px 60px}
.hero{border-bottom:1px solid var(--line);padding-bottom:22px;margin-bottom:26px}
.brand{color:var(--amber);font-weight:700;letter-spacing:2px;font-size:13px;text-transform:uppercase}
h1{font-size:24px;line-height:1.45;margin:12px 0 10px;font-weight:700}
.meta{color:var(--muted);font-size:13px;display:flex;flex-wrap:wrap;gap:6px 16px}
.meta b{color:var(--text);font-weight:600}
.chip{display:inline-block;padding:1px 9px;border:1px solid var(--line);border-radius:99px;font-size:12px;color:var(--muted)}
.chip.amber{color:var(--amber);border-color:rgba(245,185,66,.4);background:rgba(245,185,66,.08)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:20px 0 26px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.card .k{color:var(--muted);font-size:12px;margin-bottom:4px}
.card .v{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}
.card .v small{font-size:12px;color:var(--muted);font-weight:400;margin-left:2px}
h2{font-size:17px;margin:30px 0 12px;padding-left:12px;border-left:3px solid var(--amber)}
.tbl-wrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px;margin:10px 0}
th,td{border:1px solid var(--line);padding:7px 10px;text-align:left}
th{background:#211e19;color:var(--amber);font-weight:600}
.answer{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px 24px;margin:14px 0 26px}
.answer h2{font-size:17px;margin:0 0 8px;border:0;padding:0}
.answer .sub{color:var(--muted);font-size:12.5px;margin-bottom:14px;display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center}
.answer .sub a{color:var(--amber)}
.answer h3,.answer h4{font-size:15.5px;margin:20px 0 8px;color:#fff2d6}
.answer p{margin:9px 0}
.answer ul,.answer ol{padding-left:24px;margin:8px 0}
.answer li{margin:3px 0}
.answer code{background:#26231d;border:1px solid #38342b;border-radius:5px;padding:1px 5px;font-family:Consolas,"Cascadia Code",monospace;font-size:.9em}
.answer pre.code{background:#12110f;border:1px solid #2d2921;border-radius:10px;padding:14px 16px;overflow-x:auto;font-size:13px;line-height:1.6}
.answer pre.code code{background:none;border:0;padding:0}
.answer blockquote{margin:10px 0;padding:6px 14px;border-left:3px solid var(--amber);background:rgba(245,185,66,.06);color:#d9d2c2;border-radius:0 8px 8px 0}
.answer a{color:var(--amber)}
.answer hr{border:0;border-top:1px solid var(--line);margin:18px 0}
.srcs{margin-top:16px;padding-top:12px;border-top:1px dashed var(--line);font-size:13px}
.srcs a{color:var(--amber);word-break:break-all}
.fail{color:#f2a7a1;background:rgba(240,113,103,.08);border:1px solid rgba(240,113,103,.35);border-radius:10px;padding:10px 14px;font-size:13px;margin-top:8px}
.note{color:var(--muted);font-size:12px;margin-top:8px}
footer{margin-top:36px;padding-top:16px;border-top:1px solid var(--line);color:var(--muted);font-size:12px}
@media(max-width:640px){.wrap{padding:22px 14px 40px}.answer{padding:16px}}
"""


def _render_html(data: dict, summary: dict | None = None) -> str:
    summary = summary or compute_summary(data)
    q = data.get("question") or ""
    meta_bits = [f"时间：<b>{_esc(data.get('time') or '—')}</b>",
                 f"成功：<b>{summary['ok_count']}/{summary['total']}</b>",
                 f"总耗时：<b>{summary['total_elapsed'] if summary['total_elapsed'] is not None else '—'}s</b>",
                 f"总字数：<b>{summary['total_chars']}</b>"]
    if data.get("tag"):
        meta_bits.append(f"标签：<span class='chip amber'>{_esc(data['tag'])}</span>")
    if (data.get("mode") or "ask") == "followup":
        meta_bits.append(f"<span class='chip amber'>追问</span>")
    parts = []
    parts.append('<header class="hero"><div class="brand">云巢智协 · AI 圆桌会谈</div>'
                 f'<h1>{_esc(q)}</h1><div class="meta">{"".join(meta_bits)}</div></header>')
    cards = [
        ("成功席位", f"{summary['ok_count']}<small> / {summary['total']}</small>"),
        ("总耗时", f"{summary['total_elapsed'] if summary['total_elapsed'] is not None else '—'}<small> s</small>"),
        ("总字数", f"{summary['total_chars']}<small> 字</small>"),
        ("来源", f"{summary['sources_count']}<small> 条</small>"),
    ]
    parts.append('<div class="cards">' + "".join(
        f'<div class="card"><div class="k">{k}</div><div class="v">{v}</div></div>' for k, v in cards) + "</div>")

    # 状态表
    rows = "".join(
        f"<tr><td>{_esc(s['name'])}</td><td>{_esc(s['status_label'])}</td>"
        f"<td>{s['elapsed'] if s['elapsed'] is not None else '—'}</td><td>{s['chars']}</td>"
        f"<td>{'是' if s['truncated'] else '否'}</td><td>{s['attempts']}</td><td>{len(s['sources'])}</td></tr>"
        for s in summary["sites"])
    parts.append("<h2>状态表</h2><div class='tbl-wrap'><table><thead><tr><th>站点</th><th>状态</th><th>用时(s)</th>"
                 "<th>字数</th><th>截断</th><th>重试</th><th>来源数</th></tr></thead><tbody>" + rows + "</tbody></table></div>")

    # 速览
    st = summary["structure"]
    rows = "".join(
        f"<tr><td>{_esc(s['name'])}</td><td>{s['chars']}</td><td>{st.get(s['site'], {}).get('table', 0)}</td>"
        f"<td>{st.get(s['site'], {}).get('code', 0)}</td><td>{st.get(s['site'], {}).get('list', 0)}</td></tr>"
        for s in summary["sites"])
    parts.append("<h2>速览</h2><div class='tbl-wrap'><table><thead><tr><th>站点</th><th>字数</th><th>表格</th><th>代码块</th>"
                 "<th>列表项</th></tr></thead><tbody>" + rows + "</tbody></table></div>")
    sim = summary["similarity"]
    if len(sim["names"]) >= 2:
        head = "".join(f"<th>{_esc(n)}</th>" for n in sim["names"])
        body = ""
        for i, nm in enumerate(sim["names"]):
            body += f"<tr><td>{_esc(nm)}</td>" + "".join(
                f"<td>{sim['matrix'][i][j]:.2f}</td>" for j in range(len(sim["names"]))) + "</tr>"
        parts.append("<div class='tbl-wrap'><table><thead><tr><th>相似度</th>" + head + "</tr></thead><tbody>" + body + "</tbody></table></div>")
        parts.append("<div class='note'>相似度为字符 bigram Jaccard 系数（0~1，越高越相似），仅作参考；语义共识/分歧请由会话里的 AI 阅读后补充。</div>")

    # 各站回答
    parts.append("<h2>各站回答</h2>")
    for r in data.get("results") or []:
        if not isinstance(r, dict):
            continue
        s = next((x for x in summary["sites"] if x["site"] == r.get("site")), None)
        name = r.get("name") or r.get("site") or ""
        sub = []
        if s:
            sub.append(f"<span>{_esc(s['status_label'])}</span>")
            sub.append(f"<span>用时 {s['elapsed'] if s['elapsed'] is not None else '—'}s</span>")
            sub.append(f"<span>{s['chars']} 字</span>")
            if s["truncated"]:
                sub.append("<span class='chip amber'>已截断</span>")
            if s["attempts"] > 1:
                sub.append(f"<span>重试 {s['attempts']} 次</span>")
            if s["conversation_url"]:
                u = _esc(s["conversation_url"])
                sub.append(f"<a href=\"{u}\" target=\"_blank\" rel=\"noopener noreferrer\">原对话 ↗</a>")
        parts.append(f'<section class="answer"><h2>{_esc(name)}</h2><div class="sub">{"".join(sub)}</div>')
        ans = r.get("answer") or ""
        if ans.strip():
            parts.append(_md_to_html(ans))
        else:
            err = (r.get("error") or "没有抓到回答").strip()
            parts.append(f'<div class="fail">{_esc(err)}</div>')
        srcs = r.get("sources") if isinstance(r.get("sources"), list) else []
        if srcs:
            items = "".join(
                f'<li><a href="{_esc(x.get("href"))}" target="_blank" rel="noopener noreferrer">{_esc(x.get("title") or x.get("href"))}</a></li>'
                for x in srcs if isinstance(x, dict) and x.get("href"))
            parts.append(f'<div class="srcs"><b>来源</b><ol>{items}</ol></div>')
        parts.append("</section>")

    parts.append('<footer>由云巢智协导出 · 语义共识/分歧请由会话里的 AI 读结果补充，本报告不做自动评分。</footer>')
    shell = Template("""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>$title</title><style>$css</style></head>
<body><div class="wrap">$body</div></body></html>""")
    return shell.safe_substitute(title=_esc("云巢智协 · " + q[:40]), css=_FALLBACK_CSS, body="\n".join(parts))


def _export_candidates(d: Path, fmt: str) -> list[Path]:
    if fmt == "zip":
        cands = [d / "result.zip", d / f"{d.name}.zip", OUT_DIR / f"{d.name}.zip",
                 OUT_DIR / f"{d.name}-云巢智协.zip", OUT_DIR / "result.zip"]
        try:
            cands += sorted(d.glob("*.zip"))
        except OSError:
            pass
        return cands
    ext = "html" if fmt == "html" else "md"
    return [d / f"result.{ext}", d / f"{d.name}.{ext}", OUT_DIR / f"{d.name}.{ext}"]


def _fallback_export(d: Path, data: dict, fmt: str) -> Path:
    summary = compute_summary(data)
    if fmt == "md":
        p = d / "result.md"
        if not p.is_file() or p.stat().st_size == 0:
            p.write_text(_render_md(data, summary), encoding="utf-8")
        return p
    if fmt == "html":
        p = d / "result.html"
        p.write_text(_render_html(data, summary), encoding="utf-8")
        return p
    # zip
    md_p = _fallback_export(d, data, "md")
    html_p = _fallback_export(d, data, "html")
    zp = d / "result.zip"
    names = ["result.json", "result.md", "result.html", "run.log", "retry.log", "progress.json"]
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
        for nm in names:
            f = d / nm
            if f.is_file() and f.stat().st_size >= 0:
                zf.write(f, arcname=f"{d.name}/{nm}")
    return zp


def export_run_dir(d: Path, fmt: str) -> dict:
    fmt = (fmt or "html").strip().lower()
    if fmt not in ("html", "md", "zip"):
        raise WBError("导出格式只支持 html、md、zip。")
    data = _read_json(d / "result.json")
    if not isinstance(data, dict):
        raise WBError("这一轮还没有 result.json，无法导出。", 404)
    path = None
    via = ""
    if fmt in ("html", "md"):
        existing = d / ("result.html" if fmt == "html" else "result.md")
        if existing.is_file() and existing.stat().st_size > 0:
            path, via = existing, "existing"
    cands = _export_candidates(d, fmt)
    before = {}
    for c in cands:
        try:
            before[c] = c.stat().st_mtime
        except OSError:
            before[c] = 0.0

    if path is None:
        rep = _load_report()
        if rep is not None and hasattr(rep, "export_run"):
            try:
                p = rep.export_run(str(d), fmt)
                if p:
                    p = Path(p)
                    if not p.is_absolute():
                        p = (d / p) if (d / p).exists() else (BASE / p)
                    if p.is_file():
                        path, via = p, "report"
            except Exception as e:
                _log(f"report.export_run({fmt}) 失败，回退内置导出：{e}")
    if path is None and hive_caps().get("export_sub"):
        try:
            r = subprocess.run(_hive_cmd("export", str(d), "--format", fmt), cwd=str(BASE),
                               capture_output=True, timeout=45, env=_env_for_child(),
                               creationflags=CREATE_NO_WINDOW)
            changed = [c for c in _export_candidates(d, fmt)
                       if c.is_file() and c.stat().st_mtime > before.get(c, 0.0) + 1e-6]
            if changed:
                path = max(changed, key=lambda x: x.stat().st_mtime)
                via = "cloudnest"
            elif r.returncode != 0:
                _log("cloudnest export 失败：" + (r.stderr or b"").decode("utf-8", errors="replace")[-300:])
        except Exception as e:
            _log(f"cloudnest export 异常，回退内置导出：{e}")
    if path is None:
        path, via = _fallback_export(d, data, fmt), "builtin"

    # 导出物落在 out 根目录且名字以 run 目录名开头之外时，复制进 run 目录便于下载
    path = Path(path)
    if path.parent != d and not (path.parent == OUT_DIR and path.name.startswith(d.name)):
        target = d / ("result." + ("zip" if fmt == "zip" else fmt))
        try:
            shutil.copy2(path, target)
            path = target
        except Exception:
            pass
    file = path.name
    return {
        "ok": True, "format": fmt, "dir": d.name, "file": file, "path": str(path), "via": via,
        "download": "/api/download?dir=" + urllib.parse.quote(d.name) + "&file=" + urllib.parse.quote(file),
    }


def _download_file(dir_id: str, file: str) -> Path | None:
    d = resolve_dir(dir_id)
    if d is None:
        return None
    name = _safe_id(file)
    if not name:
        name = os.path.basename(str(file or ""))
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return None
    p = d / name
    try:
        if p.is_file():
            p.resolve().relative_to(d.resolve())
            return p
    except Exception:
        pass
    p2 = OUT_DIR / name
    try:
        if p2.is_file() and name.startswith(d.name + "."):
            p2.resolve().relative_to(OUT_DIR.resolve())
            return p2
    except Exception:
        pass
    return None


def reload_runs() -> list[dict]:
    return scan_runs()


def open_in_os(path: Path) -> bool:
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True
        webbrowser.open(path.as_uri())
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# HTTP 层
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "CloudNest/" + VERSION
    protocol_version = "HTTP/1.1"
    verbose = False

    # ---- 基础响应 ----
    def log_message(self, fmt, *args):
        if self.verbose:
            sys.stderr.write("[http] %s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        try:
            ck = getattr(self, "_auth_cookie", None)
            if ck and "Set-Cookie" not in (extra or {}):
                extra = dict(extra or {})
                extra["Set-Cookie"] = ck
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, obj, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _err(self, message: str, status: int = 400, **extra):
        obj = {"ok": False, "error": message}
        obj.update(extra)
        self._json(obj, status)

    def _body_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return {}
        if n > 2 * 1024 * 1024:
            raise WBError("请求体过大。", 413)
        raw = self.rfile.read(n)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            raise WBError("请求体不是合法的 JSON。")
        if not isinstance(obj, dict):
            raise WBError("请求体必须是 JSON 对象。")
        return obj

    # ---- 访问口令（v2.6 手机端） ----
    def _auth_ok(self, qs: dict | None, path: str) -> bool:
        """校验访问口令；未启用口令时直接放行。通过 ?k= / X-Auth-Token / Cookie 任一种。"""
        self._auth_cookie = None
        if not AUTH_ENABLED:
            return True
        val = ""
        if qs:
            val = (qs.get("k") or [""])[0]
        if not val:
            val = self.headers.get("X-Auth-Token") or ""
        if not val:
            m = re.search(r"(?:^|;\s*)cn_auth=([^;]+)", self.headers.get("Cookie") or "")
            if m:
                val = urllib.parse.unquote(m.group(1))
        if val and token_matches(val):
            if val == AUTH_TOKEN:
                self._auth_cookie = auth_cookie_header()
            return True
        if path in _PUBLIC_PATHS:
            return True
        if path.startswith("/api/"):
            self._err("需要访问口令：请用手机扫码，或带 ?k=口令 打开。", 401, need_auth=True)
        else:
            body = _auth_page_html(error=bool(val) or bool(qs and (qs.get("k") or [""])[0]))
            self._send(401, body.encode("utf-8"), "text/html; charset=utf-8")
        return False

    def _base_url(self) -> str:
        """当前请求对应的基地址（手机能从外面点开的那个）。"""
        return _best_base_url(self.headers.get("Host"))

    def _start_push_for(self, run_id: str) -> None:
        """一轮开始后，挂一个后台推送监控（没配通知渠道时是空操作）。"""
        try:
            if run_id:
                start_push_watcher(str(run_id), self._base_url())
        except Exception as e:
            _log(f"挂推送监控失败：{e}")

    # ---- 路由 ----
    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if not self._auth_ok(qs, path):
                return
            if path in ("/", "/index.html", "/ui", "/ui/"):
                self._serve_ui()
            elif path in ("/m", "/m.html"):
                self._serve_ui_file("m.html", "text/html; charset=utf-8")
            elif path == "/manifest.webmanifest":
                self._serve_ui_file("manifest.webmanifest", "application/manifest+json; charset=utf-8")
            elif path == "/sw.js":
                self._serve_ui_file("sw.js", "application/javascript; charset=utf-8")
            elif path in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"):
                self._serve_ui_file(path.lstrip("/"), "image/png")
            elif path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            elif path == "/api/ping":
                self._json({"ok": True, "app": APP_NAME, "version": VERSION})
            elif path == "/api/connect":
                self._json(api_connect(self.headers.get("Host")))
            elif path == "/api/status":
                force = (qs.get("refresh") or [""])[0] in ("1", "true", "yes")
                self._json(get_status(force=force))
            elif path == "/api/update-check":
                force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
                self._json(api_update_check(force=force))
            elif path == "/api/sites":
                self._json(api_sites_list())
            elif path == "/api/templates":
                self._json({"ok": True, "templates": list_templates(),
                            "enabled": bool(hive_caps().get("template"))})
            elif path == "/api/runs":
                rows = scan_runs()
                self._json({"ok": True, "runs": rows, "out_dir": str(OUT_DIR)})
            elif path.startswith("/api/run/"):
                self._handle_run(path[len("/api/run/"):])
            elif path.startswith("/api/result/"):
                self._handle_run(path[len("/api/result/"):])
            elif path.startswith("/api/progress/"):
                self._handle_progress(path[len("/api/progress/"):])
            elif path == "/api/download":
                self._handle_download(qs)
            elif path == "/api/open":
                self._handle_open(qs)
            elif path == "/api/log":
                self._handle_log(qs)
            elif path == "/api/stop":
                self._json(api_stop())
            elif path == "/api/export":
                d = resolve_dir(str((qs.get("dir") or [""])[0]))
                if d is None:
                    raise WBError("找不到这一轮结果。", 404)
                self._json(export_run_dir(d, (qs.get("format") or ["html"])[0]))
            else:
                self._err("接口不存在：" + path, 404)
        except WBError as e:
            self._err(e.message, e.status, **getattr(e, "extra", {}))
        except Exception as e:
            _log("GET 处理异常：" + traceback.format_exc())
            self._err(f"服务内部出错：{e}", 500)

    def do_POST(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            if not self._auth_ok(None, path):
                return
            body = self._body_json()
            if path == "/api/ask":
                res = api_ask(body)
                self._start_push_for(res.get("run_id") or "")
                self._json(res)
            elif path == "/api/converge":
                res = api_converge(body)
                self._start_push_for(res.get("run_id") or res.get("id") or "")
                self._json(res)
            elif path == "/api/push/test":
                self._json(api_push_test())
            elif path == "/api/sites/toggle":
                self._json(api_site_toggle(body))
            elif path == "/api/sites/remove":
                self._json(api_site_remove(body))
            elif path == "/api/sites/add":
                self._json(api_site_add(body))
            elif path == "/api/retry":
                res = api_retry(body)
                self._start_push_for(res.get("run_id") or "")
                self._json(res)
            elif path == "/api/stop":
                self._json(api_stop())
            elif path == "/api/export":
                d = resolve_dir(str(body.get("dir") or ""))
                if d is None:
                    raise WBError("找不到这一轮结果。", 404)
                self._json(export_run_dir(d, str(body.get("format") or "html")))
            else:
                self._err("接口不存在：" + path, 404)
        except WBError as e:
            self._err(e.message, e.status, **getattr(e, "extra", {}))
        except Exception as e:
            _log("POST 处理异常：" + traceback.format_exc())
            self._err(f"服务内部出错：{e}", 500)

    def do_HEAD(self):
        self.do_GET()

    # ---- 各接口 ----
    def _serve_ui(self):
        self._serve_ui_file("index.html", "text/html; charset=utf-8")

    def _serve_ui_file(self, name: str, ctype: str):
        try:
            data = (UI_FILE.parent / name).read_bytes()
        except OSError:
            self._err(f"找不到界面文件 ui/{name}，请确认程序目录完整。", 404)
            return
        self._send(200, data, ctype)

    def _handle_run(self, raw_id: str):
        rid = _safe_id(raw_id)
        d = resolve_dir(rid)
        if d is None:
            raise WBError("没有找到这一轮的结果（可能已被清理）。", 404)
        res = _read_json(d / "result.json")
        if not isinstance(res, dict):
            pp = _progress_payload(rid)
            raise WBError("这一轮还没有生成最终结果（可能正在运行或已中断）。", 404,
                          progress=pp,
                          log_tail=pp.get("log_tail") or _tail_text(d / "run.log") or _tail_text(d / "retry.log"))
        summary = compute_summary(res)
        md_path = d / "result.md"
        md_text = None
        if md_path.is_file():
            try:
                if md_path.stat().st_size <= 800 * 1024:
                    md_text = md_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                md_text = None
        prog = _read_json(d / "progress.json")
        log_text = _tail_text(d / "run.log") or _tail_text(d / "retry.log")
        if not log_text:
            with _STATE_LOCK:
                act = _ACTIVE
                if act is not None and act.get("log") and (Path(act.get("dir") or "") == d or act.get("run_id") == rid):
                    log_text = _tail_text(Path(act["log"]))
        self._json({
            "ok": True, "run_id": rid, "dir": d.name,
            "data": res, "computed": summary,
            "md": md_text,
            "progress": prog if isinstance(prog, dict) else None,
            "has_md": md_path.is_file(),
            "has_html": (d / "result.html").is_file(),
            "has_zip": (d / "result.zip").is_file() or (OUT_DIR / (d.name + ".zip")).is_file(),
            "log_tail": log_text,
        })

    def _handle_progress(self, raw_id: str):
        rid = _safe_id(raw_id)
        if not rid:
            raise WBError("run_id 无效。")
        self._json(_progress_payload(rid))

    def _handle_download(self, qs: dict):
        dir_id = (qs.get("dir") or [""])[0]
        file = (qs.get("file") or [""])[0]
        p = _download_file(dir_id, file)
        if p is None:
            raise WBError("文件不存在或不允许下载。", 404)
        ctype = "application/octet-stream"
        low = p.name.lower()
        if low.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        elif low.endswith(".md"):
            ctype = "text/markdown; charset=utf-8"
        elif low.endswith(".json"):
            ctype = "application/json; charset=utf-8"
        elif low.endswith(".zip"):
            ctype = "application/zip"
        elif low.endswith(".log"):
            ctype = "text/plain; charset=utf-8"
        try:
            data = p.read_bytes()
        except OSError:
            raise WBError("读取文件失败。", 500)
        try:
            ascii_name = p.name.encode("ascii", "ignore").decode("ascii") or "download"
            disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(p.name)}"
            self._send(200, data, ctype, {"Content-Disposition": disp})
        except Exception:
            pass

    def _handle_open(self, qs: dict):
        rid = (qs.get("dir") or [""])[0]
        target = (qs.get("target") or ["html"])[0]
        d = resolve_dir(rid)
        if d is None:
            raise WBError("找不到这一轮结果。", 404)
        if target == "folder":
            if not open_in_os(d):
                raise WBError("无法打开文件夹，请手动打开 out 目录。", 500)
            self._json({"ok": True, "opened": str(d), "target": "folder"})
            return
        if not (d / "result.html").is_file():
            export_run_dir(d, "html")
        p = d / "result.html"
        if not p.is_file():
            raise WBError("报告生成失败。", 500)
        if not open_in_os(p):
            raise WBError("无法调用系统打开报告，请用“导出 HTML”下载后查看。", 500)
        self._json({"ok": True, "opened": str(p), "target": "html"})

    def _handle_log(self, qs: dict):
        rid = (qs.get("dir") or [""])[0]
        d = resolve_dir(rid)
        if d is None:
            raise WBError("找不到这一轮。", 404)
        name = (qs.get("file") or ["run.log"])[0]
        if name not in ("run.log", "retry.log"):
            raise WBError("只能查看 run.log 或 retry.log。")
        p = d / name
        self._json({"ok": True, "dir": d.name, "file": name,
                    "tail": _tail_text(p, 8000) if p.is_file() else "",
                    "size": p.stat().st_size if p.is_file() else 0})


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# --------------------------------------------------------------------------
# 启动
# --------------------------------------------------------------------------

def find_edge() -> str | None:
    for p in EDGE_CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def open_browser_window(url: str) -> str:
    edge = find_edge()
    if edge:
        try:
            subprocess.Popen(
                [edge, f"--app={url}", "--window-size=1400,920", "--no-first-run", "--no-default-browser-check"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            )
            return f"Edge app 窗口（{edge}）"
        except Exception as e:
            _log(f"启动 Edge 失败，改用默认浏览器：{e}")
    try:
        webbrowser.open(url)
        return "默认浏览器"
    except Exception as e:
        return f"无法自动打开浏览器（{e}），请手动访问 {url}"


def _probe_existing(port: int) -> bool:
    """检查该端口上是否已有云巢智协在跑。"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=0.5) as r:
            obj = json.loads(r.read().decode("utf-8", errors="replace"))
            return isinstance(obj, dict) and obj.get("app") == APP_NAME
    except Exception:
        return False


def _print_banner(url: str, port: int, edge_note: str | None = None):
    line = "═" * 58
    print()
    print("╔" + line + "╗")
    print("║  云巢智协 · 云AI江湖  CloudNest v" + VERSION.ljust(24) + "║")
    print("╚" + line + "╝")
    print(f"  访问地址 : {url}")
    print(f"  程序目录 : {BASE}")
    print(f"  结果目录 : {OUT_DIR}")
    if edge_note:
        print(f"  已打开   : {edge_note}")
    if AUTH_ENABLED:
        info = _connect_urls()
        print(f"  访问口令 : {AUTH_TOKEN}   （手机连接时要输这个；本机打开已自动带上）")
        if info["lan_ips"]:
            print(f"  手机访问 : {info['mobile'][0]}")
            print(f"  或工作台 : {info['lan'][0]}")
            target = info["target"]
            qr = make_qr_ascii(target)
            if qr:
                print("  ── 手机扫码直连（二维码） ──")
                print(qr)
        else:
            print("  手机访问 : 没找到可用局域网 IP（可能没连 WiFi/热点）；连上后重新运行即可看到手机地址。")
        print("  · 手机与电脑连同一个 WiFi（或手机开热点给电脑连），扫上面二维码即可；")
        print("    人在外面：两台设备都装 Tailscale 并登录同一账号，手机用 http://<电脑Tailscale IP>:%d/m 打开。" % port)
        print("  · Windows 第一次可能会弹防火墙提示：勾选「专用网络」允许即可（公用网络不用勾）。")
        print("  · 公开 WiFi 下用完请关掉这个黑窗口；口令每次启动可重新生成。")
    else:
        print("  · 现在只监听了本机（127.0.0.1），手机连不上；要手机访问请用 启动云巢智协-手机访问.bat 启动。")
    print()
    print("  · 这个黑窗口是工作台的后台服务，请最小化、不要关闭；关闭后网页就失效了。")
    print("  · 首次使用前，如站点未登录：另开终端运行  python cloudnest.py login")
    print("  · 按 Ctrl+C 退出工作台。")
    print()


def main(argv=None) -> int:
    global OUT_DIR, CLOUDNEST_SCRIPT, UI_FILE, TEMPLATES_DIR, HOST, SERVER_PORT, AUTH_ENABLED, AUTH_TOKEN
    ap = argparse.ArgumentParser(description="云巢智协（CloudNest）· 云AI江湖 — 本地 Web 工作台")
    ap.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765，被占用自动顺延）")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址：默认 127.0.0.1 仅本机；手机访问用 0.0.0.0")
    ap.add_argument("--token", default="", help="手机访问口令（不填：对外监听时自动生成；只监听本机时默认不启用）")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器（调试用）")
    ap.add_argument("--verbose", action="store_true", help="在控制台打印每条 HTTP 请求")
    ap.add_argument("--engine", default="", help="指定引擎脚本路径（测试用，默认同目录 cloudnest.py）")
    ap.add_argument("--out-dir", default="", help="指定 out 目录（测试用，默认同目录 out/）")
    ap.add_argument("--templates-dir", default="", help="指定模板目录（测试用，默认同目录 templates/）")
    args = ap.parse_args(argv)

    if args.engine:
        CLOUDNEST_SCRIPT = Path(args.engine).resolve()
    if args.out_dir:
        OUT_DIR = Path(args.out_dir).resolve()
    if args.templates_dir:
        TEMPLATES_DIR = Path(args.templates_dir).resolve()
    UI_FILE = BASE / "ui" / "index.html"
    Handler.verbose = bool(args.verbose)
    HOST = (args.host or "127.0.0.1").strip() or "127.0.0.1"
    AUTH_ENABLED, AUTH_TOKEN = resolve_auth(HOST, args.token)

    if not UI_FILE.is_file():
        print(f"[错误] 找不到界面文件：{UI_FILE}\n       请确认 ui/index.html 存在。", file=sys.stderr)
        return 1
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    # 用户可能重复双击：如果目标端口上已经有工作台在跑，直接打开窗口并退出
    if not args.no_browser and _probe_existing(args.port):
        url = f"http://127.0.0.1:{args.port}/"
        if AUTH_ENABLED and AUTH_TOKEN:
            url += "?k=" + urllib.parse.quote(AUTH_TOKEN, safe="")
        note = open_browser_window(url)
        print(f"云巢智协已在运行：{url}\n已为你{('重新打开' if 'Edge' in note else '打开')}：{note}")
        return 0

    server = None
    port = args.port
    last_err = None
    for p in range(args.port, args.port + 30):
        try:
            server = WorkbenchServer((HOST, p), Handler)
            port = p
            break
        except OSError as e:
            last_err = e
            continue
    if server is None:
        print(f"[错误] 端口 {args.port}~{args.port + 29} 都被占用，起不来（{last_err}）。"
              f"\n       可以关掉占用端口的程序，或运行：python workbench.py --port 9000", file=sys.stderr)
        return 1

    SERVER_PORT = port
    browse_host = "127.0.0.1" if HOST in ("0.0.0.0", "", "::") else HOST
    url = f"http://{browse_host}:{port}/"
    if AUTH_ENABLED and AUTH_TOKEN:
        url += "?k=" + urllib.parse.quote(AUTH_TOKEN, safe="")
    note = None
    if not args.no_browser:
        note = open_browser_window(url)
    if port != args.port:
        print(f"[提示] 端口 {args.port} 被占用，已自动改用 {port}。")
    _print_banner(url, port, note)

    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        print("\n正在退出云巢智协…")
    finally:
        with _STATE_LOCK:
            a = _ACTIVE
        if a is not None and a["proc"].poll() is None:
            print("检测到一轮会谈还在进行，正在停止子进程…")
            try:
                _kill_proc_tree(a["proc"])
            except Exception:
                pass
        try:
            server.server_close()
        except Exception:
            pass
        print("已退出。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
