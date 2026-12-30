# -*- coding: utf-8 -*-
"""cloudnest.py 的离线单测。

覆盖（全部离线，不碰 9222 / 不启浏览器 / 不联网）：
- 模块可安全 import（不会自动执行 main）
- clean_answer（实际签名 clean_answer(site, text) -> (text, flags)，flags 含
  prefix_removed / tail_cut）：去前缀、尾部“相关搜索/相关推荐/相关视频”按 55% 规则截断、
  正文中的同名行保留、代码块/表格保真
- validate_sites：合法配置无错；重复 id / 缺必填字段 / send=click 缺 send_sel /
  stable 非数值等报错
- classify_status / exit_code：结果状态判定与退出码（SPEC §3/A4）
- CLI --help / --version / 各子命令 --help（不触发网络）
- sites.json 字段校验（id 唯一、必填字段、四站齐全、deepseek 与校准字段、
  clean_prefix/clean_cut 规则字段）
- eval/黄金题.md 的格式契约（每行一题、# 与空行与 <!-- --> 注释行跳过、12 题）

说明：clean_answer/validate_sites 的签名以“实际代码”为准，这里用 inspect 做新旧签名
适配（当前实测：validate_sites(cfg={"sites":[...]}) -> list[str]；
clean_answer(site, text) -> (text, {"prefix_removed":bool,"tail_cut":bool})）。
结构 flags（has_table/has_code/has_list）由 report.compute_insights 负责，不在 cloudnest 断言。
"""
import copy
import asyncio
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 导入 cloudnest 前把 argv 置成无害值：即使 cloudnest.py 误在顶层执行 main，也只会打印 usage 退出，
# 不会真的启动 run（同时测试也会因 import 异常而失败，暴露问题）。
_OLD_ARGV = sys.argv[:]
sys.argv = ["cloudnest.py"]
try:
    import cloudnest
    CLOUDNEST_IMPORT_ERROR = None
except BaseException as exc:  # noqa: BLE001 - import 失败要记录并让测试失败
    cloudnest = None
    CLOUDNEST_IMPORT_ERROR = exc
finally:
    sys.argv = _OLD_ARGV

SITES_JSON = ROOT / "sites.json"
EVAL_FILE = ROOT / "eval" / "黄金题.md"


def load_sites_cfg():
    return json.loads(SITES_JSON.read_text(encoding="utf-8"))


def valid_site(site_id="site_a", **overrides):
    s = {
        "id": site_id,
        "name": "站点" + site_id,
        "url": "https://example.com/chat/",
        "input": "textarea",
        "send": "enter",
        "scope": "",
        "answer": ".answer",
        "drop_sel": "",
        "busy": "",
        "stable": 4.0,
    }
    s.update(overrides)
    return s


class CloudNestTestBase(unittest.TestCase):
    def setUp(self):
        if cloudnest is None:
            self.fail("cloudnest.py 导入失败: %r" % (CLOUDNEST_IMPORT_ERROR,))

    def site_cfg(self, site_id="doubao"):
        for s in load_sites_cfg().get("sites", []):
            if s.get("id") == site_id:
                return copy.deepcopy(s)
        self.fail("sites.json 中找不到站点 %r（v2 应保留默认四站）" % site_id)

    def clean(self, text, site_id="doubao"):
        """调用 cloudnest.clean_answer，兼容新旧签名，返回 (text, flags)。"""
        fn = cloudnest.clean_answer
        params = list(inspect.signature(fn).parameters.values())
        site = self.site_cfg(site_id)
        if len(params) >= 2 and params[0].name == "site" and params[1].name in (
            "text", "t", "answer", "raw", "s"
        ):
            out = fn(site, text)  # v1 旧签名 clean_answer(site, text)
        elif len(params) == 1:
            out = fn(text)
        else:
            p1 = params[1].name.lower()
            if p1 in ("prefix", "clean_prefix", "prefixes"):
                arg = site.get("clean_prefix")
            elif p1 in ("cut", "clean_cut", "cuts", "cut_markers"):
                arg = site.get("clean_cut")
            elif p1 in ("site_id", "siteid", "sid", "id"):
                arg = site_id
            else:
                arg = site  # site / cfg / config / cfg_or_prefix / rules
            try:
                out = fn(text, arg)
            except (TypeError, KeyError):
                out = fn(text, site)
        if isinstance(out, tuple) and len(out) >= 1 and isinstance(out[0], str):
            flags = out[1] if len(out) > 1 and isinstance(out[1], dict) else {}
            return out[0], flags
        if isinstance(out, str):
            return out, {}
        self.fail("clean_answer 返回了不可识别的结果: %r" % (out,))

    def validate(self, sites):
        """调用 cloudnest.validate_sites，返回错误字符串列表（兼容 list / {"sites": [...]}）。"""
        fn = cloudnest.validate_sites
        params = list(inspect.signature(fn).parameters.values())
        pname = params[0].name.lower() if params else "sites"
        if pname in ("cfg", "config", "data", "conf"):
            arg = {"sites": sites}
        else:
            arg = sites
        try:
            res = fn(arg)
        except (TypeError, KeyError, AttributeError):
            alt = {"sites": sites} if arg is sites else sites
            res = fn(alt)
        if isinstance(res, str):
            return [res] if res.strip() else []
        self.assertIsInstance(res, list, "validate_sites 应返回错误列表，实际: %r" % (res,))
        return [str(x) for x in res]


# 供 _flag 使用的工具
def _has_flag(flags, key):
    if not flags:
        return None
    for k in (key, "has_" + key):
        if k in flags:
            return bool(flags[k])
    return None


class TestCloudNestModule(CloudNestTestBase):
    def test_module_importable_without_running_main(self):
        self.assertTrue(callable(getattr(cloudnest, "clean_answer", None)), "cloudnest.clean_answer 应可调用")
        self.assertTrue(callable(getattr(cloudnest, "validate_sites", None)), "cloudnest.validate_sites 应可调用")
        self.assertEqual(cloudnest.__name__, "cloudnest")

    def test_main_guard_present(self):
        src = inspect.getsource(cloudnest)
        self.assertRegex(src, r'if\s+__name__\s*==\s*["\']__main__["\']\s*:',
                         "cloudnest.py 顶部应有 if __name__ == \"__main__\": 保护，import 时不得执行 main")

    def test_hive_version_constant(self):
        # 版本常量 2.6.0
        version = getattr(cloudnest, "VERSION", None)
        self.assertIsNotNone(version, "cloudnest.py 应暴露 VERSION（2.6.0）常量")
        self.assertEqual(str(version), "2.6.0")


class TestCleanAnswer(CloudNestTestBase):
    # ---- A2 前缀 ----
    def test_strips_search_prefix(self):
        for n in (0, 3, 12):
            raw = "已完成搜索，找到 %d 篇资料\n\n云巢智协是一个多 AI 对比工具。\n\n报告可以离线查看。" % n
            text, flags = self.clean(raw, "doubao")
            self.assertNotIn("已完成搜索", text, "前缀应被去掉（n=%d）: %r" % (n, text[:40]))
            self.assertNotIn("篇资料", text)
            self.assertTrue(text.startswith("云巢智协是一个多 AI 对比工具"), "前缀后正文应保留: %r" % text[:40])
            self.assertIn("报告可以离线查看", text)
            if "prefix_removed" in flags:
                self.assertTrue(flags["prefix_removed"], "去掉前缀时 flags.prefix_removed 应为 True: %r" % (flags,))

    def test_prefix_only_at_start(self):
        # “已完成搜索，找到 N 篇资料”如果出现在正文中间，不是前缀，不应删除
        raw = "开头正文第一段。\n\n已完成搜索，找到 3 篇资料\n\n后面的正文继续，不应被删。"
        text, flags = self.clean(raw, "doubao")
        self.assertIn("已完成搜索，找到 3 篇资料", text, "正文中的同名行应保留，只有开头前缀才去掉")
        self.assertIn("后面的正文继续", text)
        if "prefix_removed" in flags:
            self.assertFalse(flags["prefix_removed"], "正文中的同名行不是前缀，prefix_removed 应为 False: %r" % (flags,))

    # ---- A2 尾部截断 55% 规则 ----
    def test_cuts_related_search_in_tail(self):
        # 注意：正文里不要出现“相关搜索”字样，否则无法区分“正文同名行”与“尾部标记行”
        body = "这是正文内容，用来检验尾部标记行是否被正确清理，并保证正文足够长。" * 12
        raw = body + "\n\n相关搜索\n1. 云巢智协使用教程\n2. 多AI对比工具\n3. 本地AI工作台"
        text, flags = self.clean(raw, "doubao")
        self.assertNotIn("相关搜索", text, f"出现在正文后 55% 的“相关搜索”应从该行起截断: tail={text[-80:]!r}")
        self.assertNotIn("云巢智协使用教程", text, "相关搜索后的卡片内容应一并截掉")
        self.assertTrue(text.startswith(body[:30]), "正文主体应保留")
        self.assertTrue(text.rstrip().endswith(body[-10:]), "正文主体应完整保留到标记行之前")
        if "tail_cut" in flags:
            self.assertTrue(flags["tail_cut"], "发生尾部截断时 flags.tail_cut 应为 True: %r" % (flags,))

    def test_cuts_related_recommend_and_video_in_tail(self):
        body = "这是一段足够长的回答正文，用来把标记推到全文 55% 之后的位置。" * 12
        for marker in ("相关推荐", "相关视频"):
            raw = body + "\n\n" + marker + "\n卡片内容一\n卡片内容二"
            text, flags = self.clean(raw, "doubao")
            self.assertNotIn(marker, text, "尾部“%s”应被截断" % marker)
            self.assertNotIn("卡片内容一", text)
            self.assertTrue(text.startswith(body[:30]))
            if "tail_cut" in flags:
                self.assertTrue(flags["tail_cut"], "尾部“%s”截断时 tail_cut 应为 True: %r" % (marker, flags))

    def test_keeps_related_search_at_head_or_middle_before_55(self):
        # 出现在正文前 55% 的同名行属于正文，不截断
        tail_body = "这是标记行之后继续展开的正文内容，需要完整保留下来。" * 20
        raw = "相关搜索\n" + tail_body
        text, _ = self.clean(raw, "doubao")
        self.assertIn("相关搜索", text, "位于正文前部的“相关搜索”行应保留（55% 规则）")
        self.assertIn("需要完整保留下来", text)

        part1 = "第一部分正文，介绍背景、目标与约束条件。" * 6
        raw2 = part1 + "\n相关视频\n" + tail_body
        text2, flags2 = self.clean(raw2, "doubao")
        self.assertIn("相关视频", text2, "位于正文前 55% 的“相关视频”同名行应保留")
        self.assertIn("需要完整保留下来", text2)
        if "tail_cut" in flags2:
            self.assertFalse(flags2["tail_cut"], "未发生截断时 tail_cut 应为 False: %r" % (flags2,))

    def test_same_marker_line_in_middle_not_cut_when_tail_is_short(self):
        # 标记行出现在中段、且它之后仍有大量正文（标记整体位置 < 55%）-> 保留
        part1 = "上半部分正文，交代背景与问题定义。" * 4
        part2 = "下半部分正文，给出方案、步骤与结论。" * 12
        raw = part1 + "\n相关推荐\n" + part2
        text, flags = self.clean(raw, "doubao")
        self.assertIn("相关推荐", text, "标记在正文前 55% 时应保留")
        self.assertIn("给出方案、步骤与结论", text)
        if "tail_cut" in flags:
            self.assertFalse(flags["tail_cut"], "未发生截断时 tail_cut 应为 False: %r" % (flags,))

    # ---- 普通文本 ----
    def test_plain_text_unchanged(self):
        raw = "这是一段普通回答。\n\n第二段：结论明确，无需清理。"
        text, flags = self.clean(raw, "doubao")
        self.assertEqual(text, raw)
        for key in ("prefix_removed", "tail_cut"):
            if key in flags:
                self.assertFalse(flags[key], "普通文本不应置位 %s: %r" % (key, flags))

    # ---- A3 代码/表格保真 ----
    def test_preserves_table_and_code_fence(self):
        raw = (
            "## 方案对比\n\n"
            "| 维度 | v1 | v2 |\n"
            "|---|---|---|\n"
            "| 超时处理 | 直接丢弃 | 保留正文并标记截断 |\n"
            "| 报告 | 仅 Markdown | Markdown + HTML |\n\n"
            "示例代码：\n\n"
            "```python\n"
            "def ok_count(results):\n"
            "    # 统计成功站点\n"
            "    return sum(1 for r in results if r.get(\"status\") == \"ok\")\n"
            "```\n\n"
            "以上。"
        )
        text, flags = self.clean(raw, "doubao")
        # 表格：完整保留管道表，不能变成制表符/散行
        self.assertIn("| 维度 | v1 | v2 |", text)
        self.assertIn("|---|---|---|", text)
        self.assertIn("| 超时处理 | 直接丢弃 | 保留正文并标记截断 |", text)
        self.assertIn("| 报告 | 仅 Markdown | Markdown + HTML |", text)
        # 代码围栏与缩进保留
        self.assertIn("```python", text)
        self.assertEqual(sum(1 for ln in text.splitlines() if ln.strip().startswith("```")), 2,
                         "代码围栏应恰有一对，不应被清掉")
        self.assertIn("def ok_count(results):", text)
        self.assertIn("    # 统计成功站点", text, "代码块缩进与注释应保留")
        self.assertIn('    return sum(1 for r in results if r.get("status") == "ok")', text)
        # 该样例不含搜索前缀/尾部相关推荐，clean_answer 的 flags 不应置位
        for key in ("prefix_removed", "tail_cut"):
            if key in flags:
                self.assertFalse(flags[key], "清理不应误改纯表格/代码内容: %s=%r" % (key, flags))

    def test_flags_for_plain_text(self):
        text, flags = self.clean("一段普通的回答，没有任何表格、代码和列表。", "doubao")
        for key in ("table", "code", "list", "has_table", "has_code", "has_list",
                    "prefix_removed", "tail_cut"):
            if key in flags:
                self.assertFalse(flags[key], "普通文本不应把 %s 判为 True: %r" % (key, flags))

    def test_flags_list_detection(self):
        raw = "要点如下：\n\n- 第一条\n- 第二条\n- 第三条\n"
        text, flags = self.clean(raw, "doubao")
        self.assertIn("- 第一条", text)
        self.assertIn("- 第二条", text)
        self.assertIn("- 第三条", text)
        # 若实现提供了结构 flags（table/code/list），列表应被识别；cloudnest 不提供则跳过
        v = _has_flag(flags, "list")
        if v is not None:
            self.assertTrue(v, "含列表时 flags.list 应为 True: %r" % (flags,))


class TestValidateSites(CloudNestTestBase):
    def test_real_sites_json_valid(self):
        cfg = load_sites_cfg()
        errs = self.validate(cfg["sites"])
        self.assertEqual(errs, [], "真实 sites.json 应通过校验，实际错误: %r" % (errs,))

    def test_valid_minimal(self):
        self.assertEqual(self.validate([valid_site("a"), valid_site("b")]), [])

    def test_duplicate_id(self):
        errs = self.validate([valid_site("dup"), valid_site("dup", name="另一个站")])
        self.assertTrue(errs, "重复 id 应报错")
        joined = " ".join(errs).lower()
        self.assertTrue(("id" in joined) or ("重复" in joined) or ("唯一" in joined),
                        "重复 id 的错误信息应能定位问题: %r" % (errs,))

    def test_missing_required_fields(self):
        for field in ("name", "url", "input", "answer"):
            s = valid_site("x")
            s.pop(field, None)
            errs = self.validate([s])
            self.assertTrue(errs, "缺少必填字段 %s 应报错" % field)
            joined = " ".join(errs).lower()
            self.assertIn(field, joined, "缺少 %s 的错误信息应提到字段名: %r" % (field, errs))
        # 空字符串同样视为缺失
        for field in ("url", "input", "answer"):
            s = valid_site("y", **{field: ""})
            errs = self.validate([s])
            self.assertTrue(errs, "必填字段 %s 为空应报错" % field)

    def test_send_click_requires_send_sel(self):
        s = valid_site("c", send="click")
        errs = self.validate([s])
        self.assertTrue(errs, "send=click 但未配置 send_sel 应报错")
        self.assertTrue(any(("send_sel" in e.lower()) or ("发送" in e) for e in errs),
                        "错误信息应提到 send_sel/发送按钮: %r" % (errs,))
        # 配上 send_sel 后合法
        ok = valid_site("c", send="click", send_sel="button.send")
        self.assertEqual(self.validate([ok]), [])

    def test_bad_send_value(self):
        s = valid_site("d", send="magic")
        errs = self.validate([s])
        self.assertTrue(errs, "send 只能是 enter/click，非法值应报错")

    def test_stable_must_be_number(self):
        s = valid_site("e", stable="四秒")
        errs = self.validate([s])
        self.assertTrue(errs, "stable 非数值应报错")
        self.assertTrue(any(("stable" in x.lower()) or ("数值" in x) or ("数字" in x) for x in errs),
                        "错误信息应提到 stable/数值: %r" % (errs,))
        # 数值字符串是否接受不强制；数值类型必须通过
        self.assertEqual(self.validate([valid_site("e2", stable=4)]), [])

    def test_optional_fields_can_be_empty(self):
        s = valid_site("f", scope="", drop_sel="", busy="")
        self.assertEqual(self.validate([s]), [])

    def test_multiple_errors_reported(self):
        bad = [valid_site("g", url=""), valid_site("h", answer="")]
        errs = self.validate(bad)
        self.assertGreaterEqual(len(errs), 2, "多处错误应一并列出: %r" % (errs,))


class TestSitesJson(CloudNestTestBase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_sites_cfg()
        cls.sites = cls.cfg.get("sites", [])
        cls.by_id = {s.get("id"): s for s in cls.sites}

    def test_readable_and_shape(self):
        self.assertIsInstance(self.sites, list)
        self.assertGreaterEqual(len(self.sites), 4)
        for s in self.sites:
            self.assertIsInstance(s, dict)

    def test_ids_unique_and_required(self):
        ids = [s.get("id") for s in self.sites]
        self.assertEqual(len(ids), len(set(ids)), "站点 id 必须唯一: %r" % ids)
        for s in self.sites:
            for field in ("id", "name", "url", "input", "answer"):
                self.assertTrue(isinstance(s.get(field), str) and s.get(field).strip(),
                                "站点 %r 缺必填字段 %s" % (s.get("id"), field))
            self.assertIn(s.get("send", "enter"), ("enter", "click"),
                          "站点 %r 的 send 非法: %r" % (s.get("id"), s.get("send")))
            self.assertIsInstance(s.get("stable"), (int, float),
                                  "站点 %r 的 stable 应为数值" % s.get("id"))

    def test_default_four_sites_present(self):
        # v2.2 起默认队伍=未标 default=false 的站点（豆包/元宝/通义/DeepSeek）；
        # 站点列表可由工作台「站点管理」增删，测试只约束默认标记与最小队伍规模。
        defaults = [s["id"] for s in self.sites if s.get("default") is not False]
        self.assertGreaterEqual(len(defaults), 2, "默认队伍至少应有 2 站: %r" % (defaults,))
        for sid in ("doubao", "yuanbao", "tongyi", "deepseek"):
            if sid in self.by_id:
                self.assertIsNot(self.by_id[sid].get("default"), False,
                                 "%s 不应标为 default=false" % sid)

    def test_deepseek_site(self):
        self.assertIn("deepseek", self.by_id, "sites.json 应新增第 5 站 deepseek")
        ds = self.by_id["deepseek"]
        self.assertIn("deepseek", str(ds.get("name", "")).lower(), "deepseek 站点 name 应含 DeepSeek")
        self.assertTrue(str(ds.get("url", "")).startswith("https://chat.deepseek.com"),
                        "deepseek url 应为 https://chat.deepseek.com/: %r" % ds.get("url"))
        self.assertIn("calibrated", ds, "deepseek 站点应有 calibrated 字段（未实测则 false）")
        self.assertIsInstance(ds["calibrated"], bool, "calibrated 应为布尔值")

    def test_clean_rules_in_sites_json(self):
        # SPEC A2/D2：clean_prefix / clean_cut 放到每站配置里
        for s in self.sites:
            sid = s.get("id")
            self.assertIn("clean_prefix", s, "站点 %s 应有 clean_prefix 字段" % sid)
            self.assertIn("clean_cut", s, "站点 %s 应有 clean_cut 字段" % sid)
        doubao = self.by_id["doubao"]
        prefix_s = json.dumps(doubao.get("clean_prefix"), ensure_ascii=False)
        cut_s = json.dumps(doubao.get("clean_cut"), ensure_ascii=False)
        self.assertIn("已完成搜索", prefix_s, "豆包 clean_prefix 应含“已完成搜索，找到 N 篇资料”规则")
        self.assertIn("相关搜索", cut_s, "豆包 clean_cut 应含“相关搜索”")
        self.assertIn("相关推荐", cut_s, "豆包 clean_cut 应含“相关推荐”")
        self.assertIn("相关视频", cut_s, "豆包 clean_cut 应含“相关视频”")

    def test_calibrated_at_fields(self):
        # B6/D2：每站 calibrated_at（待校准可为空串/null）
        for s in self.sites:
            self.assertIn("calibrated_at", s, "站点 %r 应有 calibrated_at 字段" % s.get("id"))


class TestCli(CloudNestTestBase):
    def run_cli(self, *args, timeout=90):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        return subprocess.run(
            [sys.executable, str(ROOT / "cloudnest.py"), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )

    def out_of(self, proc):
        return (proc.stdout or "") + "\n" + (proc.stderr or "")

    def test_main_help_lists_commands(self):
        p = self.run_cli("--help")
        self.assertEqual(p.returncode, 0, "--help 应退出码 0: %s" % self.out_of(p))
        out = self.out_of(p)
        for cmd in ("status", "login", "run", "check", "probe", "history", "export", "board", "eval", "clean", "version"):
            self.assertIn(cmd, out, "cloudnest.py --help 应列出命令/参数: %s" % cmd)
        self.assertIn("update-check", out, "cloudnest.py --help 应列出 update-check")
        # retry / followup 可能是子命令，也可能是 run 的选项：两处合并检查
        run_help = self.out_of(self.run_cli("run", "--help"))
        combined = out + "\n" + run_help
        self.assertIn("retry", combined, "应提供 retry（子命令或 run --retry）")
        self.assertIn("followup", combined, "应提供 followup（子命令或 run --followup）")

    def test_version(self):
        p = self.run_cli("--version")
        self.assertEqual(p.returncode, 0, "--version 应退出码 0: %s" % self.out_of(p))
        self.assertIn("2.6.0", self.out_of(p), "--version 应输出版本 2.6.0")

    def test_update_check_help(self):
        p = self.run_cli("update-check", "--help")
        self.assertEqual(p.returncode, 0, "update-check --help 应退出码 0: %s" % self.out_of(p))
        out = self.out_of(p)
        self.assertIn("--timeout", out, "update-check 应支持 --timeout")
        self.assertIn("--json", out, "update-check 应支持 --json")

    def test_check_help(self):
        p = self.run_cli("check", "--help")
        self.assertEqual(p.returncode, 0, "check --help 应退出码 0: %s" % self.out_of(p))
        self.assertIn("--sites", self.out_of(p), "check 应支持 --sites")

    def test_run_help_options(self):
        p = self.run_cli("run", "--help")
        self.assertEqual(p.returncode, 0, "run --help 应退出码 0: %s" % self.out_of(p))
        out = self.out_of(p)
        for opt in ("--question", "--sites", "--timeout", "--tag"):
            self.assertIn(opt, out, "run --help 应包含 %s" % opt)
        # C1/C4/C5：长题/来源/批量/模板等新能力（至少以选项或说明出现）
        for opt in ("--with-sources",):
            self.assertIn(opt, out, "run --help 应包含 %s" % opt)

    def test_eval_help(self):
        p = self.run_cli("eval", "--help")
        self.assertEqual(p.returncode, 0, "eval --help 应退出码 0: %s" % self.out_of(p))
        out = self.out_of(p)
        for opt in ("--questions", "--sites", "--timeout", "--limit"):
            self.assertIn(opt, out, "eval --help 应包含 %s" % opt)

    def test_clean_help(self):
        p = self.run_cli("clean", "--help")
        self.assertEqual(p.returncode, 0, "clean --help 应退出码 0: %s" % self.out_of(p))
        out = self.out_of(p)
        for opt in ("--days", "--dry-run", "--yes"):
            self.assertIn(opt, out, "clean --help 应包含 %s" % opt)

    def test_export_help(self):
        p = self.run_cli("export", "--help")
        self.assertEqual(p.returncode, 0, "export --help 应退出码 0: %s" % self.out_of(p))
        out = self.out_of(p)
        for word in ("html", "md", "zip"):
            self.assertIn(word, out, "export --help 应说明格式 %s" % word)

    def test_history_help(self):
        p = self.run_cli("history", "--help")
        self.assertEqual(p.returncode, 0, "history --help 应退出码 0: %s" % self.out_of(p))
        out = self.out_of(p)
        for opt in ("--grep", "--tag", "--limit"):
            self.assertIn(opt, out, "history --help 应包含 %s" % opt)


class TestClassifyStatus(CloudNestTestBase):
    """SPEC §3 状态判定（若 cloudnest 暴露 classify_status）。"""

    def call(self, answer, seen=True, timed_out=False, busy_at_end=False, blocked=False):
        fn = getattr(cloudnest, "classify_status", None)
        if not callable(fn):
            self.skipTest("cloudnest 尚未暴露 classify_status")
        return fn(answer, seen, timed_out, busy_at_end, blocked)

    def test_ok_when_answer_and_not_timed_out(self):
        self.assertEqual(self.call("正文内容", True, False, False, False), "ok")

    def test_incomplete_when_timed_out_with_answer(self):
        self.assertEqual(self.call("正文内容", True, True, False, False), "incomplete",
                         "超时但有正文应判 incomplete（不是 ok 也不是 timeout）")

    def test_timeout_when_no_answer_and_timed_out(self):
        self.assertEqual(self.call("", False, True, False, False), "timeout",
                         "超时且无正文、也没见到回答节点应判 timeout")

    def test_empty_when_no_answer_but_seen(self):
        self.assertEqual(self.call("", True, False, False, False), "empty",
                         "看到了回答节点但提取为空应判 empty")

    def test_blocked_detected(self):
        self.assertEqual(self.call("", False, False, False, True), "blocked",
                         "出现验证码/人机验证应判 blocked")
        self.assertEqual(self.call("", False, True, False, True), "blocked",
                         "blocked 优先于 timeout 判定")


class TestExitCode(CloudNestTestBase):
    """SPEC A4 退出码：0=全部 ok；2=部分 ok 或存在 incomplete；1=没有 ok。"""

    def call(self, statuses):
        fn = getattr(cloudnest, "exit_code", None)
        if not callable(fn):
            self.skipTest("cloudnest 尚未暴露 exit_code")
        return fn([{"status": s} for s in statuses])

    def test_all_ok_is_zero(self):
        self.assertEqual(self.call(["ok", "ok", "ok", "ok"]), 0)

    def test_partial_ok_is_two(self):
        self.assertEqual(self.call(["ok", "incomplete", "timeout", "blocked"]), 2,
                         "部分 ok 应返回 2（存在 incomplete 也算部分）")
        self.assertEqual(self.call(["ok", "ok", "ok"]), 0)
        self.assertEqual(self.call(["ok"]), 0)

    def test_none_ok_is_one(self):
        self.assertEqual(self.call(["timeout", "blocked", "incomplete"]), 1)


class TestQuestionsFileHelpers(CloudNestTestBase):
    """黄金题解析：cloudnest.read_questions_file 应跳过 # / 空行 / <!-- --> 并读出 12 题。"""

    def test_read_questions_file_parses_12(self):
        fn = getattr(cloudnest, "read_questions_file", None)
        if not callable(fn):
            self.skipTest("cloudnest 尚未暴露 read_questions_file")
        qs = fn(str(EVAL_FILE))
        self.assertEqual(len(qs), 12, "read_questions_file 应解析出 12 题，实际 %d: %r" % (len(qs), qs))
        for i, q in enumerate(qs, 1):
            q = q.strip()
            self.assertTrue(q, "第 %d 题不应为空" % i)
            self.assertFalse(q.startswith("#"), "第 %d 题不应是注释: %r" % (i, q))
            self.assertFalse(q.startswith("<!--"), "第 %d 题不应是注释行: %r" % (i, q))

    def test_read_questions_file_skips_temp_comments(self):
        fn = getattr(cloudnest, "read_questions_file", None)
        if not callable(fn):
            self.skipTest("cloudnest 尚未暴露 read_questions_file")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "q.md"
            p.write_text(
                "# 注释\n\n第一题\n<!-- 考察：x -->\n第二题\n\n# 尾注释\n",
                encoding="utf-8",
            )
            qs = [x.strip() for x in fn(str(p))]
            self.assertEqual(qs, ["第一题", "第二题"], "应跳过 # 注释、空行与 <!-- --> 行")


class TestCaptchaDetection(CloudNestTestBase):
    """验证码/风控弹窗快速失败（research-1 稳定性 top3 落地）：
    captcha_sel 可见 → 秒级 blocked/captcha，而不是烧满整个超时；blocked 不进 TRANSIENT 不重试。"""

    class _FakePage:
        def __init__(self, value):
            self._value = value

        async def evaluate(self, js, *args):
            return self._value

    def run_coro(self, coro):
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def test_captcha_sel_configured_for_known_sites(self):
        by = {s["id"]: s for s in load_sites_cfg()["sites"]}
        self.assertTrue(by["doubao"].get("captcha_sel"), "豆包应配置 captcha_sel=#captcha_container")
        self.assertTrue(by["deepseek"].get("captcha_sel"), "DeepSeek 应配置 captcha_sel=.ds-shumei-captcha-modal")
        # 其余站可不配（未观测到验证码弹窗）——可选字段，真实配置必须仍通过校验
        self.assertEqual(self.validate(load_sites_cfg()["sites"]), [])

    def test_true_when_selector_visible(self):
        site = {"id": "x", "captcha_sel": "#captcha_container"}
        self.assertTrue(self.run_coro(cloudnest.captcha_visible(self._FakePage(True), site)))

    def test_false_when_selector_hidden_or_absent(self):
        site = {"id": "x", "captcha_sel": "#captcha_container"}
        self.assertFalse(self.run_coro(cloudnest.captcha_visible(self._FakePage(False), site)))

    def test_false_without_captcha_sel(self):
        # 没配 captcha_sel 的站：不检测、不误报
        self.assertFalse(self.run_coro(cloudnest.captcha_visible(self._FakePage(True), {"id": "x"})))

    def test_blocked_not_in_transient(self):
        # blocked（验证码/未登录/人机验证）不得触发自动重试，否则白烧一倍超时时间
        self.assertNotIn("blocked", cloudnest.TRANSIENT)


class TestWaitReady(CloudNestTestBase):
    """wait_ready 用 evaluate 显式轮询（不再依赖 locator.wait_for/rAF）：
    4 站并发时后台标签的输入框也能在 0.1s 内被认出来，不再出现 ready_timeout。"""

    class _FakePage:
        def __init__(self, vals, closed=False):
            self.vals = list(vals)
            self.calls = 0
            self.closed = closed

        async def evaluate(self, js, *args):
            self.calls += 1
            return self.vals.pop(0) if len(self.vals) > 1 else self.vals[0]

        def is_closed(self):
            return self.closed

    def run_coro(self, coro):
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def test_ready_after_poll(self):
        pg = self._FakePage([False, True])
        r = self.run_coro(cloudnest.wait_ready(pg, {"input": "div.x"}, timeout=3))
        self.assertTrue(r)
        self.assertEqual(pg.calls, 2)

    def test_timeout_returns_false(self):
        pg = self._FakePage([False])
        t = time.time()
        r = self.run_coro(cloudnest.wait_ready(pg, {"input": "div.x"}, timeout=0.4))
        self.assertFalse(r)
        self.assertLess(time.time() - t, 3)
        self.assertGreaterEqual(pg.calls, 1)

    def test_closed_page_returns_false_fast(self):
        class _Closed(self._FakePage):
            async def evaluate(self, js, *args):
                raise RuntimeError("Target page, context or browser has been closed")

        pg = _Closed([False], closed=True)
        t = time.time()
        r = self.run_coro(cloudnest.wait_ready(pg, {"input": "div.x"}, timeout=5))
        self.assertFalse(r)
        self.assertLess(time.time() - t, 2)


class TestEvalQuestions(unittest.TestCase):
    """eval/黄金题.md 的格式契约：每行一题；# 注释、空行、<!-- --> 注释行跳过；12 题。"""

    @classmethod
    def setUpClass(cls):
        cls.lines = EVAL_FILE.read_text(encoding="utf-8").splitlines()

    def parse_questions(self):
        qs = []
        for raw in self.lines:
            line = raw.strip()
            if not line:
                continue
            if line.startswith("#"):
                continue
            if re.match(r"^<!--.*-->$", line):
                continue
            qs.append(line)
        return qs

    def test_file_exists_utf8(self):
        self.assertTrue(EVAL_FILE.is_file(), "缺少 eval/黄金题.md")
        self.assertIn("云巢智协", EVAL_FILE.read_text(encoding="utf-8"))

    def test_twelve_questions(self):
        qs = self.parse_questions()
        self.assertEqual(len(qs), 12, "黄金题应为 12 题，实际 %d 题: %r" % (len(qs), qs))

    def test_question_quality(self):
        qs = self.parse_questions()
        seen = set()
        for i, q in enumerate(qs, 1):
            self.assertGreaterEqual(len(q), 12, "第 %d 题过短: %r" % (i, q))
            self.assertLessEqual(len(q), 250, "第 %d 题过长（应写在一行内且自包含）: %d 字" % (i, len(q)))
            self.assertFalse(q.startswith("#"), "第 %d 题不能以 # 开头（会被当注释跳过）" % i)
            self.assertNotIn("<!--", q, "题干中不应含 HTML 注释")
            self.assertNotIn(q, seen, "题目重复: %r" % q)
            seen.add(q)

    def test_comments_are_standalone(self):
        # 所有 <!-- --> 注释都应是独立行，避免污染题干或解析（# 注释行里提到写法不算）
        for raw in self.lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "<!--" in line or "-->" in line:
                self.assertRegex(line, r"^<!--.*-->$", "HTML 注释应为独立行: %r" % line)


class TestUpdateCheck(CloudNestTestBase):
    """v2.5：检查新版本（update-check）——全部离线 mock，不联网。"""

    def test_parse_and_compare_versions(self):
        self.assertEqual(cloudnest.parse_version("2.5.0"), (2, 5, 0))
        self.assertEqual(cloudnest.parse_version("v2.5"), (2, 5, 0))
        self.assertIsNone(cloudnest.parse_version("not-a-version"))
        self.assertEqual(cloudnest.compare_versions("2.5.0", "2.5.0"), 0)
        self.assertEqual(cloudnest.compare_versions("2.4.0", "2.5.0"), -1)
        self.assertEqual(cloudnest.compare_versions("2.10.0", "2.9.9"), 1)
        self.assertEqual(cloudnest.compare_versions("v2.5", "2.5.0"), 0)

    def test_fetch_latest_version_from_contents_api(self):
        import base64 as _b64
        payload = json.dumps({"content": _b64.b64encode(b"2.6.0\n").decode()})
        calls = []

        def fake_get(url, timeout=8, headers=None):
            calls.append(url)
            return payload

        with mock.patch.object(cloudnest, "_http_get_text", fake_get):
            v = cloudnest.fetch_latest_version(timeout=3)
        self.assertEqual(v, "2.6.0")
        self.assertEqual(len(calls), 1)
        self.assertIn("/contents/VERSION", calls[0])

    def test_fetch_latest_version_fallback_raw(self):
        calls = []

        def fake_get(url, timeout=8, headers=None):
            calls.append(url)
            return None if "api.github.com" in url else "2.6.0\n"

        with mock.patch.object(cloudnest, "_http_get_text", fake_get):
            self.assertEqual(cloudnest.fetch_latest_version(timeout=3), "2.6.0")
        self.assertGreaterEqual(len(calls), 2)

    def test_fetch_latest_version_none_when_unreachable(self):
        with mock.patch.object(cloudnest, "_http_get_text", lambda *a, **k: None):
            self.assertIsNone(cloudnest.fetch_latest_version(timeout=3))

    def test_update_check_up_to_date(self):
        with mock.patch.object(cloudnest, "fetch_latest_version", lambda timeout=8: cloudnest.VERSION):
            info = cloudnest.update_check()
        self.assertTrue(info["ok"])
        self.assertFalse(info["has_update"])
        self.assertEqual(info["current"], cloudnest.VERSION)
        self.assertEqual(info["latest"], cloudnest.VERSION)
        self.assertIn("升级.ps1", info["prompt"])
        self.assertTrue(info["checked_at"])

    def test_update_check_has_update_and_prompt(self):
        with mock.patch.object(cloudnest, "fetch_latest_version", lambda timeout=8: "9.9.9"):
            info = cloudnest.update_check()
        self.assertTrue(info["ok"])
        self.assertTrue(info["has_update"])
        self.assertEqual(info["latest"], "9.9.9")
        self.assertIn("9.9.9", info["prompt"])
        self.assertIn("codeload.github.com", info["prompt"])
        self.assertIn("升级.ps1", info["prompt"])
        self.assertIn("profile", info["prompt"])

    def test_update_check_failure(self):
        with mock.patch.object(cloudnest, "fetch_latest_version", lambda timeout=8: None):
            info = cloudnest.update_check()
        self.assertFalse(info["ok"])
        self.assertIsNone(info["has_update"])
        self.assertIn("检查失败", info["error"])

    def _run_update_check(self, latest, as_json=False):
        import contextlib
        import io
        from types import SimpleNamespace
        out = io.StringIO()
        with mock.patch.object(cloudnest, "fetch_latest_version", lambda timeout=8: latest):
            with contextlib.redirect_stdout(out):
                rc = cloudnest.cmd_update_check(SimpleNamespace(timeout=2, json=as_json))
        return rc, out.getvalue()

    def test_cmd_update_check_exit_codes(self):
        rc, out = self._run_update_check(cloudnest.VERSION)
        self.assertEqual(rc, 0)
        self.assertIn("已是最新版本", out)
        rc, out = self._run_update_check("9.9.9")
        self.assertEqual(rc, 3)
        self.assertIn("发现新版本", out)
        self.assertIn("升级.ps1", out)
        rc, out = self._run_update_check(None)
        self.assertEqual(rc, 2)
        self.assertIn("版本检查失败", out)

    def test_cmd_update_check_json(self):
        rc, out = self._run_update_check("9.9.9", as_json=True)
        self.assertEqual(rc, 3)
        obj = json.loads(out)
        for k in ("ok", "current", "latest", "has_update", "prompt"):
            self.assertIn(k, obj)
        self.assertTrue(obj["has_update"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
