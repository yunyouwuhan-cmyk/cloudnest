# -*- coding: utf-8 -*-
"""
云巢智协 v2.0 —— 本地多 AI 圆桌：同时向多个网页版 AI 提问、抓正文、比对、留档。

命令：
  python cloudnest.py status   [--sites ...] [--json]
  python cloudnest.py login    [--sites ...] [--timeout 600]
  python cloudnest.py check    [--sites ...] [--json]
  python cloudnest.py probe    --site <id>
  python cloudnest.py run      --question "问题" [--sites doubao,kimi] [--fast] [--timeout 180] [--out 目录]
                          [--with-sources] [--template 名称] [--tag 标签] [--no-retry]
                          [--keep-raw] [--followup 上一轮目录] [--question-file 文件 | --question -]
  python cloudnest.py run      --questions-file 题目文件 [--interval 6] [--template ...]
  python cloudnest.py converge --question "问题" [--sites a,b] [--fast] [--timeout 180] [--judge id]
                          [--skip-critique] [--tag 标签] [--keep-raw]
                          （协同收敛：多站初答 → 互评选主站 → 主站出最终修订版，结果在 out/<ts>-converge/）
  python cloudnest.py followup <上一轮目录> --question "追问"
  python cloudnest.py retry    <轮次目录> [--sites ...] [--timeout 180] [--no-retry]
  python cloudnest.py history  [--grep 关键词] [--tag 标签] [--limit 20]
  python cloudnest.py export   <轮次目录> [--format html|md|zip]
  python cloudnest.py board
  python cloudnest.py eval     [--questions eval/黄金题.md] [--limit N] [--timeout 180] [--interval 6]
  python cloudnest.py clean    [--days 30] [--dry-run | --yes]
  python cloudnest.py update-check [--timeout 8] [--json]
  python cloudnest.py version

原理：用本机 Edge 起一个专用配置（profile 目录，端口 9222，登录态存在里面），
Playwright 通过 CDP 连上它，每个站点一个标签页并发提问、判定回答是否稳定生成完、
抓正文（表格转 Markdown、代码块加围栏），结果写到 out/<轮次>/result.json|md|html。
站点选择器与清理规则都在 sites.json，改版时改那里即可。
--fast 快问只问 sites.json 里 fast=true 的站点（不能与 --sites 同用）。

作为模块导入时暴露的稳定接口（离线单测用）：
  VERSION, SCHEMA_VERSION, DEFAULT_SITES, STATUS_LABEL
  clean_answer(site, text) -> (text, flags)
  validate_sites(cfg) -> [错误信息...]
  classify_status(answer, seen, timed_out, busy_at_end, blocked) -> status
  count_chars(text) -> int
  read_questions_file(path) -> [题目...]
  load_template(name_or_path) -> str
"""
import argparse
import asyncio
import base64
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

try:
    from playwright.async_api import async_playwright  # noqa: F401
except ImportError:  # 离线环境没有 playwright 时仍可 import cloudnest 做纯函数测试
    async_playwright = None

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import browser_launch  # noqa: E402

VERSION = "2.6.0"
SCHEMA_VERSION = 2
CDP = "http://127.0.0.1:9222"
OUT_ROOT = BASE / "out"
TEMPLATE_ROOT = BASE / "templates"
LOCK_PATH = BASE / ".run.lock"
# v2.2：kimi 移出默认队伍（sites.json 里 default=false），默认四站；实际以 sites.json 的 default 字段为准
DEFAULT_SITES = ["doubao", "yuanbao", "tongyi", "deepseek"]
TRANSIENT = {"timeout", "empty", "error", "nav_error", "ready_timeout"}
STATUS_LABEL = {
    "ok": "✅ 完成", "incomplete": "⚠️ 未完成", "timeout": "⌛ 超时", "empty": "⚠️ 空回答",
    "not_logged_in": "⏳ 未登录", "nav_error": "🌐 导航失败", "ready_timeout": "⌛ 页面未就绪",
    "blocked": "🚫 需人工验证", "error": "❌ 出错",
}
BLOCKED_WORDS = ("人机验证", "安全验证", "请完成验证", "访问过于频繁", "请求过于频繁", "验证码", "拖动滑块", "完成验证后")

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")


# ---------- 配置 ----------

def load_config():
    path = BASE / "sites.json"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        raise SystemExit(f"sites.json 读取失败：{path}：{e}")
    return cfg


def validate_sites(cfg):
    """校验 sites.json 结构，返回中文错误列表（空列表=通过）。"""
    errs = []
    if not isinstance(cfg, dict) or not isinstance(cfg.get("sites"), list) or not cfg["sites"]:
        return ["sites.json 顶层需要有非空的 sites 列表"]
    seen = set()
    for i, s in enumerate(cfg["sites"]):
        tag = f"第 {i + 1} 个站点"
        if not isinstance(s, dict):
            errs.append(f"{tag}不是对象")
            continue
        sid = s.get("id", "")
        tag = f"站点 {sid!r}" if sid else tag
        if not isinstance(sid, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", sid or ""):
            errs.append(f"{tag}: id 需为小写字母开头的英文/数字/下划线")
        elif sid in seen:
            errs.append(f"{tag}: id 重复")
        seen.add(sid)
        for k in ("name", "url", "input", "answer"):
            if not isinstance(s.get(k), str) or not s.get(k, "").strip():
                errs.append(f"{tag}: 缺少 {k}")
        if isinstance(s.get("url"), str) and not re.match(r"^https?://", s.get("url", "")):
            errs.append(f"{tag}: url 需以 http(s):// 开头")
        if s.get("send", "enter") not in ("enter", "click"):
            errs.append(f"{tag}: send 只能是 enter 或 click")
        if s.get("send") == "click" and not (s.get("send_sel") or "").strip():
            errs.append(f"{tag}: send=click 时必须有 send_sel")
        for k in ("scope", "drop_sel", "busy", "clean_prefix"):
            if k in s and s[k] is not None and not isinstance(s[k], str):
                errs.append(f"{tag}: {k} 需为字符串")
        cc = s.get("clean_cut", [])
        if cc is not None and not isinstance(cc, list):
            errs.append(f"{tag}: clean_cut 需为列表")
        elif isinstance(cc, list):
            for pat in cc:
                try:
                    re.compile(pat)
                except Exception:
                    errs.append(f"{tag}: clean_cut 正则非法: {pat!r}")
        cp = s.get("clean_prefix", "")
        if cp:
            try:
                re.compile(cp)
            except Exception:
                errs.append(f"{tag}: clean_prefix 正则非法: {cp!r}")
        if "fast" in s and not isinstance(s.get("fast"), bool):
            errs.append(f"{tag}: fast 需为 true/false")
        try:
            st = float(s.get("stable", 4.0))
            if st <= 0:
                raise ValueError
        except Exception:
            errs.append(f"{tag}: stable 需为正数")
    return errs


def all_sites(cfg):
    return cfg["sites"]


def sites_list(cfg, ids=""):
    """按 --sites/--site 解析站点；空则返回默认站点（default 不为 false 的）。"""
    by_id = {s["id"]: s for s in all_sites(cfg)}
    want = [x.strip() for x in (ids or "").split(",") if x.strip()]
    if not want:
        defaults = [s for s in all_sites(cfg) if s.get("default", True) is not False]
        return defaults or all_sites(cfg)
    out, seen = [], set()
    for x in want:
        if x not in by_id:
            raise SystemExit(f"未知站点: {x}，可选: {list(by_id)}")
        if x in seen:
            continue
        seen.add(x)
        out.append(by_id[x])
    return out


def default_site_ids(cfg):
    return [s["id"] for s in all_sites(cfg) if s.get("default", True) is not False]


def fast_sites(cfg):
    """快问站点：sites.json 里 fast=true 的站；一个都没有时报错。"""
    fast = [s for s in all_sites(cfg) if s.get("fast") is True]
    if not fast:
        raise SystemExit("sites.json 里没有 fast=true 的站点，无法 --fast（请先给快问站点加 \"fast\": true）")
    return fast


def resolve_sites(cfg, ids, fast=False):
    """统一解析 --sites / --fast：--fast 与 --sites 同时给 → 报错 exit 2；否则按原逻辑。"""
    if fast:
        if ids:
            print("--fast 与 --sites 不能同时使用：快问站点由 sites.json 的 fast 字段决定，请二选一。", file=sys.stderr)
            raise SystemExit(2)
        return fast_sites(cfg)
    return sites_list(cfg, ids)


# ---------- 基础工具 ----------

def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_str():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def count_chars(text):
    return len(re.sub(r"\s", "", text or ""))


def pid_alive(pid):
    """判断 pid 是否存活（Windows 用 OpenProcess，绝不用 os.kill(pid,0)——它会杀进程）。"""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong(0)
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def acquire_lock():
    """获取运行锁；返回 dict 或 None（已有活跃运行）。"""
    for _ in range(3):
        try:
            fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            info = {"pid": os.getpid(), "time": now_str()}
            os.write(fd, json.dumps(info, ensure_ascii=False).encode("utf-8"))
            os.close(fd)
            return info
        except FileExistsError:
            try:
                info = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
            except Exception:
                info = {}
            if pid_alive(info.get("pid")):
                return None
            try:
                LOCK_PATH.unlink()
            except Exception:
                return None
    return None


def release_lock():
    try:
        LOCK_PATH.unlink()
    except Exception:
        pass


class RunLock:
    def __enter__(self):
        info = acquire_lock()
        if info is None:
            try:
                cur = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
            except Exception:
                cur = {}
            print(f"⚠️ 已有一个云巢智协在运行（pid={cur.get('pid')}，开始于 {cur.get('time')}）。"
                  f"等它结束，或确认它已退出后删除 {LOCK_PATH}。", file=sys.stderr)
            raise SystemExit(1)
        self.info = info
        return info

    def __exit__(self, *exc):
        release_lock()
        return False


def unique_dir(root, base_name, suffix=""):
    """root/base_name 已存在时自动加 -2、-3…；返回 Path。"""
    d = Path(root) / (base_name + suffix)
    if not d.exists():
        return d
    i = 2
    while True:
        cand = Path(root) / f"{base_name}-{i}{suffix}"
        if not cand.exists():
            return cand
        i += 1


def resolve_out(arg, cfg=None):
    if arg:
        p = Path(arg)
        if not p.is_absolute():
            p = Path.cwd() / p
        if p.exists() and (p / "result.json").exists():
            p = unique_dir(p.parent, p.name)   # 已完成轮次不覆盖（progress 预建目录不受影响）
        return p
    return unique_dir(OUT_ROOT, ts_str())


def resolve_run_dir(arg):
    p = Path(arg)
    if p.exists() and p.is_dir():
        return p.resolve()
    alt = OUT_ROOT / arg
    if alt.exists() and alt.is_dir():
        return alt.resolve()
    raise SystemExit(f"找不到轮次目录：{arg}")


def rel_to_base(p):
    try:
        return os.path.relpath(str(Path(p).resolve()), str(BASE))
    except Exception:
        return str(p)


# ---------- 清理 ----------

def clean_answer(site, text):
    """清理回答文本。site 为站点配置 dict（含 clean_prefix / clean_cut）。
    返回 (清理后文本, flags)；flags = {"prefix_removed": bool, "tail_cut": bool}。
    尾部截断规则（相关搜索/相关推荐/相关视频）只在匹配位置 >= 全文 55% 时生效，
    避免误删正文里同名的小节标题。"""
    flags = {"prefix_removed": False, "tail_cut": False}
    t = text or ""
    for ch in "\u200b\u200c\u200d\ufeff":
        t = t.replace(ch, "")
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    prefix = site.get("clean_prefix") or ""
    if prefix:
        t2 = re.sub(prefix, "", t, count=1)
        if t2 != t:
            t, flags["prefix_removed"] = t2, True
    for pat in site.get("clean_cut") or []:
        try:
            for m in re.finditer(pat, t):
                if m.start() >= 0.55 * max(len(t), 1):
                    t = t[:m.start()]
                    flags["tail_cut"] = True
                    break
        except re.error:
            continue
    # 有序列表的序号常被拆成单独一行（“1.\n内容”），并回一行
    t = re.sub(r"(?m)^(\d{1,2}[.、])\n(?=\S)", r"\1 ", t)
    t = t.strip()
    return t, flags


def classify_status(answer, seen, timed_out, busy_at_end, blocked):
    """由抓取事实判定站点状态。"""
    if answer:
        return "incomplete" if (timed_out or busy_at_end) else "ok"
    if blocked:
        return "blocked"
    if seen or not timed_out:
        return "empty"
    return "timeout"


# ---------- 模板 / 题目 ----------

def load_template(name_or_path):
    """加载模板：name 在 templates/ 下找 <name>.md；也接受直接路径；不存在返回空串。"""
    if not name_or_path:
        return ""
    p = Path(name_or_path)
    cands = [p]
    if not p.is_absolute() and not p.exists():
        cands = [TEMPLATE_ROOT / name_or_path, TEMPLATE_ROOT / (name_or_path + ".md")]
    for c in cands:
        if c.exists() and c.is_file():
            return c.read_text(encoding="utf-8").strip()
    raise SystemExit(f"找不到模板：{name_or_path}（模板目录 {TEMPLATE_ROOT}）")


def wrap_template(tpl, question):
    if not tpl:
        return question
    if "{question}" in tpl:
        return tpl.replace("{question}", question)
    return tpl + "\n\n" + question


def read_questions_file(path):
    """每行一题；空行、# 开头、HTML 注释行（<!-- … -->）跳过。"""
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"题目文件不存在：{path}")
    out = []
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("<!--"):
            continue
        out.append(line)
    return out


def resolve_question(args):
    q = args.question
    if q == "-":
        return sys.stdin.read().strip()
    if q:
        return q.strip()
    if getattr(args, "question_file", ""):
        p = Path(args.question_file)
        if not p.exists():
            raise SystemExit(f"问题文件不存在：{args.question_file}")
        return p.read_text(encoding="utf-8-sig").strip()
    return ""


# ---------- 页面脚本 ----------

JS_VIS = ("const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); "
          "return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'; };")

JS_LOGIN = "() => {" + JS_VIS + r"""
  const inp = document.querySelector(%s);
  const input_vis = !!(inp && vis(inp));
  const btn = [...document.querySelectorAll('button,a,[role="button"]')]
    .find(el => vis(el) && ['登录', '立即登录', '登录/注册', '登录/注册/忘记密码', '登录 / 注册', '注册', '立即注册', '注册 / 登录', '扫码登录', '请登录'].includes((el.innerText || '').trim()));
  return { logged_in: input_vis && !btn, input_vis: input_vis,
           login_text: btn ? (btn.innerText || '').trim() : '' };
}"""

JS_STATE = """(cfg) => {""" + JS_VIS + r"""
  const { answer_sel, scope_sel, busy_sel, drop_sel } = cfg;
  const out = { text: '', last: '', n: 0, busy: false, tail: '', links: [] };
  let nodes = [];
  try {
    let root = document;
    if (scope_sel) {
      const roots = [...document.querySelectorAll(scope_sel)].filter(vis);
      root = roots.length ? roots[roots.length - 1] : null;
    }
    if (root && answer_sel) nodes = [...root.querySelectorAll(answer_sel)].filter(vis);
  } catch (e) { nodes = []; }
  out.n = nodes.length;
  if (nodes.length) {
    const host = document.createElement('div');
    host.style.cssText = 'position:fixed;left:-10000px;top:0;width:820px;opacity:0;pointer-events:none;';
    const seenHref = new Set();
    const links = [];
    const clones = nodes.map(node => {
      const c = node.cloneNode(true);
      if (drop_sel) { try { c.querySelectorAll(drop_sel).forEach(x => x.remove()); } catch (e) {} }
      // 外链（克隆后、改写前）
      try {
        c.querySelectorAll('a[href]').forEach(a => {
          const h = a.getAttribute('href') || '';
          if (!/^https?:/i.test(h) || seenHref.has(h)) return;
          seenHref.add(h);
          const t = ((a.innerText || a.getAttribute('aria-label') || a.getAttribute('title') || '').trim().slice(0, 120) || h).replace(/\s+/g, ' ');
          links.push({ title: t, href: h });
        });
      } catch (e) {}
      // 表格 → Markdown 管道表（只在离屏副本里做）
      try {
        [...c.querySelectorAll('table')].forEach(tb => {
          try {
            if (!tb.querySelector('tbody')) return;           // 跳过无 tbody 的布局/UI 表
            const trs = [...tb.querySelectorAll('tr')];
            const rows = trs.map(tr => [...tr.querySelectorAll('th,td')].map(td =>
              (td.innerText || '').replace(/\r/g, '').trim().replace(/\n+/g, '<br>').replace(/\|/g, '\\|')
            )).filter(r => r.length > 0);
            if (!rows.length || !rows.some(r => r.some(x => x))) return;   // 跳过空表
            // 有些站点把表头在 tbody 里又重复一遍
            if (rows.length > 2 && rows[1].join('\u0001') === rows[0].join('\u0001')) rows.splice(1, 1);
            const cols = Math.max(...rows.map(r => r.length));
            const norm = r => { const x = r.slice(); while (x.length < cols) x.push(''); return x; };
            const head = norm(rows[0]);
            const lines = ['| ' + head.join(' | ') + ' |', '| ' + head.map(() => '---').join(' | ') + ' |'];
            for (let i = 1; i < rows.length; i++) lines.push('| ' + norm(rows[i]).join(' | ') + ' |');
            const rep = document.createElement('div');
            rep.textContent = '\n' + lines.join('\n') + '\n';
            rep.style.whiteSpace = 'pre-wrap';
            tb.replaceWith(rep);
          } catch (e) {}
        });
      } catch (e) {}
      // 代码块 → ``` 围栏（取 code 的 textContent，避开行号/按钮）
      try {
        [...c.querySelectorAll('pre')].forEach(pre => {
          try {
            const codeEl = pre.querySelector('code') || pre;
            let code = (codeEl.textContent || '').replace(/\r/g, '').replace(/\n+$/, '');
            if (!code.trim()) return;
            const m = ((codeEl.className || '') + ' ' + (pre.className || '')).match(/language-([\w+#-]+)/);
            const rep = document.createElement('div');
            rep.textContent = '\n```' + (m ? m[1] : '') + '\n' + code + '\n```\n';
            rep.style.whiteSpace = 'pre-wrap';
            pre.replaceWith(rep);
          } catch (e) {}
        });
      } catch (e) {}
      return c;
    });
    clones.forEach(c => host.appendChild(c));
    document.body.appendChild(host);
    out.text = clones.map(c => (c.innerText || '').trim()).filter(Boolean).join('\n\n');
    out.last = clones.length ? ((clones[clones.length - 1].innerText || '').trim()) : '';
    host.remove();
    out.links = links.slice(0, 30);
  }
  try { out.tail = (document.body.innerText || '').slice(-800); } catch (e) { out.tail = ''; }
  // 生成中：站点自带标记 + 通用“停止生成”按钮兜底
  try {
    if (busy_sel) out.busy = [...document.querySelectorAll(busy_sel)].some(vis);
  } catch (e) { out.busy = false; }
  if (!out.busy) {
    const exact = ['停止', 'Stop', '停止生成', '停止回答', '停止输出', '停止响应', '停止思考'];
    const part = ['停止生成', '停止回答', '停止输出', '停止响应', '停止思考'];
    out.busy = [...document.querySelectorAll('button,[role="button"],[aria-label]')].some(el => {
      if (!vis(el)) return false;
      const t = ((el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '')).trim();
      return exact.includes(t) || part.some(w => t.includes(w));
    });
  }
  return out;
}"""

JS_PROBE = """() => {""" + JS_VIS + r"""
  const out = {};
  const i = [...document.querySelectorAll('[contenteditable="true"],textarea,[role="textbox"]')].filter(vis);
  out.inputs = i.map(el => ({ tag: el.tagName, cls: (el.className || '').toString().slice(0, 120), id: el.id, role: el.getAttribute('role'), ph: el.getAttribute('data-placeholder') || el.getAttribute('placeholder'), ce: el.getAttribute('contenteditable') }));
  const keys = {};
  for (const el of document.querySelectorAll('main *, [class*="chat"] *, [class*="message"] *, [class*="answer"] *, [class*="markdown"] *, [data-testid]')) {
    if (!vis(el)) continue;
    const c = (el.className || '').toString().trim().split(/\s+/).slice(0, 2).join('.');
    if (!c || c.length > 90) continue;
    const t = (el.innerText || '').trim();
    if (t.length < 20) continue;
    const k = el.tagName + '.' + c;
    keys[k] = (keys[k] || 0) + 1;
  }
  out.candidates = Object.entries(keys).sort((a, b) => b[1] - a[1]).slice(0, 25);
  out.text_tail = (document.body.innerText || '').slice(-500);
  return out;
}"""


# ---------- Playwright 辅助 ----------

async def connect(pw):
    browser = await pw.chromium.connect_over_cdp(CDP)
    if not browser.contexts:
        raise SystemExit("Edge 已启动但没有默认上下文（请先关闭并重新运行 login/run）")
    return browser, browser.contexts[0]


def host_of(url):
    h = re.sub(r"^https?://", "", url).split("/")[0]
    return h.replace("www.", "")


def site_host(site):
    return host_of(site.get("url", ""))


def find_page(ctx, site):
    host = site_host(site)
    for pg in ctx.pages:
        u = pg.url
        if not u.startswith("http"):
            continue
        h2 = host_of(u)
        if host and (h2 == host or h2.endswith("." + host)):
            return pg
    return None


async def open_site(ctx, site, fresh=True):
    pg = find_page(ctx, site)
    if pg is None:
        pg = await ctx.new_page()
    if fresh:
        await pg.goto(site["url"], wait_until="domcontentloaded", timeout=60000)
    return pg


async def login_state(pg, site, tries=2, interval=1.5):
    """输入框可见 且 无可点“登录”按钮 → 已登录；连续 tries 次一致才采信。返回 True/False/None。"""
    sel = site.get("input", "")
    vals = []
    for i in range(tries):
        try:
            r = await pg.evaluate(JS_LOGIN % json.dumps(sel))
            vals.append(bool(r.get("logged_in")))
        except Exception:
            vals.append(None)
        if i < tries - 1:
            await asyncio.sleep(interval)
    if all(v is True for v in vals):
        return True
    if all(v is False for v in vals):
        return False
    return None


async def captcha_visible(pg, site):
    """页面是否弹出验证码/风控弹窗（sites.json 里 captcha_sel 配置了才检测）。"""
    sel = (site.get("captcha_sel") or "").strip()
    if not sel:
        return False
    try:
        return bool(await pg.evaluate(
            "(sel) => { const el = document.querySelector(sel);"
            " if (!el) return false;"
            " const s = getComputedStyle(el);"
            " return s.display !== 'none' && s.visibility !== 'hidden'; }", sel))
    except Exception:
        return False


JS_INPUT_VISIBLE = (
    "(sel) => {"
    "  let els;"
    "  try { els = document.querySelectorAll(sel); } catch (e) { return false; }"
    "  for (const el of els) {"
    "    if (!el.isConnected) continue;"
    "    const r = el.getBoundingClientRect();"
    "    if (r.width <= 0 || r.height <= 0) continue;"
    "    const s = getComputedStyle(el);"
    "    if (s.display === 'none' || s.visibility === 'hidden' || s.visibility === 'collapse') continue;"
    "    if (parseFloat(s.opacity || '1') === 0) continue;"
    "    return true;"
    "  }"
    "  return false;"
    "}"
)


async def wait_ready(pg, site, timeout=40):
    """等输入框出现并可见。

    不用 Locator.wait_for(state="visible")：它靠页面渲染循环（rAF）轮询，
    多标签并发时后台标签会被浏览器节流，明明输入框已可见也一直等到超时
    （4 站并发实测 3/4 站 ready_timeout）。这里改为显式 evaluate 轮询。
    """
    deadline = time.time() + timeout
    sel = site["input"]
    while True:
        try:
            if await pg.evaluate(JS_INPUT_VISIBLE, sel):
                return True
        except Exception:
            pass
        try:
            if pg.is_closed():
                return False
        except Exception:
            pass
        remaining = deadline - time.time()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(0.35, remaining))


# ---------- 进度（workbench 轮询用） ----------

class Progress:
    """把每站阶段写到 out/<run>/progress.json（原子替换）。"""

    def __init__(self, out_dir, run_id, question, sites, mode="ask"):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.data = {
            "run_id": run_id, "state": "running", "question": question,
            "started_at": now_str(), "mode": mode,
            "sites": [s["id"] for s in sites],
            "results": [{"site": s["id"], "name": s["name"], "phase": "queued", "status": "",
                         "elapsed": 0.0, "chars": 0, "end_reason": "", "error": "", "stages": {}}
                        for s in sites],
            "total_elapsed": None,
        }
        self._by = {r["site"]: r for r in self.data["results"]}
        self.write()

    def update(self, site, **kw):
        r = self._by.get(site["id"])
        if r is None:
            return
        for k, v in kw.items():
            if k == "stages":
                r["stages"] = v
            elif k == "elapsed":
                r["elapsed"] = round(float(v), 1)
            else:
                r[k] = v
        self.write()

    def finish(self, total_elapsed=None, state="done"):
        self.data["state"] = state
        if total_elapsed is not None:
            self.data["total_elapsed"] = round(float(total_elapsed), 1)
        self.write()

    def write(self):
        try:
            tmp = self.out_dir / ("progress.json.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self.out_dir / "progress.json"))
        except Exception:
            pass


# ---------- 单站提问 ----------

def _is_blocked(tail):
    return bool(tail) and any(w in tail for w in BLOCKED_WORDS)


def _new_part(st, base_text, base_n, base_last):
    """追问模式下从当前状态里取“新回答”部分。"""
    text = st.get("text", "") or ""
    last = st.get("last", "") or ""
    n = int(st.get("n", 0) or 0)
    if not text or text == base_text:
        return ""   # 还没出现新内容
    if n > base_n:                       # 节点数增加：新回答就绪
        if base_text and text.startswith(base_text):
            return text[len(base_text):].strip()
        return last or ""
    if last and last != base_last and last != base_text:
        return last                      # scope=末条回答的站：末条即新回答
    if base_text and text.startswith(base_text):
        return text[len(base_text):].strip()
    return ""


async def _save_debug(pg, out_dir, site_id):
    if pg is None or out_dir is None:
        return
    try:
        dbg = Path(out_dir) / "debug"
        dbg.mkdir(parents=True, exist_ok=True)
        try:
            await pg.screenshot(path=str(dbg / f"{site_id}.png"))
        except Exception:
            pass
        try:
            html = await pg.content()
            (dbg / f"{site_id}.html").write_text(
                html.encode("utf-8")[:150000].decode("utf-8", "ignore"), encoding="utf-8", errors="replace")
        except Exception:
            pass
    except Exception:
        pass


def fail_shot_path(out_dir, site_id):
    """失败现场截图路径：out 目录下 <site_id>.fail.png。"""
    return Path(out_dir) / f"{site_id}.fail.png"


async def _save_fail_shot(pg, out_dir, site_id):
    """单站失败/超时：在关闭页面前截一张现场图到 out/<site_id>.fail.png。
    任何异常一律静默（返回 None），不影响主流程与状态判定；_save_debug 的 raw html 照旧保留。"""
    if pg is None or out_dir is None:
        return None
    path = fail_shot_path(out_dir, site_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        await pg.screenshot(path=str(path))
    except Exception:
        return None
    return path


async def ask_one(ctx, site, question, timeout, *, progress=None, out_dir=None, keep_raw=False,
                  with_sources=False, followup_url="", baseline=None):
    """向单站提问。返回 result 字典（含 stages / end_reason / attempts=1 等）。
    baseline: 追问模式下 (base_text, base_n, base_last)；followup_url 为空则按新对话处理。"""
    t0 = time.time()
    res = {
        "site": site["id"], "name": site["name"], "status": "error", "answer": "", "error": "",
        "elapsed": 0.0, "chars": 0, "end_reason": "error", "truncated": False, "busy_at_end": False,
        "attempts": 1, "stages": {"nav": 0.0, "ready": 0.0, "send": 0.0, "generate": 0.0, "extract": 0.0},
        "url": "", "conversation_url": "", "sources": [], "flags": {"prefix_removed": False, "tail_cut": False},
    }
    pg = None
    st = {"busy": False, "tail": "", "text": "", "last": "", "n": 0, "links": []}

    def ph(phase, **kw):
        if progress:
            kw.setdefault("elapsed", time.time() - t0)
            progress.update(site, phase=phase, **kw)

    async def finalize(status, error="", end_reason="", truncated=False, answer="", flags=None,
                       busy_at_end=False, sources=None):
        nonlocal pg
        res["status"] = status
        res["error"] = error
        res["end_reason"] = end_reason or status
        res["truncated"] = bool(truncated)
        res["busy_at_end"] = bool(busy_at_end)
        res["answer"] = answer or ""
        res["chars"] = count_chars(res["answer"])
        if flags:
            res["flags"] = flags
        res["sources"] = list(sources or [])
        res["elapsed"] = round(time.time() - t0, 1)
        if out_dir is not None:
            try:
                (Path(out_dir) / f"{site['id']}.json").write_text(
                    json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as e:
                print(f"  [warn] 写 {site['id']}.json 失败：{type(e).__name__}: {e}", file=sys.stderr)
        # --keep-raw 时失败站也保留原始 HTML（成功路径在末尾统一写；这里补失败/超时分支）
        if keep_raw and out_dir is not None and pg is not None:
            try:
                (Path(out_dir) / f"{site['id']}.raw.html").write_text(
                    await pg.content(), encoding="utf-8", errors="replace")
            except Exception:
                pass
        if status != "ok":
            # 失败/超时现场截图（页面还开着时截；out/<site_id>.fail.png，异常静默）
            await _save_fail_shot(pg, out_dir, site["id"])
        if status not in ("ok", "incomplete"):
            await _save_debug(pg, out_dir, site["id"])
        ph("done", status=status, end_reason=res["end_reason"], elapsed=res["elapsed"],
           chars=res["chars"], error=res["error"], stages=res["stages"])
        return res

    # ---- 导航 / 载入 ----
    ph("navigating")
    t_nav = time.time()
    try:
        if followup_url:
            pg = await open_site(ctx, site, fresh=False)
            if followup_url not in (pg.url or ""):
                await pg.goto(followup_url, wait_until="domcontentloaded", timeout=60000)
        else:
            pg = await open_site(ctx, site, fresh=True)
    except Exception as e:
        res["stages"]["nav"] = round(time.time() - t_nav, 1)
        res["url"] = pg.url if pg is not None else ""
        return await finalize("nav_error", f"导航失败：{type(e).__name__}: {str(e)[:120]}", "nav_error")
    res["url"] = pg.url or ""
    res["stages"]["nav"] = round(time.time() - t_nav, 1)

    if followup_url:
        # 等旧对话载入（最多 30s），记录基线
        base_text, base_n, base_last = baseline if baseline else ("", 0, "")
        if not base_text:
            b_deadline = time.time() + 30
            prev_text, stable_n = "", 0
            while time.time() < b_deadline:
                try:
                    s = await pg.evaluate(JS_STATE, {"answer_sel": site.get("answer", ""), "scope_sel": site.get("scope", ""),
                                                     "busy_sel": site.get("busy", ""), "drop_sel": site.get("drop_sel", "")})
                    t = s.get("text", "") or ""
                    if t:
                        if t == prev_text:
                            stable_n += 1
                        else:
                            prev_text, stable_n = t, 0
                        if stable_n >= 2:
                            base_text, base_n, base_last = t, int(s.get("n", 0) or 0), s.get("last", "")
                            break
                except Exception:
                    pass
                await asyncio.sleep(1.0)
        if not base_text:
            res["url"] = pg.url or ""
            return await finalize("timeout", "旧对话未载入（追问基线未找到），可能未登录或站点改版", "baseline_timeout")

    # ---- 等输入框就绪 ----
    ready = await wait_ready(pg, site, timeout=40)
    if not ready:
        ok = await login_state(pg, site)
        if ok is False:
            return await finalize("not_logged_in", "输入框没出现，且检测到“登录”按钮（先跑 python cloudnest.py login）", "blocked")
        return await finalize("ready_timeout", "输入框 40s 内未出现（可能未登录或页面未加载）", "ready_timeout")
    ph("ready")
    t_ready = time.time()
    ok = await login_state(pg, site)
    if ok is False:
        return await finalize("not_logged_in", "检测到“登录”按钮，需先登录（python cloudnest.py login）", "blocked")
    res["stages"]["ready"] = round(time.time() - t_ready, 1)

    # ---- 输入并发送 ----
    if await captcha_visible(pg, site):
        return await finalize("blocked",
                              "页面出现验证码/风控弹窗（captcha），需要人工打开专用 Edge 点掉后再跑（先 `python cloudnest.py check` 确认）",
                              "captcha")
    ph("sending")
    t_send = time.time()
    try:
        loc = pg.locator(site["input"]).first
        await loc.click()
        await pg.keyboard.press("Control+A")
        await pg.keyboard.press("Backspace")
        await pg.keyboard.insert_text(question)
        await asyncio.sleep(0.5)
        try:
            cur = await loc.inner_text()
        except Exception:
            cur = ""
        if question[:8] not in cur.replace("\n", ""):
            try:
                await loc.fill(question)
            except Exception:
                pass
            await asyncio.sleep(0.4)
        if site.get("send") == "click" and site.get("send_sel"):
            await pg.locator(site["send_sel"]).first.click()
        else:
            await pg.keyboard.press("Enter")
    except Exception as e:
        res["stages"]["send"] = round(time.time() - t_send, 1)
        return await finalize("error", f"输入/发送失败：{type(e).__name__}: {str(e)[:120]}", "error")
    res["stages"]["send"] = round(time.time() - t_send, 1)

    # ---- 等回答生成完 ----
    ph("generating")
    t_gen = time.time()
    answer_sel = site.get("answer", "")
    scope_sel = site.get("scope", "")
    busy_sel = site.get("busy", "")
    drop_sel = site.get("drop_sel", "")
    stable = float(site.get("stable", 4.0))
    cfg_js = {"answer_sel": answer_sel, "scope_sel": scope_sel, "busy_sel": busy_sel, "drop_sel": drop_sel}
    deadline = time.time() + timeout
    last_text, last_change = "", time.time()
    seen = False
    end_reason = "timeout"
    base_text, base_n, base_last = ("", 0, "")
    if baseline:
        base_text, base_n, base_last = baseline
    tick = 0
    captcha_at_end = False
    while time.time() < deadline:
        tick += 1
        if tick % 5 == 0 and await captcha_visible(pg, site):
            captcha_at_end = True
            break
        try:
            st = await pg.evaluate(JS_STATE, cfg_js)
        except Exception:
            await asyncio.sleep(0.7)
            continue
        if followup_url:
            cand = _new_part(st, base_text, base_n, base_last)
        else:
            cand = st.get("text", "") or ""
        if cand:
            seen = True
        if cand != last_text:
            last_text, last_change = cand, time.time()
        if seen and not st.get("busy") and (time.time() - last_change) >= stable:
            end_reason = "stable"
            break
        await asyncio.sleep(0.7)
    # 结束前再抓一次状态（判断 busy / 封禁提示）
    st = {"busy": False, "tail": "", "text": "", "links": []}
    try:
        st = await pg.evaluate(JS_STATE, cfg_js)
        if not captcha_at_end and await captcha_visible(pg, site):
            captcha_at_end = True
        if followup_url:
            cand = _new_part(st, base_text, base_n, base_last)
        else:
            cand = st.get("text", "") or ""
        if cand:
            seen = True
        if cand != last_text:
            last_text = cand
    except Exception:
        pass
    res["stages"]["generate"] = round(time.time() - t_gen, 1)
    ph("extracting")
    t_ext = time.time()
    cleaned, flags = clean_answer(site, last_text)
    res["stages"]["extract"] = round(time.time() - t_ext, 1)
    sources = list(st.get("links") or []) if with_sources else []
    if sources:
        host = site_host(site)
        sources = [x for x in sources if host not in x.get("href", "")][:10]
    res["conversation_url"] = pg.url or ""
    res["url"] = pg.url or ""
    if keep_raw:
        try:
            (Path(out_dir) / f"{site['id']}.raw.html").write_text(await pg.content(), encoding="utf-8", errors="replace")
        except Exception:
            pass

    timed_out = end_reason != "stable"
    busy_at_end = bool(st.get("busy"))
    if captcha_at_end:
        return await finalize("blocked",
                              "回答期间页面弹出验证码/风控弹窗（captcha），需要人工打开专用 Edge 点掉后再跑",
                              "captcha", truncated=bool(cleaned))
    # 状态判定 + end_reason 归一（blocked 优先；busy 残留与超时都算未完成/截断）
    tail = st.get("tail", "") or ""
    tail_blocked = _is_blocked(tail) or _is_blocked((st.get("text") or "")[-400:])
    blocked = tail_blocked and (not cleaned or (followup_url and not seen))
    status = classify_status(cleaned, seen, timed_out, busy_at_end, blocked)
    error = ""
    if status == "blocked":
        end_reason, error = "blocked", "页面出现人机验证/限流提示，需要人工打开专用 Edge 处理"
    elif status == "empty":
        end_reason = "empty"
        error = "回答正文清理后为空" if seen else f"{timeout}s 内没有抓到回答正文"
    elif status == "timeout":
        end_reason = "baseline_timeout" if followup_url else ("busy_left" if busy_at_end else "timeout")
        error = ("追问后未检测到新回答（旧对话可能未载入或站点变化）" if followup_url
                 else f"{timeout}s 内没有抓到回答正文" + ("（页面仍在生成）" if busy_at_end else ""))
    elif status == "incomplete":
        end_reason = "busy_left" if busy_at_end else "timeout"
        error = f"超时（{timeout}s）前回答未稳定，已保存当前内容" + ("（页面仍在生成）" if busy_at_end else "")
    else:
        end_reason, error = "stable", ""
    truncated = bool(cleaned) and (timed_out or busy_at_end)
    return await finalize(status, error, end_reason, truncated, cleaned, flags, busy_at_end, sources)


async def ask_with_retries(ctx, site, question, timeout, auto_retry=1, **kw):
    """单站提问 + 瞬态失败自动重试（默认 1 次）。"""
    t_start = time.time()
    attempts = 0
    res = None
    retries = 0 if kw.get("followup_url") else auto_retry  # 追问不能重发：同一对话会重复提问
    while True:
        attempts += 1
        res = await ask_one(ctx, site, question, timeout, **kw)
        res["attempts"] = attempts
        if res["status"] in TRANSIENT and attempts <= retries:
            if kw.get("progress"):
                kw["progress"].update(site, phase="queued", status="")
            await asyncio.sleep(1.0)
            continue
        break
    res["elapsed"] = round(time.time() - t_start, 1)
    if kw.get("progress"):
        kw["progress"].update(site, phase="done", status=res["status"], end_reason=res["end_reason"],
                              elapsed=res["elapsed"], chars=res["chars"], error=res["error"],
                              stages=res["stages"])
    # 重试后把最终 attempts / elapsed 写回单站临时文件
    if kw.get("out_dir") is not None:
        try:
            (Path(kw["out_dir"]) / f"{site['id']}.json").write_text(
                json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    return res


# ---------- 报告对接 ----------

def _write_reports(out_dir, data):
    """优先用 report.py 写三件套；report 缺失/失败时退回内置简版。返回 html 是否就绪。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    try:
        import report as report_mod
    except ImportError as e:
        print(f"  [warn] report 模块缺失，退回内置简版报告：{e}", file=sys.stderr)
        report_mod = None
    if report_mod is not None:
        try:
            report_mod.write_run(out_dir, data)
            return True
        except Exception as e:
            print(f"  [warn] report 写入失败，退回内置简版报告：{type(e).__name__}: {e}", file=sys.stderr)
    (out / "result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# 云巢智协 · 多 AI 圆桌", "", f"- 时间：{data.get('time')}", f"- 问题：{data.get('question')}", ""]
    for r in data.get("results", []):
        lines += [f"## {r['name']}（{STATUS_LABEL.get(r.get('status'), r.get('status'))}）", "",
                  r.get("answer") or r.get("error") or "（无内容）", ""]
    (out / "result.md").write_text("\n".join(lines), encoding="utf-8")
    return False


def build_result(question, raw_question, sites, results, mode="ask", parent=None, parent_question=None,
                 template="", tag="", total_elapsed=0.0, auto_retry=1, with_sources=False):
    cfg = load_config()
    cal = {s["id"]: s.get("calibrated_at", "") for s in all_sites(cfg)}
    return {
        "hive_version": VERSION, "schema_version": SCHEMA_VERSION, "time": now_str(),
        "total_elapsed": round(total_elapsed, 1),
        "question": question, "raw_question": raw_question or question, "tag": tag or "",
        "mode": mode, "parent": parent, "parent_question": parent_question, "template": template or "",
        "retried_at": None,
        "sites": [s["id"] for s in sites],
        "meta": {"edge": browser_launch.browser_version(), "auto_retry": auto_retry,
                 "sites_calibrated_at": cal, "with_sources": bool(with_sources)},
        "results": results,
    }


def summarize_results(results, elapsed=None):
    ok = sum(1 for r in results if r.get("status") == "ok")
    for r in results:
        icon = STATUS_LABEL.get(r.get("status"), r.get("status"))
        extra = f"，{r['chars']} 字" if r.get("chars") else ""
        err = f" — {r['error']}" if r.get("error") else ""
        print(f"  {icon} {r['name']}  {r.get('elapsed', '?')}s{extra}{err}")


def exit_code(results):
    if not results:
        return 1
    n_ok = sum(1 for r in results if r.get("status") == "ok")
    if n_ok == len(results):
        return 0
    return 2 if n_ok > 0 else 1


# ---------- 命令：status / login / check / probe ----------

async def cmd_status(cfg, ids, as_json):
    sites = sites_list(cfg, ids)
    alive, ver = browser_launch.cdp_alive()
    data = {"browser_alive": alive, "browser_version": ver, "sites": []}
    if not alive:
        for s in sites:
            data["sites"].append({"id": s["id"], "name": s["name"], "state": "no_browser", "url": "", "default": s.get("default", True)})
    else:
        pw = await async_playwright().start()
        browser, ctx = await connect(pw)
        async def one(s):
            pg = find_page(ctx, s)
            if pg is None:
                return {"id": s["id"], "name": s["name"], "state": "no_tab", "url": "", "default": s.get("default", True)}
            ok = await login_state(pg, s)
            st = "logged_in" if ok is True else ("logged_out" if ok is False else "unknown")
            try:
                u = pg.url
            except Exception:
                u = ""
            return {"id": s["id"], "name": s["name"], "state": st, "url": u, "default": s.get("default", True)}
        data["sites"] = await asyncio.gather(*[one(s) for s in sites])
        await browser.close()
        await pw.stop()
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(f"浏览器: {'在线 ' + ver if alive else '未启动（跑 login/run 时会自动启动）'}")
    label = {"logged_in": "已登录 ✅", "logged_out": "未登录 ⏳", "no_tab": "未打开标签页", "no_browser": "浏览器未启动", "unknown": "状态未知"}
    for r in data["sites"]:
        print(f"  {r['name']:8s} {label.get(r['state'], r['state'])}   {r['url'][:70]}")
    return 0


async def cmd_login(cfg, ids, timeout):
    sites = sites_list(cfg, ids)
    browser_launch.ensure()
    pw = await async_playwright().start()
    browser, ctx = await connect(pw)
    pages = {}
    for s in sites:
        try:
            pg = await open_site(ctx, s, fresh=False)
            if not (pg.url or "").startswith("http") or site_host(s) not in pg.url:
                await pg.goto(s["url"], wait_until="domcontentloaded", timeout=60000)
        except Exception:
            pg = find_page(ctx, s)
        pages[s["id"]] = pg
    print(f"已打开 {len(sites)} 个站点标签页，请在专用 Edge 窗口里逐个扫码/登录（登录一次即保存在专用配置里）。")
    t0 = time.time()
    streak = {s["id"]: [] for s in sites}   # 最近几次结果
    last = {}
    while time.time() - t0 < timeout:
        states = {}
        for s in sites:
            pg = pages.get(s["id"])
            ok = await login_state(pg, s, tries=1) if pg is not None else False
            states[s["id"]] = ok
            streak[s["id"]] = (streak[s["id"]] + [ok])[-2:]
            if last.get(s["id"]) != ok:
                icon = "✅ 已登录" if ok else "⏳ 未登录"
                print(f"  [{int(time.time() - t0):3d}s] {s['name']}: {icon}", flush=True)
                last[s["id"]] = ok
        done = all(len(streak[s["id"]]) >= 2 and all(v is True for v in streak[s["id"]]) for s in sites)
        if done:
            await asyncio.sleep(1)
            print(f"全部 {len(sites)} 个站点已登录 ✅")
            await browser.close()
            await pw.stop()
            return 0
        await asyncio.sleep(2)
    miss = [s["name"] for s in sites if not (len(streak[s["id"]]) >= 2 and all(v is True for v in streak[s["id"]]))]
    print(f"超时：还有 {miss} 未登录。登录完成后可再跑 `python cloudnest.py login`。")
    await browser.close()
    await pw.stop()
    return 2


def check_self_heal_text(site):
    """check 某站失败时追加的校准指引：sites.json 配置段原文 + 三步人工校准 + probe 命令提示。"""
    sid = site.get("id", "?")
    name = site.get("name", sid)
    cfg_text = json.dumps(site, ensure_ascii=False, indent=2)
    lines = [f"  ── {name}（{sid}）校准指引（标签页/输入框/登录态任一失败）──",
             "  该站在 sites.json 的配置段原文："]
    lines += ["    " + ln for ln in cfg_text.splitlines()]
    lines.append("  人工校准三步：")
    lines.append(f"    ① 用普通浏览器打开该站 {site.get('url', '')}，确认已登录、能正常提问并看到回答；")
    lines.append("    ② 按 F12 打开 devtools，用元素选择器找到真实的输入框（对应 input）和答案容器（对应 answer / scope）；")
    lines.append(f"    ③ 把新选择器更新到 sites.json 对应字段后重跑：python cloudnest.py check --sites {sid}")
    lines.append(f"  探测命令：python cloudnest.py probe --site {sid}（先看当前页面的输入框/回答容器候选，再改 sites.json）")
    return "\n".join(lines)


async def cmd_check(cfg, ids, as_json):
    errs = validate_sites(cfg)
    sites = sites_list(cfg, ids)
    report = {"config_errors": errs, "browser_alive": False, "browser_version": "", "sites": []}
    alive, ver = browser_launch.cdp_alive()
    report["browser_alive"], report["browser_version"] = alive, ver
    if alive:
        pw = await async_playwright().start()
        try:
            browser, ctx = await connect(pw)
            for s in sites:
                info = {"id": s["id"], "name": s["name"], "tab": False, "input_visible": False,
                        "state": "unknown", "url": "", "missing_fields": [], "captcha": False}
                for k in ("name", "url", "input", "answer"):
                    if not s.get(k):
                        info["missing_fields"].append(k)
                pg = find_page(ctx, s)
                if pg is not None:
                    info["tab"] = True
                    info["url"] = pg.url
                    try:
                        info["input_visible"] = await pg.locator(s["input"]).first.is_visible()
                    except Exception:
                        info["input_visible"] = False
                    ok = await login_state(pg, s)
                    info["state"] = "logged_in" if ok is True else ("logged_out" if ok is False else "unknown")
                    info["captcha"] = await captcha_visible(pg, s)
                report["sites"].append(info)
            await browser.close()
        finally:
            await pw.stop()
    else:
        for s in sites:
            report["sites"].append({"id": s["id"], "name": s["name"], "tab": False, "input_visible": False,
                                    "state": "no_browser", "url": "", "missing_fields": [], "captcha": False})
    bad = 0
    failed_ids = []
    for r in report["sites"]:
        if (r.get("state") != "logged_in" or r.get("missing_fields") or not r.get("input_visible")
                or not r.get("tab") or r.get("captcha")):
            bad += 1
            failed_ids.append(r["id"])
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if (not errs and bad == 0) else 1
    print(f"配置校验: {'✅ 通过' if not errs else '❌ ' + str(len(errs)) + ' 处问题'}")
    for e in errs:
        print(f"  - {e}")
    print(f"专用 Edge: {'在线 ' + ver if alive else '未启动（跑 login 或 run 会自动启动）'}")
    by_id = {s["id"]: s for s in all_sites(cfg)}
    for r in report["sites"]:
        bits = []
        bits.append("标签页 ✓" if r["tab"] else "标签页 ✗")
        bits.append("输入框 ✓" if r["input_visible"] else "输入框 ✗")
        if r.get("captcha"):
            bits.append("验证码 ⚠")
        st = {"logged_in": "已登录 ✓", "logged_out": "未登录 ✗", "no_browser": "未检查", "unknown": "状态未知"}.get(r["state"], r["state"])
        bits.append(st)
        if r["missing_fields"]:
            bits.append("缺字段 " + ",".join(r["missing_fields"]))
        print(f"  {r['name']:8s} " + "  ".join(bits))
    # 失败站追加人工校准指引：配置段原文 + 三步 + probe 提示（--json 模式不追加，保持纯 JSON）
    for sid in failed_ids:
        s = by_id.get(sid)
        if s is not None:
            print(check_self_heal_text(s))
    if not errs and bad == 0:
        print(f"体检通过 ✅ 所选 {len(report['sites'])} 站就绪。")
    else:
        print("建议：0) 若有「验证码 ⚠」，手动打开专用 Edge 点掉验证码再跑；1) `python cloudnest.py login` 登录未登录的站；2) 页面改版时跑 `python cloudnest.py probe --site <id>` 校准选择器（改 sites.json 后重跑 check）；3) 若标签页未打开，跑 `python cloudnest.py login` 让标签页就位。")
    return 0 if (not errs and bad == 0) else 1


async def cmd_probe(cfg, site_id):
    by = {s["id"]: s for s in all_sites(cfg)}
    if site_id not in by:
        raise SystemExit(f"未知站点: {site_id}，可选: {list(by)}")
    s = by[site_id]
    browser_launch.ensure()
    pw = await async_playwright().start()
    browser, ctx = await connect(pw)
    try:
        pg = await open_site(ctx, s, fresh=False)
        if not (pg.url or "").startswith("http") or site_host(s) not in pg.url:
            await pg.goto(s["url"], wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(2)
        pr = await pg.evaluate(JS_PROBE)
        print(f"=== {s['name']} 当前页 {pg.url} ===")
        print("输入框候选:")
        for x in pr.get("inputs", []):
            print("  ", x)
        print("回答容器候选（class 计数 top25）:")
        for k, v in pr.get("candidates", []):
            print(f"  {v:3d}  {k}")
        st = await pg.evaluate(JS_STATE, {"answer_sel": s.get("answer", ""), "scope_sel": s.get("scope", ""),
                                          "busy_sel": s.get("busy", ""), "drop_sel": s.get("drop_sel", "")})
        print(f"按当前配置抓取: text={len(st.get('text', ''))} 字, n={st.get('n')}, busy={st.get('busy')}, links={len(st.get('links', []))}")
        print("当前文本尾部：", (st.get("tail") or st.get("text", ""))[-300:].replace("\n", "⏎"))
    finally:
        await browser.close()
        await pw.stop()
    return 0


# ---------- 核心执行（供 run / retry / followup 复用） ----------

async def _run_sites(ctx, sites, question, timeout, *, out_dir, run_id, mode="ask", parent=None, parent_question=None,
                     template="", tag="", with_sources=False, auto_retry=1, keep_raw=False, baseline_map=None,
                     raw_question=None, progress=None):
    """并发向 sites 提问并落盘。返回 result dict。"""
    t0 = time.time()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if progress is None:
        progress = Progress(out_dir, run_id, question, sites, mode=mode)
    baseline_map = baseline_map or {}

    async def one(s):
        try:
            return await ask_with_retries(
                ctx, s, question, timeout, auto_retry=auto_retry, progress=progress, out_dir=out_dir,
                keep_raw=keep_raw, with_sources=with_sources,
                followup_url=baseline_map.get(s["id"], {}).get("url", ""),
                baseline=baseline_map.get(s["id"], {}).get("baseline"))
        except Exception as e:
            return {"site": s["id"], "name": s["name"], "status": "error",
                    "error": f"{type(e).__name__}: {str(e)[:120]}", "answer": "", "chars": 0,
                    "elapsed": 0.0, "end_reason": "error", "truncated": False, "busy_at_end": False,
                    "attempts": 1, "stages": {}, "url": "", "conversation_url": "", "sources": [],
                    "flags": {"prefix_removed": False, "tail_cut": False}}

    try:
        results = await asyncio.gather(*[one(s) for s in sites])
    except BaseException:
        progress.finish(state="error")
        raise
    results = list(results)
    total = round(time.time() - t0, 1)
    data = build_result(question, raw_question or question, sites, results, mode=mode, parent=parent,
                        parent_question=parent_question, template=template, tag=tag,
                        total_elapsed=total, auto_retry=auto_retry, with_sources=with_sources)
    _write_reports(out_dir, data)
    progress.finish(total, "done")
    return data


async def _prepare_ctx():
    """确保 Edge 在线并返回 (pw, browser, ctx)。调用方负责关闭 browser/pw。"""
    browser_launch.ensure()
    pw = await async_playwright().start()
    browser, ctx = await connect(pw)
    return pw, browser, ctx


async def _close(pw, browser):
    try:
        await browser.close()
    except Exception:
        pass
    try:
        await pw.stop()
    except Exception:
        pass


def _print_round(data, out_dir):
    print(f"问题：{data['question'][:80]}")
    summarize_results(data["results"], data.get("total_elapsed"))
    print(f"用时 {data.get('total_elapsed')}s；结果目录：{out_dir}（result.json/md，report 可用时含 result.html）")
    n = len(data["results"])
    n_ok = sum(1 for r in data["results"] if r.get("status") == "ok")
    print(f"成功 {n_ok}/{n}（{sum(1 for r in data['results'] if r.get('status') == 'incomplete')} 个未完成、{sum(1 for r in data['results'] if r.get('status') not in ('ok', 'incomplete'))} 个失败）")


async def cmd_run(cfg, args):
    sites = resolve_sites(cfg, combine_sites(args), bool(getattr(args, "fast", False)))
    tag = getattr(args, "tag", "") or ""
    template = getattr(args, "template", "") or ""
    tpl_text = load_template(template) if template else ""
    auto_retry = 0 if getattr(args, "no_retry", False) else 1
    keep_raw = bool(getattr(args, "keep_raw", False))
    with_sources = bool(getattr(args, "with_sources", False))
    timeout = int(getattr(args, "timeout", None) if getattr(args, "timeout", None) is not None else 180)

    # 批量：--questions-file
    qfile = getattr(args, "questions_file", "")
    if qfile and getattr(args, "followup", ""):
        raise SystemExit("--questions-file 与 --followup 不能同时使用")
    if qfile:
        questions = read_questions_file(qfile)
        if not questions:
            raise SystemExit("题目文件里没有题目")
        root = resolve_out(args.out, cfg) if args.out else unique_dir(OUT_ROOT, ts_str() + "-batch")
        root.mkdir(parents=True, exist_ok=True)
        interval = float(getattr(args, "interval", 6) or 0)
        print(f"批量提问：{len(questions)} 题，站点 {[s['name'] for s in sites]}，输出 {root}")
        pw, browser, ctx = await _prepare_ctx()
        rows = []
        try:
            for i, raw_q in enumerate(questions, 1):
                q = wrap_template(tpl_text, raw_q)
                qd = root / f"q{i:02d}"
                print(f"[{i}/{len(questions)}] {raw_q[:60]} …", flush=True)
                progress = Progress(qd, qd.name, q, sites, mode="batch")
                data = await _run_sites(ctx, sites, q, timeout, out_dir=qd, run_id=qd.name, mode="batch",
                                        template=template, tag=tag, with_sources=with_sources,
                                        auto_retry=0, keep_raw=keep_raw, raw_question=raw_q, progress=progress)
                summarize_results(data["results"], data.get("total_elapsed"))
                rows.append((i, raw_q, data))
                if interval and i < len(questions):
                    await asyncio.sleep(interval)
        finally:
            await _close(pw, browser)
        lines = ["# 批量提问", "", f"- 时间：{now_str()}", f"- 题目：{len(questions)}", f"- 站点：{'、'.join(s['name'] for s in sites)}", f"- 模板：{template or '无'}", ""]
        lines += ["| # | 问题 | 成功 | 用时(s) | 目录 |", "|---|------|------|--------|------|"]
        for i, raw_q, d in rows:
            ok = sum(1 for r in d["results"] if r.get("status") == "ok")
            lines.append(f"| {i} | {raw_q[:50]} | {ok}/{len(d['results'])} | {d.get('total_elapsed')} | q{i:02d} |")
        (root / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"批量完成：{root}/index.md")
        n_ok = sum(1 for _, _, d in rows for r in d["results"] if r.get("status") == "ok")
        n_all = sum(len(d["results"]) for _, _, d in rows)
        return 0 if n_ok == n_all else 2
    # 单题
    raw_q = resolve_question(args)
    if not raw_q:
        raise SystemExit("请用 --question / --question-file / --questions-file 提供问题")
    q = wrap_template(tpl_text, raw_q)
    followup_dir = getattr(args, "followup", "") or ""
    if followup_dir:
        return await _do_followup(cfg, args, sites, followup_dir, raw_q, q, tpl_text, tag, timeout, auto_retry,
                                  keep_raw, with_sources)
    out_dir = resolve_out(args.out, cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    progress = Progress(out_dir, out_dir.name, q, sites, mode="ask")
    print(f"云巢智协 CloudNest v{VERSION}：并发提问 {[s['name'] for s in sites]}（超时 {timeout}s，自动重试 {'开' if auto_retry else '关'}）", flush=True)
    pw, browser, ctx = await _prepare_ctx()
    try:
        data = await _run_sites(ctx, sites, q, timeout, out_dir=out_dir, run_id=out_dir.name, mode="ask",
                                template=template, tag=tag, with_sources=with_sources,
                                auto_retry=auto_retry, keep_raw=keep_raw, raw_question=raw_q, progress=progress)
    finally:
        await _close(pw, browser)
    _print_round(data, out_dir)
    return exit_code(data["results"])


def combine_sites(args):
    parts = []
    if getattr(args, "sites", ""):
        parts.append(args.sites)
    for x in getattr(args, "site", None) or []:
        parts.append(x)
    return ",".join(parts)


async def _do_followup(cfg, args, sites, prev_dir, raw_q, q, tpl_text, tag, timeout, auto_retry, keep_raw, with_sources):
    prev_dir = resolve_run_dir(prev_dir)
    try:
        prev = json.loads((prev_dir / "result.json").read_text(encoding="utf-8"))
    except Exception as e:
        raise SystemExit(f"读取 {prev_dir}/result.json 失败：{e}")
    prev_by = {r["site"]: r for r in prev.get("results") or []}
    # 追问目标：显式给了 --sites 就尊重（校验站点确实问过且有会话地址）；否则用旧轮次里有会话地址的站
    want = [x.strip() for x in (combine_sites(args) or "").split(",") if x.strip()]
    if want:
        unknown = [w for w in want if w not in prev_by]
        if unknown:
            raise SystemExit("--sites 里有上一轮没问过的站点：" + ", ".join(unknown))
        sites = [s for s in sites if s["id"] in want]
    else:
        sites = [s for s in sites if (prev_by.get(s["id"], {}).get("conversation_url") or prev_by.get(s["id"], {}).get("url"))]
    if not sites:
        raise SystemExit("上一轮没有任何站点的会话地址，无法追问")
    baseline_map = {}
    for s in sites:
        old = prev_by.get(s["id"], {})
        url = old.get("conversation_url") or old.get("url") or ""
        if not url:
            raise SystemExit(f"{s['name']} 上一轮没有会话地址，无法追问")
        baseline_map[s["id"]] = {"url": url, "baseline": None}
    out_dir = resolve_out(args.out, cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    progress = Progress(out_dir, out_dir.name, q, sites, mode="followup")
    print(f"云巢智协 CloudNest v{VERSION}：追问 {[s['name'] for s in sites]}（基于 {prev_dir.name}，超时 {timeout}s）", flush=True)
    pw, browser, ctx = await _prepare_ctx()
    try:
        data = await _run_sites(ctx, sites, q, timeout, out_dir=out_dir, run_id=out_dir.name, mode="followup",
                                parent=rel_to_base(prev_dir), parent_question=prev.get("question", ""),
                                template=tpl_text, tag=tag, with_sources=with_sources, auto_retry=auto_retry,
                                keep_raw=keep_raw, baseline_map=baseline_map, raw_question=raw_q, progress=progress)
    finally:
        await _close(pw, browser)
    _print_round(data, out_dir)
    return exit_code(data["results"])


async def cmd_followup(cfg, args):
    sites = sites_list(cfg, combine_sites(args))
    raw_q = resolve_question(args)
    if not raw_q:
        raise SystemExit("请用 --question 提供追问内容")
    template = getattr(args, "template", "") or ""
    tpl_text = load_template(template) if template else ""
    q = wrap_template(tpl_text, raw_q)
    auto_retry = 0 if getattr(args, "no_retry", False) else 1
    timeout = int(getattr(args, "timeout", None) if getattr(args, "timeout", None) is not None else 180)
    return await _do_followup(cfg, args, sites, args.dir, raw_q, q, tpl_text, getattr(args, "tag", "") or "",
                              timeout, auto_retry,
                              bool(getattr(args, "keep_raw", False)), bool(getattr(args, "with_sources", False)))


async def cmd_retry(cfg, args):
    run_dir = resolve_run_dir(args.dir)
    try:
        old = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    except Exception as e:
        raise SystemExit(f"读取 {run_dir}/result.json 失败：{e}")
    by_id = {s["id"]: s for s in all_sites(cfg)}
    old_res = old.get("results") or []
    want = [x.strip() for x in (combine_sites(args) or "").split(",") if x.strip()]
    if want:
        unknown = [w for w in want if w not in {r["site"] for r in old_res}]
        if unknown:
            raise SystemExit("--sites 里有上一轮没问过的站点：" + ", ".join(unknown))
    targets = []
    for r in old_res:
        if r.get("status") == "ok":
            continue
        if want and r["site"] not in want:
            continue
        if r["site"] in by_id:
            targets.append(by_id[r["site"]])
    if not targets:
        print("没有需要补跑的站点（全部已完成，或所选站点里没有失败站）。")
        return 0
    timeout = int(getattr(args, "timeout", None) if getattr(args, "timeout", None) is not None else 180)
    auto_retry = 0 if getattr(args, "no_retry", False) else 1
    question = old.get("question") or old.get("raw_question") or ""
    mode_followup = old.get("mode") == "followup"
    t_retry = time.time()
    all_sites_objs = [by_id[r["site"]] for r in old_res if r["site"] in by_id]
    progress = Progress(run_dir, run_dir.name, question, all_sites_objs, mode="retry")
    for r in old_res:
        if r.get("status") == "ok" and r["site"] in by_id:
            progress.update(by_id[r["site"]], phase="done", status="ok", chars=r.get("chars", 0),
                            end_reason=r.get("end_reason", ""), elapsed=r.get("elapsed", 0),
                            stages=r.get("stages", {}))
    print(f"补跑 {[s['name'] for s in targets]}（问题：{question[:60]}…；超时 {timeout}s）", flush=True)
    pw, browser, ctx = await _prepare_ctx()
    old_by_site = {r["site"]: r for r in old_res}

    async def one(s):
        try:
            fu = ""
            if mode_followup:
                r0 = old_by_site[s["id"]]
                fu = r0.get("conversation_url") or r0.get("url") or ""
            return await ask_with_retries(ctx, s, question, timeout, auto_retry=auto_retry,
                                          progress=progress, out_dir=run_dir,
                                          keep_raw=bool(getattr(args, "keep_raw", False)),
                                          with_sources=bool(old.get("meta", {}).get("with_sources", False)),
                                          followup_url=fu, baseline=None)
        except Exception as e:
            return {"site": s["id"], "name": s["name"], "status": "error",
                    "error": f"{type(e).__name__}: {str(e)[:120]}", "answer": "", "chars": 0,
                    "elapsed": 0.0, "end_reason": "error", "truncated": False, "busy_at_end": False,
                    "attempts": 1, "stages": {}, "url": "", "conversation_url": "", "sources": [],
                    "flags": {"prefix_removed": False, "tail_cut": False}}

    try:
        new_results = await asyncio.gather(*[one(s) for s in targets])
    finally:
        await _close(pw, browser)
    new_by = {r["site"]: r for r in new_results}
    merged = []
    for r in old_res:
        if r["site"] in new_by:
            nr = new_by[r["site"]]
            nr["attempts"] = int(r.get("attempts", 1) or 1) + int(nr.get("attempts", 1) or 1)
            merged.append(nr)
        else:
            merged.append(r)
    for s in targets:   # 旧结果里没有的站（理论上不会有）
        if s["id"] not in {r["site"] for r in merged}:
            merged.append(new_by[s["id"]])
    old["results"] = merged
    old["retried_at"] = now_str()
    old["retried_elapsed"] = round(time.time() - t_retry, 1)
    old.setdefault("meta", {})["auto_retry"] = auto_retry
    old["time"] = old.get("time") or now_str()
    _write_reports(run_dir, old)
    progress.finish(round(time.time() - t_retry, 1), "done")
    summarize_results(merged)
    n_ok = sum(1 for r in merged if r.get("status") == "ok")
    print(f"补跑完成：成功 {n_ok}/{len(merged)}；已更新 {run_dir}/result.md|html|json（补跑时间 {old['retried_at']}）")
    return exit_code(merged)


# ---------- 协同收敛（converge）：多站初答 → 互评 → 主站终稿 ----------

CRITIQUE_PROMPT = ("请审阅下面这份来自另一个AI的回答，指出其中的事实错误、遗漏或可改进之处，"
                   "直接分点列出，不要复述原文：\n\n{答案}")
FINAL_PROMPT = ("综合以下各方评审意见，给出最终修订版答案，保持原有结构，在原文基础上直接修改，"
                "不要解释修改过程：\n\n{汇总}")
MAIN_ANSWER_LIMIT = 1500       # phase2：主站答案发给评审站前截断字数
CRITIQUE_SUMMARY_LIMIT = 2500   # phase3：评审汇总发给主站前截断字数
CRITIQUE_LABEL = {"ok": "✅ 完成", "failed": "❌ 失败", "skipped": "⏭ 跳过"}


def truncate_text(text, limit):
    """按字符数截断（首尾去空白）；limit<=0 表示不截。"""
    t = (text or "").strip()
    if limit and limit > 0 and len(t) > limit:
        return t[:limit]
    return t


def pick_main_site(results, judge=""):
    """选主站：--judge 指定则用它；否则启发式 = end_reason 为 ok/stable（或 status ok）优先，
    其次字数最多。返回站点 id；results 为空返回空串。"""
    if judge:
        return judge
    if not results:
        return ""

    def key(r):
        end_ok = 1 if (r.get("end_reason") in ("ok", "stable") or r.get("status") == "ok") else 0
        chars = r.get("chars")
        if chars is None:
            chars = count_chars(r.get("answer", ""))
        return (end_ok, int(chars or 0))

    return max(results, key=key).get("site", "")


def build_critique_prompt(main_answer, limit=MAIN_ANSWER_LIMIT):
    """phase2 追问词：固定评审词 + 主站答案（截断 1500 字）。"""
    return CRITIQUE_PROMPT.replace("{答案}", truncate_text(main_answer, limit))


def build_final_prompt(main_answer, critiques=None, skip_critique=False, limit=CRITIQUE_SUMMARY_LIMIT):
    """phase3 追问词：固定终稿词 + 评审汇总（截断 2500 字）。
    --skip-critique 或没有任何成功评审时，用主站初答当汇总（让主站基于初答自我修订）。"""
    parts = []
    if not skip_critique:
        for c in critiques or []:
            if c.get("status") == "ok" and (c.get("answer") or "").strip():
                parts.append(f"【{c.get('site', '')} 的评审意见】\n{(c.get('answer') or '').strip()}")
    summary = "\n\n".join(parts) if parts else (main_answer or "").strip()
    return FINAL_PROMPT.replace("{汇总}", truncate_text(summary, limit))


def _error_result(site, e):
    """单站异常兜底：沿用 run 的 result 对象结构。"""
    return {"site": site["id"], "name": site["name"], "status": "error",
            "error": f"{type(e).__name__}: {str(e)[:120]}", "answer": "", "chars": 0,
            "elapsed": 0.0, "end_reason": "error", "truncated": False, "busy_at_end": False,
            "attempts": 1, "stages": {}, "url": "", "conversation_url": "", "sources": [],
            "flags": {"prefix_removed": False, "tail_cut": False}}


def build_converge_result(question, tag, results, main_site, judge="", skip_critique=False,
                          critiques=None, final=None, total_elapsed=0.0, phase1_mode="ask"):
    """拼 converge-1 的 result.json 结构（字段严格照 v2.1 契约）。"""
    return {
        "schema": "converge-1",
        "mode": "converge",
        "question": question,
        "tag": tag or "",
        "created_at": now_str(),
        "total_elapsed": round(float(total_elapsed or 0.0), 1),
        "phase1": {"mode": phase1_mode, "results": list(results or [])},
        "main_site": main_site or "",
        "judge": judge or "",
        "skip_critique": bool(skip_critique),
        "critiques": list(critiques or []),
        "final": final or {"site": main_site or "", "status": "failed", "answer": "",
                           "end_reason": "error", "degraded": True},
    }


def converge_exit_code(data):
    """converge 退出码：全部阶段关键站成功=0；final 失败（degraded）或 phase1 全败=1；
    其余部分成功=2（与 exit_code 一致的宽容度）。评审失败计时为部分成功。"""
    p1 = ((data or {}).get("phase1") or {}).get("results") or []
    fin = (data or {}).get("final") or {}
    if not p1:
        return 1
    p1_exit = exit_code(p1)          # 0=全部 ok；2=部分 ok；1=全败
    if fin.get("degraded") or p1_exit == 1:
        return 1
    crit_failed = any(c.get("status") == "failed" for c in (data.get("critiques") or []))
    if p1_exit == 0 and not crit_failed and fin.get("status") == "ok":
        return 0
    return 2


def render_converge_md(data):
    """纯本地拼 result.md：# 最终答案 + 各站初答摘要 + 评审意见 + 元信息（不依赖 report.py）。"""
    p1 = ((data or {}).get("phase1") or {}).get("results") or []
    names = {r.get("site"): r.get("name") or r.get("site") for r in p1}
    main = data.get("main_site") or ""
    fin = data.get("final") or {}
    crits = data.get("critiques") or []
    lines = ["# 最终答案", ""]
    if fin.get("degraded"):
        lines += [f"> ⚠️ 主站终稿失败（{fin.get('end_reason') or 'error'}），已回退为主站初答，标记 degraded。", ""]
    ans = (fin.get("answer") or "").strip()
    lines += [ans if ans else "（无最终答案）", ""]
    # 各站初答摘要
    lines += ["## 各站初答摘要", ""]
    for r in p1:
        sid = r.get("site") or ""
        mark = "（主站）" if sid == main else ""
        head = (f"### {r.get('name') or sid}（{sid}）{mark} · "
                f"{STATUS_LABEL.get(r.get('status'), r.get('status') or '')}")
        if r.get("chars"):
            head += f" · {r.get('chars')} 字"
        lines += [head, ""]
        a = (r.get("answer") or "").strip()
        if a:
            lines += [a if len(a) <= 300 else a[:300].rstrip() + "…", ""]
        else:
            lines += [f"（无回答{('：' + str(r.get('error'))) if r.get('error') else ''}）", ""]
    # 评审意见
    lines += ["## 评审意见", ""]
    if not crits:
        lines += ["（本轮没有评审意见）", ""]
    for c in crits:
        sid = c.get("site") or ""
        cname = names.get(sid, sid)
        label = CRITIQUE_LABEL.get(c.get("status"), c.get("status") or "")
        extra = ""
        if c.get("status") == "failed" and c.get("error"):
            extra = "：" + str(c.get("error"))
        elif c.get("status") == "skipped" and c.get("error"):
            extra = "（" + str(c.get("error")) + "）"
        lines += [f"### {cname}（{sid}）· {label}{extra}", ""]
        a = (c.get("answer") or "").strip()
        if a:
            lines += [a, ""]
    # 元信息
    lines += ["## 元信息", ""]
    lines += [
        f"- 问题：{data.get('question', '')}",
        f"- 标签：{data.get('tag') or '（无）'}",
        f"- 生成时间：{data.get('created_at', '')}",
        f"- 总用时：{data.get('total_elapsed', 0)}s",
        f"- 主站：{names.get(main, main)}（{main}）" +
        ("，由 --judge 指定" if data.get("judge") else "，启发式选出（end_reason ok/stable 优先，其次字数最多）"),
        f"- 跳过评审：{'是（--skip-critique）' if data.get('skip_critique') else '否'}",
        f"- 初答：{len(p1)} 站（{sum(1 for r in p1 if r.get('status') == 'ok')} 站 ok）；评审：{len(crits)} 站；"
        f"最终：{'degraded（回退主站初答）' if fin.get('degraded') else (fin.get('status') or '')}",
        f"- 截断设置：主站答案 {MAIN_ANSWER_LIMIT} 字；评审汇总 {CRITIQUE_SUMMARY_LIMIT} 字",
    ]
    return "\n".join(lines).rstrip() + "\n"


class _LiveEngine:
    """converge 在线引擎：整条命令只开一次专用 Edge，phase1/2/3 复用同一上下文（不单独抢锁）。"""

    def __init__(self):
        self.pw = None
        self.browser = None
        self.ctx = None

    async def open(self):
        self.pw, self.browser, self.ctx = await _prepare_ctx()

    async def ask(self, site, question, timeout, *, auto_retry=1, followup_url="", out_dir=None,
                  keep_raw=False, progress=None):
        return await ask_with_retries(self.ctx, site, question, timeout, auto_retry=auto_retry,
                                      followup_url=followup_url, out_dir=out_dir, keep_raw=keep_raw,
                                      progress=progress)

    async def close(self):
        if self.pw is not None or self.browser is not None:
            await _close(self.pw, self.browser)


def _converge_site_name(site):
    """站点显示名（优先 name，缺省回退 id）。"""
    return site.get("name") or site.get("id") or "?"


def converge_phase1_line(site, res):
    """phase1 单站完成/失败的一行实时回显（由调用方 print(..., flush=True)）。"""
    name = _converge_site_name(site)
    elapsed = float(res.get("elapsed") or 0)
    if res.get("status") in ("ok", "incomplete") and (res.get("answer") or "").strip():
        chars = res.get("chars")
        if chars is None:
            chars = count_chars(res.get("answer") or "")
        return f"[1/3 初答] ✅ 完成 {name}：{elapsed:.1f}s，{chars} 字"
    reason = str(res.get("error") or res.get("end_reason") or res.get("status") or "失败")[:80]
    return f"[1/3 初答] ❌ 失败 {name}：{reason}（{elapsed:.1f}s）"


def converge_phase2_line(site, critique, elapsed=0.0):
    """phase2 单站评审完成/失败/跳过的一行实时回显。"""
    name = _converge_site_name(site)
    st = critique.get("status")
    elapsed = float(elapsed or 0)
    if st == "ok":
        return f"[2/3 评审] ✅ 完成 {name}：{elapsed:.1f}s，{count_chars(critique.get('answer') or '')} 字"
    if st == "skipped":
        return f"[2/3 评审] ⏭ 跳过 {name}：{critique.get('error') or '跳过'}"
    return f"[2/3 评审] ❌ 失败 {name}：{str(critique.get('error') or '评审失败')[:80]}（{elapsed:.1f}s）"


def converge_phase3_start_line(site, timeout):
    """phase3 开始：主站出终稿的提示行。"""
    return f"[3/3 终稿] 主站 {_converge_site_name(site)} 出终稿…（超时 {timeout}s）"


def converge_phase3_line(site, final, elapsed=0.0):
    """phase3 完成/降级的一行实时回显。"""
    name = _converge_site_name(site)
    elapsed = float(elapsed or 0)
    if final.get("degraded"):
        if not (final.get("answer") or "").strip():
            return f"[3/3 终稿] ⚠️ {name}：主站初答为空，跳过终稿（degraded）"
        return (f"[3/3 终稿] ❌ 失败 {name}：{final.get('end_reason') or 'error'}；"
                f"已回退主站初答（degraded，{elapsed:.1f}s）")
    return (f"[3/3 终稿] ✅ 完成 {name}：{elapsed:.1f}s，"
            f"{count_chars(final.get('answer') or '')} 字")


async def converge_core(sites, question, timeout, out_dir, *, judge="", skip_critique=False,
                        keep_raw=False, tag="", engine=None, progress=None, echo=True):
    """协同收敛主流程（离线可注入 fake engine 测试）：
      phase1 并发初答（复用 ask 引擎）→ 选主站 → phase2 其余站按自己的 conversation_url 评审
      → phase3 主站按自己的 conversation_url 出最终修订版（失败回退主站初答并标 degraded）。
    落盘：result.json / result.md / progress.json；--keep-raw 时各站 <site>.raw.html 由 ask 引擎写出。
    实时可见性：phase1 逐站完成即打印一行，phase2 每站评审完成/失败/跳过一行，phase3 开始/完成各一行
    （只走 stdout，不改进 progress.json 结构；echo=False 供离线测试静默）。
    返回 converge-1 的 result dict。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sites = list(sites)
    if not sites:
        raise SystemExit("converge 没有可用站点")
    site_ids = [s["id"] for s in sites]
    if judge and judge not in site_ids:
        raise SystemExit(f"--judge 指定的站点未参与本轮：{judge}（可选：{', '.join(site_ids)}）")
    t0 = time.time()
    # 追问轮（phase2 评审 / phase3 终稿）的单站落盘与调试输出统一进 _rounds/，
    # 不覆盖 phase1 的 <site>.json / <site>.raw.html；评审与终稿另存 critiques.json / final.json。
    rounds_dir = out_dir / "_rounds"
    rounds_dir.mkdir(parents=True, exist_ok=True)
    if progress is None:
        progress = Progress(out_dir, out_dir.name, question, sites, mode="converge")
    by_cfg = {s["id"]: s for s in sites}
    eng = engine or _LiveEngine()

    def say(msg):
        """实时回显到 stdout（flush=True）；echo=False 时静默。"""
        if echo:
            print(msg, flush=True)

    try:
        await eng.open()
        # ---- phase1：并发初答（逐站完成即回显，结果顺序仍按 sites 排列） ----
        say(f"[1/3 初答] 并发提问 {len(sites)} 站：{'、'.join(_converge_site_name(s) for s in sites)}…")
        results_by_id = {}

        async def ask_p1(s):
            try:
                r = await eng.ask(s, question, timeout, auto_retry=1, followup_url="",
                                  out_dir=out_dir, keep_raw=keep_raw, progress=progress)
            except Exception as e:
                r = _error_result(s, e)
            results_by_id[s["id"]] = r
            say(converge_phase1_line(s, r))
            return r

        tasks = [asyncio.create_task(ask_p1(s)) for s in sites]
        for fut in asyncio.as_completed(tasks):
            await fut
        results = [results_by_id[s["id"]] for s in sites]
        res_by = {r.get("site"): r for r in results}
        main_site = pick_main_site(results, judge)
        main_res = res_by.get(main_site, {})
        main_conv = main_res.get("conversation_url") or ""
        main_answer = (main_res.get("answer") or "").strip()
        other_sites = [s for s in sites if s["id"] != main_site]

        # ---- phase2：其余各站评审（--skip-critique 或主站初答为空则跳过） ----
        if skip_critique:
            say(f"[2/3 评审] --skip-critique：跳过 {len(other_sites)} 站评审")
            critiques = []
            for s in other_sites:
                c = {"site": s["id"], "status": "skipped", "answer": "",
                     "error": "已指定 --skip-critique，跳过评审"}
                critiques.append(c)
                say(converge_phase2_line(s, c))
        elif not main_answer:
            say(f"[2/3 评审] 主站初答为空，跳过 {len(other_sites)} 站评审")
            critiques = []
            for s in other_sites:
                c = {"site": s["id"], "status": "skipped", "answer": "",
                     "error": "主站初答为空，跳过评审"}
                critiques.append(c)
                say(converge_phase2_line(s, c))
        else:
            critique_prompt = build_critique_prompt(main_answer)
            say(f"[2/3 评审] 主站 {_converge_site_name(by_cfg.get(main_site, {'id': main_site}))} 初答 "
                f"{count_chars(main_answer)} 字 → 其余 {len(other_sites)} 站评审…（超时 {timeout}s）")

            async def one_critique(s):
                r0 = res_by.get(s["id"], {})
                conv = r0.get("conversation_url") or ""
                if not conv:
                    c = {"site": s["id"], "status": "skipped", "answer": "",
                         "error": "初答没有会话地址，跳过评审"}
                    say(converge_phase2_line(s, c))
                    return c
                progress.update(s, phase="critique", status="")
                try:
                    r = await eng.ask(s, critique_prompt, timeout, auto_retry=0, followup_url=conv,
                                      out_dir=rounds_dir, keep_raw=False, progress=progress)
                except Exception as e:
                    r = _error_result(s, e)
                if r.get("status") in ("ok", "incomplete") and (r.get("answer") or "").strip():
                    progress.update(s, phase="critique", status="critique_ok",
                                    chars=r.get("chars", 0), elapsed=r.get("elapsed", 0))
                    c = {"site": s["id"], "status": "ok", "answer": r.get("answer", ""), "error": ""}
                    say(converge_phase2_line(s, c, elapsed=r.get("elapsed", 0)))
                    return c
                err = r.get("error") or r.get("end_reason") or r.get("status") or "评审失败"
                progress.update(s, phase="critique", status="critique_failed",
                                elapsed=r.get("elapsed", 0), error=err)
                c = {"site": s["id"], "status": "failed", "answer": "", "error": err}
                say(converge_phase2_line(s, c, elapsed=r.get("elapsed", 0)))
                return c

            critiques = list(await asyncio.gather(*[one_critique(s) for s in other_sites]))

        # ---- phase3：主站出最终修订版；失败回退主站初答并标 degraded ----
        s_main = by_cfg[main_site]
        if not main_answer:
            final = {"site": main_site, "status": "failed", "answer": "",
                     "end_reason": main_res.get("end_reason") or "no_main_answer", "degraded": True}
            progress.update(s_main, phase="final", status="degraded", error=final["end_reason"])
            say(converge_phase3_line(s_main, final))
        else:
            final_prompt = build_final_prompt(main_answer, critiques, skip_critique=skip_critique)
            progress.update(s_main, phase="final", status="")
            say(converge_phase3_start_line(s_main, timeout))
            try:
                r = await eng.ask(s_main, final_prompt, timeout, auto_retry=0, followup_url=main_conv,
                                  out_dir=rounds_dir, keep_raw=False, progress=progress)
            except Exception as e:
                r = _error_result(s_main, e)
            if r.get("status") in ("ok", "incomplete") and (r.get("answer") or "").strip():
                final = {"site": main_site, "status": r.get("status") or "ok",
                         "answer": r.get("answer", ""), "end_reason": r.get("end_reason") or "stable",
                         "degraded": False}
                progress.update(s_main, phase="final", status=final["status"],
                                chars=r.get("chars", 0), elapsed=r.get("elapsed", 0))
            else:
                final = {"site": main_site, "status": "failed", "answer": main_answer,
                         "end_reason": r.get("end_reason") or r.get("status") or "error", "degraded": True}
                progress.update(s_main, phase="final", status="degraded", error=final["end_reason"])
            say(converge_phase3_line(s_main, final, elapsed=r.get("elapsed", 0)))

        total = round(time.time() - t0, 1)
        data = build_converge_result(question, tag, results, main_site, judge=judge,
                                     skip_critique=skip_critique, critiques=critiques,
                                     final=final, total_elapsed=total)
        (out_dir / "result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / "result.md").write_text(render_converge_md(data), encoding="utf-8")
        # 分阶段留档：评审与终稿单独成文件（result.json 结构不变，phase1 单站文件不被覆盖）
        (out_dir / "critiques.json").write_text(
            json.dumps(critiques, ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / "final.json").write_text(
            json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
        progress.finish(total, "done")
        return data
    except BaseException:
        try:
            progress.finish(state="error")
        except Exception:
            pass
        raise
    finally:
        try:
            await eng.close()
        except Exception:
            pass


def _print_converge(data, out_dir):
    """终端回显：初答结果 + 主站/评审概况 + 最终答案状态 + 目录。"""
    print(f"问题：{data['question'][:80]}")
    res = (data.get("phase1") or {}).get("results") or []
    summarize_results(res, data.get("total_elapsed"))
    names = {r.get("site"): r.get("name") or r.get("site") for r in res}
    main = data.get("main_site") or ""
    crit = data.get("critiques") or []
    c_ok = sum(1 for c in crit if c.get("status") == "ok")
    c_fail = sum(1 for c in crit if c.get("status") == "failed")
    c_skip = sum(1 for c in crit if c.get("status") == "skipped")
    print(f"主站：{names.get(main, main)}（{main}，{'--judge 指定' if data.get('judge') else '启发式'}）；"
          f"评审 {len(crit)} 站：{c_ok} 成功 / {c_fail} 失败 / {c_skip} 跳过")
    fin = data.get("final") or {}
    if fin.get("degraded"):
        ftxt = f"⚠️ degraded（主站终稿失败：{fin.get('end_reason')}，已回退主站初答）"
    else:
        ftxt = STATUS_LABEL.get(fin.get("status"), fin.get("status") or "失败")
    print(f"最终答案：{ftxt}，{count_chars(fin.get('answer') or '')} 字")
    print(f"用时 {data.get('total_elapsed')}s；结果目录：{out_dir}（result.json/md、critiques.json、final.json；"
          f"追问轮单站输出在 _rounds/；result.md 含最终答案/初答摘要/评审意见/元信息）")


async def cmd_converge(cfg, args):
    """converge 子命令：外层 main 已持 RunLock（内部阶段不再单独抢锁）。"""
    sites = resolve_sites(cfg, getattr(args, "sites", "") or "", bool(getattr(args, "fast", False)))
    q = resolve_question(args)
    if not q:
        raise SystemExit("请用 --question 提供问题")
    judge = (getattr(args, "judge", "") or "").strip()
    if judge and judge not in {s["id"] for s in sites}:
        raise SystemExit(f"--judge 指定的站点未参与本轮：{judge}（可选：{', '.join(s['id'] for s in sites)}）")
    if len(sites) < 2:
        print(f"⚠ 协同收敛至少需要 2 个站点才能互评，本轮仅 {len(sites)} 站："
              f"{'、'.join(s['name'] for s in sites)}；评审将无对象，仅主站出终稿。", flush=True)
    timeout = int(getattr(args, "timeout", None) if getattr(args, "timeout", None) is not None else 180)
    skip_critique = bool(getattr(args, "skip_critique", False))
    keep_raw = bool(getattr(args, "keep_raw", False))
    tag = getattr(args, "tag", "") or ""
    out_dir = resolve_out(getattr(args, "out", ""), cfg) if getattr(args, "out", "") else unique_dir(OUT_ROOT, ts_str() + "-converge")
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"云巢智协 CloudNest v{VERSION} · 协同收敛：{[s['name'] for s in sites]} 初答 → 互评 → 主站终稿"
          f"（超时 {timeout}s，评审 {'跳过' if skip_critique else '开启'}，主站 {judge or '启发式'}，输出 {out_dir.name}）",
          flush=True)
    data = await converge_core(sites, q, timeout, out_dir, judge=judge, skip_critique=skip_critique,
                               keep_raw=keep_raw, tag=tag)
    _print_converge(data, out_dir)
    return converge_exit_code(data)


# ---------- 命令：history / export / board / eval / clean ----------

def cmd_history(cfg, args):
    try:
        import report as report_mod
        rows = report_mod.scan_history(OUT_ROOT)
    except Exception:
        rows = []
        for d in sorted(OUT_ROOT.iterdir(), reverse=True) if OUT_ROOT.exists() else []:
            fp = d / "result.json"
            if not d.is_dir() or not fp.exists():
                continue
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                continue
            ok = sum(1 for r in data.get("results", []) if r.get("status") == "ok" or (("status" not in r) and r.get("answer")))
            rows.append({"dir": d.name, "name": d.name, "time": data.get("time", ""), "question": data.get("question", ""),
                         "tag": data.get("tag", ""), "ok": ok, "total": len(data.get("results", [])),
                         "mode": data.get("mode", "ask"), "total_elapsed": data.get("total_elapsed")})
    grep = getattr(args, "grep", "") or ""
    tag = getattr(args, "tag", "") or ""
    limit = int(getattr(args, "limit", 20) or 20)
    out = []
    for r in rows:
        if grep and grep.lower() not in (r.get("question", "") + " " + r.get("tag", "") + " " + r.get("time", "")).lower():
            continue
        if tag and tag != r.get("tag", ""):
            continue
        out.append(r)
    out = out[:limit]
    if not out:
        print("没有匹配的历史轮次。")
        return 0
    print(f"{'目录':22s} {'时间':20s} {'成功':5s} {'用时':7s} {'问题'}")
    for r in out:
        print(f"{r['dir']:22s} {(r.get('time') or '')[:19]:20s} {r.get('ok', 0)}/{r.get('total', 0)}   {str(r.get('total_elapsed') or ''):>5s}s  {r.get('question', '')[:46]}")
    print(f"\n共 {len(out)} 条（out/ 目录下；打开 out/<目录>/result.md 或 result.html 查看）")
    return 0


def cmd_export(cfg, args):
    run_dir = resolve_run_dir(args.dir)
    fmt = getattr(args, "format", "html") or "html"
    try:
        import report as report_mod
        p = report_mod.export_run(run_dir, fmt)
    except Exception as e:
        # 兜底：直接返回已有文件或自行打包
        if fmt == "html":
            p = run_dir / "result.html"
            if not p.exists():
                raise SystemExit(f"导出失败：{e}")
        elif fmt == "md":
            p = run_dir / "result.md"
            if not p.exists():
                raise SystemExit(f"导出失败：{e}")
        else:
            zip_path = run_dir / "export" / f"{run_dir.name}.zip"
            zip_path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
                for f in run_dir.glob("result.*"):
                    z.write(f, f.name)
            p = zip_path
    print(f"已导出：{p}")
    return 0


def cmd_board(cfg, args):
    try:
        import report as report_mod
        p = report_mod.render_board(OUT_ROOT)
    except Exception as e:
        raise SystemExit(f"看板生成失败（report 模块）：{e}")
    print(f"历史看板：{p}")
    return 0


async def cmd_eval(cfg, args):
    qpath = getattr(args, "questions", "") or str(BASE / "eval" / "黄金题.md")
    questions = read_questions_file(qpath)
    limit = int(getattr(args, "limit", 0) or 0)
    if limit > 0:
        questions = questions[:limit]
    if not questions:
        raise SystemExit(f"没有读到题目：{qpath}")
    sites = sites_list(cfg, combine_sites(args))
    timeout = int(getattr(args, "timeout", 180) or 180)
    interval = float(getattr(args, "interval", 6) or 0)
    root = unique_dir(OUT_ROOT, ts_str() + "-eval")
    root.mkdir(parents=True, exist_ok=True)
    print(f"黄金题评测：{len(questions)} 题 × {[s['name'] for s in sites]}，输出 {root}", flush=True)
    pw, browser, ctx = await _prepare_ctx()
    rows = []
    t_start = time.time()
    try:
        for i, q in enumerate(questions, 1):
            qd = root / f"q{i:02d}"
            print(f"[{i}/{len(questions)}] {q[:60]} …", flush=True)
            progress = Progress(qd, qd.name, q, sites, mode="eval")
            data = await _run_sites(ctx, sites, q, timeout, out_dir=qd, run_id=qd.name, mode="eval",
                                    tag=getattr(args, "tag", "") or "eval", auto_retry=0, progress=progress)
            summarize_results(data["results"], data.get("total_elapsed"))
            rows.append({"i": i, "question": q, "dir": f"q{i:02d}", "total_elapsed": data.get("total_elapsed"),
                         "results": [{"site": r["site"], "name": r["name"], "status": r["status"], "elapsed": r.get("elapsed", 0),
                                      "chars": r.get("chars", 0), "end_reason": r.get("end_reason", "")} for r in data["results"]]})
            if interval and i < len(questions):
                await asyncio.sleep(interval)
    finally:
        await _close(pw, browser)
    # 汇总
    n_sites = len(sites)
    per_site = {s["id"]: {"name": s["name"], "ok": 0, "total": 0} for s in sites}
    status_dist = {}
    succ_q, full_q = 0, 0
    elapsed_all, chars_ok, trunc = [], [], 0
    for row in rows:
        n_ok = sum(1 for r in row["results"] if r["status"] == "ok")
        if n_ok > 0:
            succ_q += 1
        if n_ok == len(row["results"]):
            full_q += 1
        if row["total_elapsed"]:
            elapsed_all.append(row["total_elapsed"])
        for r in row["results"]:
            per_site.setdefault(r["site"], {"name": r["name"], "ok": 0, "total": 0})
            per_site[r["site"]]["total"] += 1
            if r["status"] == "ok":
                per_site[r["site"]]["ok"] += 1
                if r.get("chars"):
                    chars_ok.append(r["chars"])
            if r["status"] == "incomplete":
                trunc += 1
            status_dist[r["status"]] = status_dist.get(r["status"], 0) + 1
    elapsed_all.sort()
    def pct(p):
        if not elapsed_all:
            return None
        k = min(len(elapsed_all) - 1, int(round((len(elapsed_all) - 1) * p)))
        return elapsed_all[k]
    summary = {
        "hive_version": VERSION, "time": now_str(), "question_file": str(qpath), "questions": len(rows),
        "sites": [s["id"] for s in sites], "full_success_questions": full_q, "any_success_questions": succ_q,
        "site_success_rate": {k: round(v["ok"] / v["total"], 3) if v["total"] else 0 for k, v in per_site.items()},
        "site_success": per_site, "status_distribution": status_dist,
        "truncated_answers": trunc,
        "elapsed_p50": pct(0.5), "elapsed_p95": pct(0.95),
        "avg_chars_ok": round(sum(chars_ok) / len(chars_ok)) if chars_ok else 0,
        "wall_seconds": round(time.time() - t_start, 1),
        "rows": [{"i": r["i"], "question": r["question"], "dir": r["dir"], "total_elapsed": r["total_elapsed"],
                  "ok": sum(1 for x in r["results"] if x["status"] == "ok"), "total": len(r["results"]),
                  "statuses": {x["site"]: x["status"] for x in r["results"]}} for r in rows],
    }
    (root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 黄金题回归", "", f"- 时间：{summary['time']}", f"- 题目：{len(rows)} 题；站点：{'、'.join(s['name'] for s in sites)}",
             f"- 整轮全成功题数：{full_q}/{len(rows)}；至少一站成功：{succ_q}/{len(rows)}",
             f"- 各站成功率：" + "；".join(f"{v['name']} {v['ok']}/{v['total']}" for v in per_site.values()),
             f"- 用时(s)：p50 {summary['elapsed_p50']}，p95 {summary['elapsed_p95']}；平均字数(成功) {summary['avg_chars_ok']}",
             f"- 截断(incomplete)：{trunc}；状态分布：{status_dist}", "",
             "| # | 题目 | 成功 | 用时(s) | 状态 |", "|---|------|------|--------|------|"]
    for r in summary["rows"]:
        st = " ".join(f"{k}:{v}" for k, v in r["statuses"].items())
        lines.append(f"| {r['i']} | {r['question'][:40]} | {r['ok']}/{r['total']} | {r['total_elapsed']} | {st} |")
    (root / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n评测汇总：{root}/summary.md")
    print(f"整轮全成功 {full_q}/{len(rows)}；各站成功率 " + "、".join(f"{v['name']} {v['ok']}/{v['total']}" for v in per_site.values()))
    total_res = sum(len(r["results"]) for r in rows)
    total_ok = sum(1 for r in rows for x in r["results"] if x["status"] == "ok")
    if total_res == 0:
        return 1
    if total_ok == total_res:
        return 0
    return 2 if total_ok > 0 else 1


def cmd_clean(cfg, args):
    days = float(getattr(args, "days", 30) or 0)
    do = bool(getattr(args, "yes", False))
    dry = bool(getattr(args, "dry_run", False)) or not do
    now = time.time()
    targets = []
    if OUT_ROOT.exists():
        for d in sorted(OUT_ROOT.iterdir()):
            if not d.is_dir():
                continue
            try:
                age_days = (now - d.stat().st_mtime) / 86400
            except Exception:
                continue
            if age_days < days:
                continue
            if d.stat().st_mtime > now - 3600:
                continue   # 一小时内新建的轮次不清理
            try:
                pr = json.loads((d / "progress.json").read_text(encoding="utf-8"))
                if pr.get("state") == "running":
                    continue
            except Exception:
                pass
            targets.append(d)
    print(f"清理策略：{days:g} 天前（早于 {days:g} 天）的轮次目录；模式={'演练（不删除）' if dry else '实际删除'}")
    for d in targets:
        print(f"  {'[将删除]' if dry else '[删除]'} {d.name}")
    if not targets:
        print("没有符合条件的目录。")
        return 0
    if dry:
        print(f"共 {len(targets)} 个目录待清理。确认后加 --yes 执行：python cloudnest.py clean --days {days:g} --yes")
        return 0
    n = 0
    for d in targets:
        try:
            shutil.rmtree(d)
            n += 1
        except Exception as e:
            print(f"  删除失败 {d.name}: {e}")
    print(f"已删除 {n}/{len(targets)} 个目录。")
    return 0


# ============ 版本检查（update-check）与更新提示 ============

UPDATE_OWNER = "yunyouwuhan-cmyk"
UPDATE_REPO = "cloudnest"
UPDATE_BRANCH = "main"
UPDATE_API = f"https://api.github.com/repos/{UPDATE_OWNER}/{UPDATE_REPO}"
UPDATE_URL = f"https://github.com/{UPDATE_OWNER}/{UPDATE_REPO}"
UPDATE_ZIP = f"https://codeload.github.com/{UPDATE_OWNER}/{UPDATE_REPO}/zip/refs/heads/{UPDATE_BRANCH}"


def _http_get_text(url, timeout=8, headers=None):
    """GET 一段文本：优先系统 curl（兼容 Windows 上的 SSL/代理差异），失败再退回 urllib；都失败返回 None。"""
    cmd = ["curl", "-fsSL", "--max-time", str(max(1, int(timeout)))]
    for k, v in (headers or {}).items():
        cmd += ["-H", f"{k}: {v}"]
    cmd.append(url)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout + 5)
        if r.returncode == 0 and (r.stdout or "").strip():
            return r.stdout
    except Exception:
        pass
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "cloudnest-update-check", **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception:
        return None


def parse_version(text):
    """'2.5.0' / 'v2.5' / 'CloudNest v2.5' → (2, 5, 0)；解析不出返回 None。"""
    m = re.search(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text or "").strip())
    if not m:
        return None
    return tuple(int(x or 0) for x in m.groups())


def compare_versions(a, b):
    """比较版本：a < b 返回 -1，相等 0，a > b 返回 1；解析失败按相等处理。"""
    ta, tb = parse_version(a), parse_version(b)
    if ta is None or tb is None:
        return 0
    n = max(len(ta), len(tb))
    ta, tb = ta + (0,) * (n - len(ta)), tb + (0,) * (n - len(tb))
    return (ta > tb) - (ta < tb)


def fetch_latest_version(timeout=8):
    """取 GitHub 仓库里的最新版本号（VERSION 文件）；几个来源都失败返回 None。"""
    data = _http_get_text(UPDATE_API + "/contents/VERSION?ref=" + UPDATE_BRANCH, timeout,
                          headers={"Accept": "application/vnd.github+json"})
    if data:
        try:
            obj = json.loads(data)
            raw = base64.b64decode(obj.get("content") or "").decode("utf-8", "replace")
            v = raw.strip().splitlines()[0].strip() if raw.strip() else ""
            if parse_version(v):
                return v
        except Exception:
            pass
    for url in (f"https://raw.githubusercontent.com/{UPDATE_OWNER}/{UPDATE_REPO}/{UPDATE_BRANCH}/VERSION",
                f"https://github.com/{UPDATE_OWNER}/{UPDATE_REPO}/raw/{UPDATE_BRANCH}/VERSION"):
        data = _http_get_text(url, timeout)
        if data:
            v = data.strip().splitlines()[0].strip() if data.strip() else ""
            if parse_version(v):
                return v
    return None


def update_check(timeout=8):
    """检查有没有新版本。返回 dict：ok / current / latest / has_update / error / repo / prompt / checked_at。"""
    latest = fetch_latest_version(timeout=timeout)
    info = {
        "ok": latest is not None, "current": VERSION, "latest": latest or "",
        "has_update": None, "error": "", "repo": UPDATE_URL, "url": UPDATE_URL, "zip": UPDATE_ZIP,
        "prompt": "", "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if latest is None:
        info["error"] = "检查失败：连不上 GitHub（或远端还没有 VERSION 文件，稍后再试）"
        return info
    info["has_update"] = compare_versions(VERSION, latest) < 0
    info["prompt"] = (
        "帮我把「云巢智协 CloudNest」升级到最新版 v{latest}（当前 v{current}）："
        "下载 https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{branch} 并解压，"
        "在解压目录里运行：powershell -NoProfile -ExecutionPolicy Bypass -File 升级.ps1 -Dest \"{dest}\" "
        "（保留 profile/ 与 out/，不要删），完成后把输出发我。"
    ).format(latest=latest, current=VERSION, owner=UPDATE_OWNER, repo=UPDATE_REPO,
             branch=UPDATE_BRANCH, dest=str(BASE))
    return info


def cmd_update_check(args):
    """update-check 子命令：退出码 0=已是最新，3=有新版本，2=检查失败。"""
    t = getattr(args, "timeout", 8) or 8
    info = update_check(timeout=t)
    if getattr(args, "json", False):
        print(json.dumps(info, ensure_ascii=False, indent=2))
    elif not info["ok"]:
        print("版本检查失败：" + info["error"])
    elif info["has_update"]:
        print(f"发现新版本 v{info['latest']}（当前 v{info['current']}）→ 建议升级")
        print("更新方式：" + info["prompt"])
    else:
        print(f"云巢智协 v{info['current']} 已是最新版本（远端 v{info['latest']}）")
    if not info["ok"]:
        return 2
    return 3 if info["has_update"] else 0


# ---------- CLI ----------

def build_parser():
    p = argparse.ArgumentParser(prog="cloudnest.py", description=f"云巢智协 CloudNest v{VERSION} —— 本地多 AI 圆桌：并发提问/追问/补跑/历史/评测（专用 Edge + Playwright）")
    p.add_argument("--version", action="version", version=f"云巢智协 CloudNest v{VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="显示各站标签页与登录态")
    s.add_argument("--sites", default="")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("login", help="打开各站点标签页并等用户登录（登录一次保存在专用配置里）")
    s.add_argument("--sites", default="")
    s.add_argument("--timeout", type=int, default=600)
    s = sub.add_parser("check", help="逐站体检：CDP/标签页/输入框/登录态/字段完整性")
    s.add_argument("--sites", default="")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("probe", help="探测站点 DOM（维护选择器用）")
    s.add_argument("--site", required=True)
    s = sub.add_parser("run", help="并发提问（单题 / 批量 / 追问）")
    s.add_argument("-q", "--question", default="")
    s.add_argument("--question-file", default="")
    s.add_argument("--questions-file", default="")
    s.add_argument("--sites", default="")
    s.add_argument("--site", action="append", default=[])
    s.add_argument("--fast", action="store_true", help="快问：只问 sites.json 里 fast=true 的站（不能与 --sites 同用）")
    s.add_argument("--timeout", type=int, default=180)
    s.add_argument("--out", default="")
    s.add_argument("--with-sources", action="store_true", help="收集回答里的外链来源")
    s.add_argument("--template", default="", help="模板名（templates/<名>.md）或路径；{question} 占位替换")
    s.add_argument("--tag", default="")
    s.add_argument("--no-retry", action="store_true", help="关闭瞬态失败自动重试")
    s.add_argument("--keep-raw", action="store_true", help="保存原始回答 HTML（默认不存，隐私）")
    s.add_argument("--followup", default="", help="追问：基于上一轮目录的同一对话继续问")
    s.add_argument("--interval", type=float, default=6.0, help="批量题间隔秒（默认 6）")
    s.add_argument("--progress", action="store_true", help="（始终写 progress.json；保留该参数兼容 workbench）")
    s = sub.add_parser("converge", help="协同收敛：并发初答 → 其余站互评 → 主站出最终修订版（结果在 out/<ts>-converge/）")
    s.add_argument("-q", "--question", default="")
    s.add_argument("--sites", default="")
    s.add_argument("--fast", action="store_true", help="快问：只问 sites.json 里 fast=true 的站（不能与 --sites 同用）")
    s.add_argument("--timeout", type=int, default=180)
    s.add_argument("--judge", default="", help="指定主站 id（默认启发式：end_reason ok 优先，其次字数最多）")
    s.add_argument("--skip-critique", action="store_true", help="跳过 phase2 互评，直接让主站基于初答自我修订")
    s.add_argument("--out", default="", help="指定输出目录（默认 out/<ts>-converge）")
    s.add_argument("--tag", default="")
    s.add_argument("--keep-raw", action="store_true", help="保存 phase1 各站原始回答 HTML（默认不存，隐私）")
    s = sub.add_parser("followup", help="追问（等价 run --followup <目录> -q ...）")
    s.add_argument("dir")
    s.add_argument("-q", "--question", default="")
    s.add_argument("--question-file", default="")
    s.add_argument("--sites", default="")
    s.add_argument("--site", action="append", default=[])
    s.add_argument("--timeout", type=int, default=180)
    s.add_argument("--out", default="")
    s.add_argument("--with-sources", action="store_true")
    s.add_argument("--template", default="")
    s.add_argument("--tag", default="")
    s.add_argument("--no-retry", action="store_true")
    s.add_argument("--keep-raw", action="store_true")
    s = sub.add_parser("retry", help="只重问上一轮里非 ok 的站，成功站原样保留")
    s.add_argument("dir")
    s.add_argument("--sites", default="")
    s.add_argument("--site", action="append", default=[])
    s.add_argument("--timeout", type=int, default=180)
    s.add_argument("--no-retry", action="store_true")
    s.add_argument("--keep-raw", action="store_true")
    s = sub.add_parser("history", help="列出历史轮次")
    s.add_argument("--grep", default="")
    s.add_argument("--tag", default="")
    s.add_argument("--limit", type=int, default=20)
    s = sub.add_parser("export", help="导出轮次（html/md/zip）")
    s.add_argument("dir")
    s.add_argument("--format", choices=["html", "md", "zip"], default="html")
    s = sub.add_parser("board", help="生成 out/board.html 历史看板")
    s = sub.add_parser("eval", help="黄金题回归评测")
    s.add_argument("--questions", default="")
    s.add_argument("--sites", default="")
    s.add_argument("--site", action="append", default=[])
    s.add_argument("--timeout", type=int, default=180)
    s.add_argument("--interval", type=float, default=6.0)
    s.add_argument("--limit", type=int, default=0)
    s.add_argument("--tag", default="")
    s = sub.add_parser("clean", help="清理旧轮次（默认演练，加 --yes 才删）")
    s.add_argument("--days", type=float, default=30)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--yes", action="store_true")
    s = sub.add_parser("update-check", help="检查 GitHub 仓库有没有新版本（退出码：0 已是最新 / 3 有新版本 / 2 检查失败）")
    s.add_argument("--timeout", type=float, default=8)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("version", help="显示版本")
    return p


def main(argv=None):
    parser = build_parser()
    a = parser.parse_args(argv)
    if a.cmd == "version":
        print(f"云巢智协 CloudNest v{VERSION}（schema {SCHEMA_VERSION}）")
        return 0
    if a.cmd == "update-check":
        return cmd_update_check(a)
    cfg = load_config()
    errs = validate_sites(cfg)
    if errs:
        print("sites.json 配置有误：", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        return 1
    if a.cmd == "status":
        return asyncio.run(cmd_status(cfg, a.sites, a.json))
    if a.cmd == "login":
        return asyncio.run(cmd_login(cfg, a.sites, a.timeout))
    if a.cmd == "check":
        return asyncio.run(cmd_check(cfg, a.sites, a.json))
    if a.cmd == "probe":
        return asyncio.run(cmd_probe(cfg, a.site))
    # --fast 与 --sites 互斥：在抢锁/起浏览器之前就报错 exit 2（cmd_run/cmd_converge 里还有同样校验兜底）
    if a.cmd in ("run", "converge") and getattr(a, "fast", False):
        ids = combine_sites(a) if a.cmd == "run" else (getattr(a, "sites", "") or "")
        if ids:
            print("--fast 与 --sites 不能同时使用：快问站点由 sites.json 的 fast 字段决定，请二选一。", file=sys.stderr)
            return 2
    if a.cmd in ("run", "followup", "retry", "eval", "clean", "converge"):
        try:
            with RunLock():
                if a.cmd == "clean":
                    return cmd_clean(cfg, a)
                return asyncio.run(globals()[f"cmd_{a.cmd}"](cfg, a))
        except SystemExit as e:
            if isinstance(e.code, str):
                print(e.code, file=sys.stderr)
                return 1
            return e.code if isinstance(e.code, int) else 1
        except KeyboardInterrupt:
            print("\n已中断。", file=sys.stderr)
            return 130
    if a.cmd == "history":
        return cmd_history(cfg, a)
    if a.cmd == "export":
        return cmd_export(cfg, a)
    if a.cmd == "board":
        return cmd_board(cfg, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
