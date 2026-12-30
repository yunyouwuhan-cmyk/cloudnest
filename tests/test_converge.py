# -*- coding: utf-8 -*-
"""云巢智协 v2.1「协同收敛（converge）+ 快问（--fast）+ check 自愈 + 失败截图」的离线单测。

覆盖（全部离线，不碰 9222 / 不启浏览器 / 不联网 / 不读写真实 out/）：
- fast 站点解析：sites.json 的 fast 字段、--fast 取站、--fast 与 --sites 互斥 exit 2（含 CLI 子进程）
- 主站选择启发式：--judge 覆盖、end_reason ok/stable 优先、其次字数最多、全失败时兜底
- 追问词构造：critique（主站答案截 1500）与 final（评审汇总截 2500、skip-critique 用初答）
- result.json 结构（converge-1 字段严格照契约）与退出码矩阵
- converge_core 全流程（FakeEngine 注入）：phase1 并发 / phase2 各自 conversation_url 评审 /
  phase3 主站终稿 / 降级回退 / skip-critique / critique 不重试 / 站点异常兜底
- result.md 本地拼装：# 最终答案 + 各站初答摘要 + 评审意见 + 元信息
- check 自愈文案：配置段原文 + 三步校准 + probe 提示；--json 保持纯 JSON
- 失败现场截图：路径 out/<site>.fail.png、异常静默、ask_one 失败/超时时落盘且状态判定不变
"""
import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 导入 cloudnest 前把 argv 置成无害值（与 test_cloudnest.py 一致）
_OLD_ARGV = sys.argv[:]
sys.argv = ["cloudnest.py"]
try:
    import cloudnest
finally:
    sys.argv = _OLD_ARGV

SITES_JSON = ROOT / "sites.json"
Q = "测试问题：协同收敛怎么做？"
NAMES = {"a": "甲站", "b": "乙站", "c": "丙站"}


def mini_sites():
    """三站最小配置（不读真实 out/、不启动浏览器）。"""
    return [
        {"id": "a", "name": "甲站", "url": "https://a.example/", "input": "x", "answer": "y"},
        {"id": "b", "name": "乙站", "url": "https://b.example/", "input": "x", "answer": "y"},
        {"id": "c", "name": "丙站", "url": "https://c.example/", "input": "x", "answer": "y"},
    ]


def mk_result(sid, name=None, answer="", status="ok", end_reason="stable", conversation_url=None,
              error="", chars=None, elapsed=1.0):
    """照 ask 引擎的 result 对象结构造一条结果。"""
    return {"site": sid, "name": name or NAMES.get(sid, sid), "status": status, "answer": answer,
            "error": error, "elapsed": elapsed,
            "chars": chars if chars is not None else len((answer or "").strip()),
            "end_reason": end_reason, "truncated": False, "busy_at_end": False, "attempts": 1,
            "stages": {}, "url": "", "conversation_url": conversation_url or "",
            "sources": [], "flags": {"prefix_removed": False, "tail_cut": False}}


class FakeEngine:
    """converge 注入用的假引擎：记录每次 ask 的调用参数，按 handler 返回结果或抛异常。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.opened = 0
        self.closed = 0

    async def open(self):
        self.opened += 1

    async def close(self):
        self.closed += 1

    async def ask(self, site, question, timeout, *, auto_retry=1, followup_url="", out_dir=None,
                  keep_raw=False, progress=None):
        call = {"site": site["id"], "question": question, "timeout": timeout, "auto_retry": auto_retry,
                "followup_url": followup_url, "out_dir": out_dir, "keep_raw": keep_raw,
                "progress": progress}
        self.calls.append(call)
        r = self.handler(call, len(self.calls))
        # 模拟 ask_one 的落盘：给了 out_dir 就写 <out_dir>/<site>.json
        if out_dir is not None and isinstance(r, dict):
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            (Path(out_dir) / f"{site['id']}.json").write_text(
                json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        return r


def flow_engine(phase1, crit_fail=(), final=None, final_fail=False, final_raise=False,
                raise_sites=()):
    """按阶段生成默认应答的 FakeEngine：
      phase1: {sid: (answer, status, end_reason)}
      crit_fail: 评审失败（超时）的站；final: (answer, status, end_reason) 或 None=默认成功
    每个站的第 1 次 ask 是初答，之后按追问词前缀区分评审/终稿。"""
    counts = {}

    def handler(call, n):
        sid = call["site"]
        k = counts.get(sid, 0)
        counts[sid] = k + 1
        q = call["question"]
        if k == 0:
            if sid in raise_sites:
                raise RuntimeError("模拟初答异常")
            ans, st, er = phase1[sid]
            return mk_result(sid, answer=ans, status=st, end_reason=er,
                             conversation_url=f"https://mock/{sid}/conv1")
        if q.startswith("请审阅下面这份"):
            if sid in crit_fail:
                return mk_result(sid, status="timeout", end_reason="timeout", error="评审超时")
            return mk_result(sid, answer=f"评审意见-{sid}", conversation_url=call["followup_url"])
        if q.startswith("综合以下各方评审意见"):
            if final_raise:
                raise RuntimeError("模拟终稿异常")
            if final_fail:
                return mk_result(sid, status="timeout", end_reason="timeout", error="终稿超时")
            a, st, er = final or ("最终修订版答案", "ok", "stable")
            return mk_result(sid, answer=a, status=st, end_reason=er, conversation_url=call["followup_url"])
        raise AssertionError(f"未知追问词：{q[:30]}")

    return FakeEngine(handler)


# ---------- --fast / 站点解析 ----------

class TestFastSites(unittest.TestCase):
    def setUp(self):
        self.cfg = cloudnest.load_config()
        self.sites = self.cfg["sites"]

    def test_sites_json_fast_flags_match_contract(self):
        flags = {s["id"]: s.get("fast") for s in self.sites}
        for s in self.sites:
            self.assertIsInstance(s.get("fast"), bool, s["id"])
        # 站点可由工作台增删：只对仍在配置里的标准站点校验 fast 约定
        for sid, want in {"doubao": True, "yuanbao": False, "kimi": False,
                          "tongyi": True, "deepseek": True}.items():
            if sid in flags:
                self.assertEqual(flags[sid], want, sid)

    def test_fast_sites_returns_three_quick_sites(self):
        ids = [s["id"] for s in cloudnest.fast_sites(self.cfg)]
        self.assertEqual(ids, ["doubao", "tongyi", "deepseek"])

    def test_resolve_sites_fast_returns_quick_sites(self):
        ids = [s["id"] for s in cloudnest.resolve_sites(self.cfg, "", True)]
        self.assertEqual(ids, ["doubao", "tongyi", "deepseek"])

    def test_resolve_sites_fast_and_sites_conflict_exit_2(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            with self.assertRaises(SystemExit) as cm:
                cloudnest.resolve_sites(self.cfg, "yuanbao", True)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--fast", buf.getvalue())
        self.assertIn("--sites", buf.getvalue())

    def test_resolve_sites_without_fast_is_unchanged(self):
        ids = [s["id"] for s in cloudnest.resolve_sites(self.cfg, "tongyi,deepseek")]
        self.assertEqual(ids, ["tongyi", "deepseek"])
        self.assertEqual([s["id"] for s in cloudnest.resolve_sites(self.cfg, "")],
                         cloudnest.default_site_ids(self.cfg))
        self.assertEqual(cloudnest.default_site_ids(self.cfg),
                         [s["id"] for s in self.sites if s.get("default") is not False])

    def test_kimi_kicked_out_of_default_team_but_explicit_callable(self):
        """v2.2：kimi 的 default=false → 不出现在默认队伍；若站点仍在，--sites kimi 仍可显式调用。"""
        self.assertNotIn("kimi", cloudnest.default_site_ids(self.cfg))
        self.assertNotIn("kimi", [s["id"] for s in cloudnest.resolve_sites(self.cfg, "")])
        for s in self.sites:
            if s.get("default") is False:
                self.assertNotIn(s["id"], cloudnest.default_site_ids(self.cfg))
        kimi = [s for s in self.sites if s["id"] == "kimi"]
        if kimi:
            self.assertIs(kimi[0].get("default"), False)
            self.assertEqual([s["id"] for s in cloudnest.resolve_sites(self.cfg, "kimi")], ["kimi"])

    def test_validate_sites_rejects_non_bool_fast(self):
        cfg = json.loads(SITES_JSON.read_text(encoding="utf-8"))
        cfg["sites"][0]["fast"] = "yes"
        errs = cloudnest.validate_sites(cfg)
        self.assertTrue(any("fast" in e for e in errs), errs)

    def test_parser_has_fast_flag_on_run_and_converge(self):
        p = cloudnest.build_parser()
        self.assertTrue(p.parse_args(["run", "-q", "x", "--fast"]).fast)
        self.assertTrue(p.parse_args(["converge", "-q", "x", "--fast"]).fast)
        a = p.parse_args(["converge", "-q", "x", "--judge", "kimi", "--skip-critique",
                          "--timeout", "60", "--tag", "t", "--keep-raw"])
        self.assertEqual((a.judge, a.skip_critique, a.timeout, a.tag, a.keep_raw),
                         ("kimi", True, 60, "t", True))

    def test_parser_has_out_flag_on_converge(self):
        """v2.4：converge 支持 --out，由调用方（工作台）指定输出目录，保证轮次 id 与目录名一致。"""
        p = cloudnest.build_parser()
        self.assertEqual(p.parse_args(["converge", "-q", "x", "--out", "out/20261230-193000-converge"]).out,
                         "out/20261230-193000-converge")


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "cloudnest.py"), *args], cwd=str(ROOT),
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=90)

    def out_snapshot(self):
        out = ROOT / "out"
        return sorted(p.name for p in out.iterdir()) if out.is_dir() else []

    def test_help_lists_converge(self):
        r = self.run_cli("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("converge", r.stdout)

    def test_converge_help_lists_contract_options(self):
        r = self.run_cli("converge", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        for opt in ("--question", "--sites", "--fast", "--timeout", "--judge",
                    "--skip-critique", "--tag", "--keep-raw", "--out"):
            self.assertIn(opt, r.stdout, opt)

    def test_run_help_has_fast(self):
        r = self.run_cli("run", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--fast", r.stdout)

    def test_converge_fast_with_sites_exits_2_without_writing_out(self):
        before = self.out_snapshot()
        r = self.run_cli("converge", "--fast", "--sites", "kimi", "-q", "测试")
        self.assertEqual(r.returncode, 2, (r.stdout, r.stderr))
        self.assertIn("--fast", r.stderr)
        self.assertIn("--sites", r.stderr)
        self.assertEqual(self.out_snapshot(), before)
        self.assertNotIn("Traceback", r.stderr)

    def test_run_fast_with_sites_exits_2_without_writing_out(self):
        before = self.out_snapshot()
        r = self.run_cli("run", "--fast", "--sites", "kimi", "-q", "测试")
        self.assertEqual(r.returncode, 2, (r.stdout, r.stderr))
        self.assertIn("--fast", r.stderr)
        self.assertEqual(self.out_snapshot(), before)


# ---------- 主站选择 ----------

class TestPickMainSite(unittest.TestCase):
    def test_judge_overrides_heuristic(self):
        rs = [mk_result("a", answer="x" * 500), mk_result("b", answer="短", status="timeout", end_reason="timeout")]
        self.assertEqual(cloudnest.pick_main_site(rs, "b"), "b")

    def test_ok_end_reason_beats_longer_answer(self):
        rs = [mk_result("a", answer="x" * 900, status="incomplete", end_reason="timeout"),
              mk_result("b", answer="y" * 50, status="ok", end_reason="ok")]
        self.assertEqual(cloudnest.pick_main_site(rs), "b")

    def test_ok_and_stable_both_qualified_then_longest(self):
        rs = [mk_result("a", answer="x" * 400, end_reason="stable"),
              mk_result("b", answer="y" * 100, end_reason="ok"),
              mk_result("c", answer="z" * 900, status="incomplete", end_reason="timeout")]
        self.assertEqual(cloudnest.pick_main_site(rs), "a")

    def test_no_ok_end_reason_picks_longest_answer(self):
        rs = [mk_result("a", answer="x" * 100, status="incomplete", end_reason="timeout"),
              mk_result("b", answer="y" * 500, status="error", end_reason="error"),
              mk_result("c", answer="z" * 300, status="incomplete", end_reason="busy_left")]
        self.assertEqual(cloudnest.pick_main_site(rs), "b")

    def test_chars_falls_back_to_answer_when_missing(self):
        r1 = mk_result("a", answer="x" * 40, end_reason="error")
        r2 = mk_result("b", answer="y" * 5, end_reason="error")
        del r1["chars"]
        del r2["chars"]
        self.assertEqual(cloudnest.pick_main_site([r2, r1]), "a")

    def test_empty_results_returns_empty(self):
        self.assertEqual(cloudnest.pick_main_site([], ""), "")
        self.assertEqual(cloudnest.pick_main_site([], "kimi"), "kimi")


# ---------- 追问词（含截断） ----------

class TestPrompts(unittest.TestCase):
    def test_critique_prompt_fixed_wording(self):
        p = cloudnest.build_critique_prompt("  答案正文  ")
        self.assertEqual(p, "请审阅下面这份来自另一个AI的回答，指出其中的事实错误、遗漏或可改进之处，"
                            "直接分点列出，不要复述原文：\n\n答案正文")

    def test_critique_prompt_short_not_truncated(self):
        ans = "甲" * 100
        self.assertTrue(cloudnest.build_critique_prompt(ans).endswith("\n\n" + ans))

    def test_critique_prompt_truncates_1500(self):
        ans = "甲" * 1600
        p = cloudnest.build_critique_prompt(ans)
        self.assertEqual(p, cloudnest.CRITIQUE_PROMPT.replace("{答案}", "甲" * 1500))
        self.assertNotIn("甲" * 1501, p)

    def test_final_prompt_aggregates_only_ok_critiques(self):
        crits = [{"site": "kimi", "status": "ok", "answer": "K 的评审", "error": ""},
                 {"site": "tongyi", "status": "failed", "answer": "失败文本不该进", "error": "超时"},
                 {"site": "doubao", "status": "skipped", "answer": "", "error": "跳过"}]
        p = cloudnest.build_final_prompt("主站初答", crits)
        self.assertEqual(p, cloudnest.FINAL_PROMPT.replace("{汇总}", "【kimi 的评审意见】\nK 的评审"))
        self.assertIn("K 的评审", p)
        self.assertNotIn("失败文本不该进", p)

    def test_final_prompt_multiple_critiques_order_kept(self):
        crits = [{"site": "kimi", "status": "ok", "answer": "意见一"},
                 {"site": "tongyi", "status": "ok", "answer": "意见二"}]
        p = cloudnest.build_final_prompt("主站初答", crits)
        self.assertIn("【kimi 的评审意见】\n意见一\n\n【tongyi 的评审意见】\n意见二", p)

    def test_final_prompt_skip_critique_uses_main_answer(self):
        crits = [{"site": "kimi", "status": "ok", "answer": "评审不该出现"}]
        p = cloudnest.build_final_prompt("主站初答内容", crits, skip_critique=True)
        self.assertEqual(p, cloudnest.FINAL_PROMPT.replace("{汇总}", "主站初答内容"))
        self.assertNotIn("评审不该出现", p)

    def test_final_prompt_truncates_summary_2500(self):
        crits = [{"site": "kimi", "status": "ok", "answer": "甲" * 3000}]
        summary = "【kimi 的评审意见】\n" + "甲" * 3000
        p = cloudnest.build_final_prompt("主站初答", crits)
        self.assertEqual(p, cloudnest.FINAL_PROMPT.replace("{汇总}", summary[:2500]))
        self.assertNotIn("甲" * 2501, p)

    def test_final_prompt_all_failed_falls_back_to_main_answer(self):
        crits = [{"site": "kimi", "status": "failed", "answer": "", "error": "超时"},
                 {"site": "tongyi", "status": "skipped", "answer": "", "error": "跳过"}]
        p = cloudnest.build_final_prompt("主站初答", crits)
        self.assertEqual(p, cloudnest.FINAL_PROMPT.replace("{汇总}", "主站初答"))

    def test_final_prompt_empty_inputs(self):
        self.assertEqual(cloudnest.build_final_prompt("", []), cloudnest.FINAL_PROMPT.replace("{汇总}", ""))


# ---------- result.json 结构 / 退出码 ----------

class TestConvergeResult(unittest.TestCase):
    def test_build_result_exact_contract_keys(self):
        data = cloudnest.build_converge_result(Q, "tag", [mk_result("a", answer="x")], "a",
                                          judge="a", skip_critique=True,
                                          critiques=[{"site": "b", "status": "skipped", "answer": "", "error": "e"}],
                                          final={"site": "a", "status": "ok", "answer": "y",
                                                 "end_reason": "stable", "degraded": False},
                                          total_elapsed=3.14159)
        self.assertEqual(set(data.keys()), {"schema", "mode", "question", "tag", "created_at",
                                            "total_elapsed", "phase1", "main_site", "judge",
                                            "skip_critique", "critiques", "final"})
        self.assertEqual(data["schema"], "converge-1")
        self.assertEqual(data["mode"], "converge")
        self.assertEqual(set(data["phase1"].keys()), {"mode", "results"})
        self.assertEqual(data["phase1"]["mode"], "ask")
        self.assertEqual(data["total_elapsed"], 3.1)
        self.assertEqual(data["judge"], "a")
        self.assertTrue(data["skip_critique"])
        self.assertEqual(set(data["final"].keys()), {"site", "status", "answer", "end_reason", "degraded"})
        self.assertEqual(set(data["critiques"][0].keys()), {"site", "status", "answer", "error"})

    def test_build_result_defaults(self):
        data = cloudnest.build_converge_result(Q, "", [mk_result("a", answer="x")], "a")
        self.assertEqual(data["tag"], "")
        self.assertEqual(data["judge"], "")
        self.assertFalse(data["skip_critique"])
        self.assertEqual(data["critiques"], [])
        self.assertEqual(data["final"],
                         {"site": "a", "status": "failed", "answer": "", "end_reason": "error", "degraded": True})
        self.assertTrue(data["created_at"])


class TestConvergeExitCode(unittest.TestCase):
    def _data(self, statuses, final_status="ok", degraded=False, crit_statuses=()):
        results = [mk_result(f"s{i}", answer="x" if st in ("ok", "incomplete") else "",
                             status=st, end_reason="stable" if st == "ok" else "timeout")
                   for i, st in enumerate(statuses)]
        crits = [{"site": f"c{i}", "status": cs, "answer": "", "error": ""} for i, cs in enumerate(crit_statuses)]
        return {"phase1": {"mode": "ask", "results": results}, "critiques": crits,
                "final": {"site": "s0", "status": final_status, "answer": "a",
                          "end_reason": "stable" if final_status == "ok" else "timeout", "degraded": degraded}}

    def test_all_ok_is_0(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["ok", "ok"], crit_statuses=["ok"])), 0)

    def test_skipped_critique_is_not_failure(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["ok", "ok"], crit_statuses=["skipped"])), 0)

    def test_final_degraded_is_1_even_if_phase1_ok(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["ok", "ok"], final_status="failed", degraded=True)), 1)

    def test_phase1_all_failed_is_1(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["error", "timeout"], final_status="failed", degraded=True)), 1)

    def test_phase1_all_failed_even_if_final_ok_is_1(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["error", "error"])), 1)

    def test_partial_phase1_is_2(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["ok", "error"], crit_statuses=["ok"])), 2)

    def test_critique_failed_is_2(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["ok", "ok"], crit_statuses=["ok", "failed"])), 2)

    def test_final_incomplete_is_2(self):
        self.assertEqual(cloudnest.converge_exit_code(self._data(["ok", "ok"], final_status="incomplete")), 2)

    def test_empty_phase1_is_1(self):
        self.assertEqual(cloudnest.converge_exit_code({"phase1": {"results": []}, "final": {}}), 1)


# ---------- converge_core 全流程（FakeEngine） ----------

class ConvergeFlowBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hive_conv_"))
        self.addCleanup(lambda: shutil.rmtree(str(self.tmp), ignore_errors=True))
        self.sites = mini_sites()

    def run_core(self, eng, **kw):
        kw.setdefault("echo", False)  # 既有流程测试默认静默；实时输出由 TestConvergeLiveOutput 断言
        return asyncio.run(cloudnest.converge_core(self.sites, Q, 30, self.tmp, engine=eng, **kw))

    def read_progress(self):
        return json.loads((self.tmp / "progress.json").read_text(encoding="utf-8"))


class TestConvergeFlow(ConvergeFlowBase):
    def test_full_flow_phases_and_files(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"),
                           "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 3, "timeout", "timeout")})
        data = self.run_core(eng, tag="收敛测试")
        # 引擎只开/关一次
        self.assertEqual((eng.opened, eng.closed), (1, 1))
        # 3 初答 + 2 评审（a、c）+ 1 终稿（b）
        self.assertEqual([c["site"] for c in eng.calls], ["a", "b", "c", "a", "c", "b"])
        p1_calls = eng.calls[:3]
        for c in p1_calls:
            self.assertEqual(c["followup_url"], "")
            self.assertEqual(c["auto_retry"], 1)
            self.assertEqual(c["question"], Q)
            self.assertEqual(c["timeout"], 30)
        main_ans = "乙" * 40
        crit_calls = {c["site"]: c for c in eng.calls[3:5]}
        self.assertEqual(set(crit_calls.keys()), {"a", "c"})
        for sid, c in crit_calls.items():
            self.assertEqual(c["followup_url"], f"https://mock/{sid}/conv1")  # 用各站自己的会话
            self.assertEqual(c["auto_retry"], 0)                             # 评审不重试
            self.assertEqual(c["question"], cloudnest.build_critique_prompt(main_ans))
            self.assertFalse(c["keep_raw"])
        fin_call = eng.calls[5]
        crits = [{"site": "a", "status": "ok", "answer": "评审意见-a", "error": ""},
                 {"site": "c", "status": "ok", "answer": "评审意见-c", "error": ""}]
        self.assertEqual(fin_call["site"], "b")                              # 主站
        self.assertEqual(fin_call["followup_url"], "https://mock/b/conv1")   # 主站自己的会话
        self.assertEqual(fin_call["auto_retry"], 0)
        self.assertEqual(fin_call["question"], cloudnest.build_final_prompt(main_ans, crits))
        # result.json 结构
        self.assertEqual(data["schema"], "converge-1")
        self.assertEqual(data["mode"], "converge")
        self.assertEqual(data["question"], Q)
        self.assertEqual(data["tag"], "收敛测试")
        self.assertEqual(data["main_site"], "b")
        self.assertEqual(data["judge"], "")
        self.assertFalse(data["skip_critique"])
        self.assertEqual(len(data["phase1"]["results"]), 3)
        self.assertEqual(data["phase1"]["mode"], "ask")
        self.assertEqual([r["status"] for r in data["phase1"]["results"]], ["ok", "ok", "timeout"])
        self.assertEqual(data["critiques"], crits)
        self.assertEqual(data["final"], {"site": "b", "status": "ok", "answer": "最终修订版答案",
                                         "end_reason": "stable", "degraded": False})
        # 落盘
        on_disk = json.loads((self.tmp / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk, data)
        self.assertTrue((self.tmp / "result.md").is_file())
        prog = self.read_progress()
        self.assertEqual(prog["mode"], "converge")
        self.assertEqual(prog["state"], "done")
        self.assertEqual(prog["question"], Q)
        self.assertEqual(prog["sites"], ["a", "b", "c"])
        self.assertIsNotNone(prog["total_elapsed"])
        # c 站 phase1 超时 → phase1 部分成功，按 run 的宽容度整体 exit 2（final 本身成功）
        self.assertEqual(cloudnest.converge_exit_code(data), 2)
        # 追问轮不覆盖 phase1 单站文件：<site>.json 仍是初答；评审/终稿在 _rounds/ 与 critiques.json/final.json
        a1 = json.loads((self.tmp / "a.json").read_text(encoding="utf-8"))
        b1 = json.loads((self.tmp / "b.json").read_text(encoding="utf-8"))
        c1 = json.loads((self.tmp / "c.json").read_text(encoding="utf-8"))
        self.assertEqual((a1["site"], a1["status"], a1["answer"]), ("a", "ok", "甲" * 10))
        self.assertEqual((b1["site"], b1["status"], b1["answer"]), ("b", "ok", "乙" * 40))
        self.assertEqual((c1["site"], c1["status"]), ("c", "timeout"))
        self.assertEqual(json.loads((self.tmp / "critiques.json").read_text(encoding="utf-8")), crits)
        self.assertEqual(json.loads((self.tmp / "final.json").read_text(encoding="utf-8")), data["final"])
        ra = json.loads((self.tmp / "_rounds" / "a.json").read_text(encoding="utf-8"))
        rb = json.loads((self.tmp / "_rounds" / "b.json").read_text(encoding="utf-8"))
        self.assertEqual((ra["status"], ra["answer"]), ("ok", "评审意见-a"))
        self.assertEqual((rb["status"], rb["answer"]), ("ok", "最终修订版答案"))
        self.assertEqual(crit_calls["a"]["out_dir"], self.tmp / "_rounds")
        self.assertEqual(fin_call["out_dir"], self.tmp / "_rounds")

    def test_phase1_site_json_not_overwritten_by_followup_rounds(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"), "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")})
        data = self.run_core(eng, judge="b")
        self.assertFalse(data["final"]["degraded"])
        for sid, ans in (("a", "甲" * 10), ("b", "乙" * 40), ("c", "丙" * 5)):
            r = json.loads((self.tmp / f"{sid}.json").read_text(encoding="utf-8"))
            self.assertEqual((r["site"], r["status"], r["answer"]), (sid, "ok", ans), sid)  # 还是 phase1 初答
        # 评审（a、c）与终稿（b）的追问轮输出都在 _rounds/ 下，各占各自的站文件
        self.assertEqual(json.loads((self.tmp / "_rounds" / "a.json").read_text(encoding="utf-8"))["answer"], "评审意见-a")
        self.assertEqual(json.loads((self.tmp / "_rounds" / "c.json").read_text(encoding="utf-8"))["answer"], "评审意见-c")
        self.assertEqual(json.loads((self.tmp / "_rounds" / "b.json").read_text(encoding="utf-8"))["answer"], "最终修订版答案")
        # 顶层 critiques.json / final.json 与 result.json 内嵌字段一致
        self.assertEqual(json.loads((self.tmp / "critiques.json").read_text(encoding="utf-8")), data["critiques"])
        self.assertEqual(json.loads((self.tmp / "final.json").read_text(encoding="utf-8")), data["final"])
        # result.json 结构不变（schema=converge-1）
        self.assertEqual(json.loads((self.tmp / "result.json").read_text(encoding="utf-8")), data)

    def test_skip_critique_skips_phase2_and_self_revises(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"), "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")})
        data = self.run_core(eng, skip_critique=True)
        self.assertEqual([c["site"] for c in eng.calls], ["a", "b", "c", "b"])  # 无评审调用
        self.assertTrue(all(not c["question"].startswith("请审阅") for c in eng.calls))
        fin_call = eng.calls[3]
        self.assertEqual(fin_call["followup_url"], "https://mock/b/conv1")
        self.assertEqual(fin_call["question"], cloudnest.build_final_prompt("乙" * 40, [], skip_critique=True))
        self.assertTrue(data["skip_critique"])
        self.assertEqual(data["critiques"], [
            {"site": "a", "status": "skipped", "answer": "", "error": "已指定 --skip-critique，跳过评审"},
            {"site": "c", "status": "skipped", "answer": "", "error": "已指定 --skip-critique，跳过评审"}])
        self.assertFalse(data["final"]["degraded"])
        self.assertEqual(cloudnest.converge_exit_code(data), 0)

    def test_judge_forces_main_site(self):
        eng = flow_engine({"a": ("甲" * 5, "ok", "stable"), "b": ("乙" * 500, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")})
        data = self.run_core(eng, judge="a")
        self.assertEqual(data["main_site"], "a")
        self.assertEqual(data["judge"], "a")
        self.assertEqual([c["site"] for c in eng.calls], ["a", "b", "c", "b", "c", "a"])
        crit_calls = {c["site"]: c for c in eng.calls[3:5]}
        self.assertEqual(crit_calls["b"]["question"], cloudnest.build_critique_prompt("甲" * 5))
        fin_call = eng.calls[5]
        self.assertEqual(fin_call["site"], "a")
        self.assertEqual(fin_call["followup_url"], "https://mock/a/conv1")
        self.assertEqual(cloudnest.converge_exit_code(data), 0)

    def test_final_timeout_degrades_to_main_answer(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"), "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")}, final_fail=True)
        data = self.run_core(eng)
        self.assertEqual(data["final"], {"site": "b", "status": "failed", "answer": "乙" * 40,
                                         "end_reason": "timeout", "degraded": True})
        self.assertEqual(cloudnest.converge_exit_code(data), 1)
        md = (self.tmp / "result.md").read_text(encoding="utf-8")
        self.assertIn("degraded", md)
        self.assertIn("已回退为主站初答", md)
        self.assertEqual(self.read_progress()["state"], "done")

    def test_final_exception_degrades(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"), "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")}, final_raise=True)
        data = self.run_core(eng)
        self.assertTrue(data["final"]["degraded"])
        self.assertEqual(data["final"]["status"], "failed")
        self.assertEqual(data["final"]["end_reason"], "error")
        self.assertEqual(data["final"]["answer"], "乙" * 40)
        self.assertEqual(cloudnest.converge_exit_code(data), 1)

    def test_phase1_all_failed_no_final_ask(self):
        eng = flow_engine({"a": ("", "error", "error"), "b": ("", "error", "error"),
                           "c": ("", "error", "error")})
        data = self.run_core(eng)
        self.assertEqual(len(eng.calls), 3, [c["site"] for c in eng.calls])  # 没有评审/终稿调用
        self.assertTrue(data["final"]["degraded"])
        self.assertEqual(data["final"]["answer"], "")
        self.assertEqual(data["final"]["end_reason"], "error")
        self.assertTrue(all(c["status"] == "skipped" for c in data["critiques"]))
        self.assertEqual(cloudnest.converge_exit_code(data), 1)
        self.assertEqual(self.read_progress()["state"], "done")

    def test_critique_failure_recorded_once_not_retried(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"), "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")}, crit_fail=("c",))
        data = self.run_core(eng)
        self.assertEqual([c["site"] for c in eng.calls].count("c"), 2)  # 初答 1 次 + 评审 1 次
        self.assertEqual(data["critiques"][1], {"site": "c", "status": "failed", "answer": "",
                                                "error": "评审超时"})
        self.assertEqual(data["final"]["status"], "ok")
        self.assertEqual(cloudnest.converge_exit_code(data), 2)

    def test_critique_skipped_when_site_has_no_conversation_url(self):
        counts = {}

        def handler(call, n):
            sid = call["site"]
            k = counts.get(sid, 0)
            counts[sid] = k + 1
            if k == 0:
                ans = {"a": "甲" * 5, "b": "乙" * 40, "c": "丙" * 5}[sid]
                conv = "" if sid == "a" else f"https://mock/{sid}/conv1"
                return mk_result(sid, answer=ans, conversation_url=conv)
            if call["question"].startswith("请审阅下面这份"):
                return mk_result(sid, answer=f"评审意见-{sid}", conversation_url=call["followup_url"])
            return mk_result(sid, answer="最终修订版答案", conversation_url=call["followup_url"])

        eng = FakeEngine(handler)
        data = self.run_core(eng)
        self.assertEqual([c["site"] for c in eng.calls], ["a", "b", "c", "c", "b"])
        self.assertEqual(data["critiques"][0], {"site": "a", "status": "skipped", "answer": "",
                                                "error": "初答没有会话地址，跳过评审"})
        self.assertEqual(data["critiques"][1]["status"], "ok")
        self.assertEqual(cloudnest.converge_exit_code(data), 0)

    def test_phase1_exception_becomes_error_result(self):
        eng = flow_engine({"a": ("甲" * 5, "ok", "stable"), "b": ("乙" * 30, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")}, raise_sites=("c",), crit_fail=())
        data = self.run_core(eng)
        res_c = [r for r in data["phase1"]["results"] if r["site"] == "c"][0]
        self.assertEqual(res_c["status"], "error")
        self.assertIn("RuntimeError", res_c["error"])
        self.assertEqual(data["main_site"], "b")
        self.assertEqual([r["status"] for r in data["phase1"]["results"]], ["ok", "ok", "error"])
        # c 无会话地址 → 评审 skipped；终稿仍成功
        self.assertEqual(data["critiques"][1]["status"], "skipped")
        self.assertFalse(data["final"]["degraded"])
        self.assertEqual(cloudnest.converge_exit_code(data), 2)

    def test_keep_raw_only_forwarded_to_phase1(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"), "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 5, "ok", "stable")})
        self.run_core(eng, keep_raw=True)
        self.assertTrue(all(c["keep_raw"] for c in eng.calls[:3]))
        self.assertFalse(any(c["keep_raw"] for c in eng.calls[3:]))

    def test_invalid_judge_raises_before_any_ask(self):
        eng = flow_engine({"a": ("x", "ok", "stable"), "b": ("y", "ok", "stable"), "c": ("z", "ok", "stable")})
        with self.assertRaises(SystemExit) as cm:
            self.run_core(eng, judge="nope")
        self.assertIn("judge", str(cm.exception))
        self.assertEqual(eng.calls, [])


# ---------- result.md 拼装 ----------

class TestRenderMd(unittest.TestCase):
    def make_data(self, degraded=False, skip=False, crits=None):
        p1 = [mk_result("a", answer="", status="error", end_reason="error", error="初答超时"),
              mk_result("b", answer="乙" * 1000, status="ok", end_reason="stable"),
              mk_result("c", answer="丙的短回答", status="ok", end_reason="stable")]
        crits = crits if crits is not None else [
            {"site": "a", "status": "failed", "answer": "", "error": "评审超时"},
            {"site": "c", "status": "skipped", "answer": "", "error": "初答没有会话地址，跳过评审"}]
        final = {"site": "b", "status": "failed" if degraded else "ok",
                 "answer": "主站初答回退" if degraded else "最终修订版答案",
                 "end_reason": "timeout" if degraded else "stable", "degraded": degraded}
        return cloudnest.build_converge_result("原问题 Q", "标签T", p1, "b", judge="b", skip_critique=skip,
                                          critiques=crits, final=final, total_elapsed=12.3)

    def test_sections_final_and_meta(self):
        md = cloudnest.render_converge_md(self.make_data())
        self.assertTrue(md.startswith("# 最终答案\n"))
        for sec in ("## 各站初答摘要", "## 评审意见", "## 元信息"):
            self.assertIn(sec, md)
        self.assertIn("最终修订版答案", md)
        self.assertIn("### 乙站（b）（主站）", md)
        self.assertIn("### 甲站（a）", md)
        self.assertIn("（无回答：初答超时）", md)
        self.assertIn("### 甲站（a）· ❌ 失败：评审超时", md)
        self.assertIn("### 丙站（c）· ⏭ 跳过（初答没有会话地址，跳过评审）", md)
        self.assertIn("- 问题：原问题 Q", md)
        self.assertIn("- 标签：标签T", md)
        self.assertIn("由 --judge 指定", md)
        self.assertIn("- 跳过评审：否", md)
        self.assertIn("主站答案 1500 字；评审汇总 2500 字", md)

    def test_initial_answer_preview_truncated_300(self):
        md = cloudnest.render_converge_md(self.make_data())
        self.assertIn("乙" * 300 + "…", md)
        self.assertNotIn("乙" * 301, md)
        self.assertIn("丙的短回答", md)

    def test_degraded_note(self):
        md = cloudnest.render_converge_md(self.make_data(degraded=True))
        self.assertIn("degraded", md)
        self.assertIn("主站终稿失败（timeout）", md)
        self.assertIn("主站初答回退", md)
        self.assertIn("最终：degraded（回退主站初答）", md)

    def test_skip_critique_and_empty_critiques(self):
        md = cloudnest.render_converge_md(self.make_data(skip=True, crits=[]))
        self.assertIn("（本轮没有评审意见）", md)
        self.assertIn("- 跳过评审：是（--skip-critique）", md)
        self.assertNotIn("degraded", md)


# ---------- check 自愈指引 ----------

class TestCheckSelfHeal(unittest.TestCase):
    def setUp(self):
        self.cfg = cloudnest.load_config()
        self.by = {s["id"]: s for s in self.cfg["sites"]}

    def test_self_heal_text_contains_config_steps_and_probe(self):
        kimi = {"id": "kimi", "name": "Kimi", "url": "https://www.kimi.com/",
                "input": "div.chat-input-editor[contenteditable='true']",
                "answer": ".markdown", "fast": False}
        txt = cloudnest.check_self_heal_text(kimi)
        for token in ('"id": "kimi"', '"url": "https://www.kimi.com/"',
                      '"input": "div.chat-input-editor[contenteditable=\'true\']"',
                      '"answer": ".markdown"', '"fast": false'):
            self.assertIn(token, txt, token)
        for step in ("①", "②", "③"):
            self.assertIn(step, txt)
        self.assertIn("普通浏览器打开该站", txt)
        self.assertIn("F12", txt)
        self.assertIn("devtools", txt)
        self.assertIn("输入框", txt)
        self.assertIn("答案容器", txt)
        self.assertIn("sites.json", txt)
        self.assertIn("python cloudnest.py check --sites kimi", txt)
        self.assertIn("python cloudnest.py probe --site kimi", txt)
        self.assertIn("人工校准三步", txt)

    def test_self_heal_text_works_for_every_site(self):
        for s in self.cfg["sites"]:
            txt = cloudnest.check_self_heal_text(s)
            self.assertIn(f'"id": "{s["id"]}"', txt)
            self.assertIn(f"probe --site {s['id']}", txt)
            self.assertIn(f"check --sites {s['id']}", txt)

    def test_cmd_check_appends_self_heal_for_failed_site(self):
        buf = io.StringIO()
        with mock.patch.object(cloudnest.browser_launch, "cdp_alive", return_value=(False, "")):
            with contextlib.redirect_stdout(buf):
                rc = asyncio.run(cloudnest.cmd_check(cloudnest.load_config(), "yuanbao", False))
        out = buf.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("腾讯元宝", out)
        self.assertIn("标签页 ✗", out)
        self.assertIn("输入框 ✗", out)
        self.assertIn("未检查", out)
        self.assertIn("校准指引", out)
        self.assertIn('"id": "yuanbao"', out)
        self.assertIn("人工校准三步", out)
        self.assertIn("python cloudnest.py check --sites yuanbao", out)
        self.assertIn("python cloudnest.py probe --site yuanbao", out)
        # 原有收尾建议照旧
        self.assertIn("建议：0) 若有「验证码", out)

    def test_cmd_check_json_stays_pure_json(self):
        buf = io.StringIO()
        with mock.patch.object(cloudnest.browser_launch, "cdp_alive", return_value=(False, "")):
            with contextlib.redirect_stdout(buf):
                rc = asyncio.run(cloudnest.cmd_check(cloudnest.load_config(), "yuanbao", True))
        out = buf.getvalue()
        self.assertEqual(rc, 1)
        report = json.loads(out)
        self.assertEqual(report["sites"][0]["id"], "yuanbao")
        self.assertEqual(report["sites"][0]["state"], "no_browser")
        self.assertNotIn("校准指引", out)

    def test_cmd_check_pass_message_uses_actual_site_count(self):
        class _Loc:
            async def is_visible(self):
                return True

        class _First:
            @property
            def first(self):
                return _Loc()

        class _Pg:
            url = "https://www.kimi.com/"

            def locator(self, sel):
                return _First()

        class _Browser:
            async def close(self):
                pass

        class _PW:
            async def stop(self):
                pass

        class _APW:
            async def start(self):
                return _PW()

        async def fake_connect(pw):
            return _Browser(), None

        async def fake_login_state(pg, site, tries=2, interval=1.5):
            return True

        buf = io.StringIO()
        with mock.patch.object(cloudnest.browser_launch, "cdp_alive", return_value=(True, "1.0")), \
                mock.patch.object(cloudnest, "async_playwright", lambda: _APW()), \
                mock.patch.object(cloudnest, "connect", fake_connect), \
                mock.patch.object(cloudnest, "find_page", lambda ctx, s: _Pg()), \
                mock.patch.object(cloudnest, "login_state", fake_login_state):
            with contextlib.redirect_stdout(buf):
                rc = asyncio.run(cloudnest.cmd_check(cloudnest.load_config(), "", False))
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        # 默认队伍四站（kimi v2.2 起 default=false 不参与 check），文案按所选站数而非全站数
        self.assertIn(f"体检通过 ✅ 所选 {len(cloudnest.default_site_ids(cloudnest.load_config()))} 站就绪。", out)
        self.assertIn("所选 4 站就绪。", out)
        self.assertNotIn("Kimi", out)
        self.assertNotIn("四站", out)
        self.assertNotIn("校准指引", out)


# ---------- 失败现场截图 ----------

class ShotPage:
    """假页面：只实现截图/content/url；fail=True 时截图抛异常。"""

    def __init__(self, fail=False, url="https://www.kimi.com/chat/1"):
        self.fail = fail
        self.paths = []
        self._url = url

    @property
    def url(self):
        return self._url

    async def screenshot(self, path=None):
        self.paths.append(path)
        if self.fail:
            raise RuntimeError("截图失败")
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\n")

    async def content(self):
        return "<html><body>raw</body></html>"


class FakeLocator:
    async def click(self):
        pass

    async def inner_text(self):
        return ""

    async def fill(self, text):
        pass


class FakeLocators:
    @property
    def first(self):
        return FakeLocator()


class FakeKeyboard:
    async def press(self, key):
        pass

    async def insert_text(self, text):
        pass


class TimeoutPage(ShotPage):
    """假页面：输入/发送都能走通，但回答一直为空（用来触发超时分支）。"""

    def __init__(self):
        super().__init__()
        self.keyboard = FakeKeyboard()

    def locator(self, sel):
        return FakeLocators()

    async def evaluate(self, js, arg=None):
        return {"text": "", "last": "", "n": 0, "busy": False, "tail": "", "links": []}


class TestFailShot(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hive_shot_"))
        self.addCleanup(lambda: shutil.rmtree(str(self.tmp), ignore_errors=True))

    def test_fail_shot_path(self):
        self.assertEqual(cloudnest.fail_shot_path(self.tmp, "kimi"), self.tmp / "kimi.fail.png")
        self.assertEqual(cloudnest.fail_shot_path(str(self.tmp), "doubao"), self.tmp / "doubao.fail.png")

    def test_save_fail_shot_writes_png(self):
        pg = ShotPage()
        got = asyncio.run(cloudnest._save_fail_shot(pg, self.tmp, "kimi"))
        self.assertEqual(got, self.tmp / "kimi.fail.png")
        self.assertTrue((self.tmp / "kimi.fail.png").is_file())
        self.assertEqual((self.tmp / "kimi.fail.png").read_bytes(), b"\x89PNG\r\n\x1a\n")
        self.assertEqual(pg.paths, [str(self.tmp / "kimi.fail.png")])

    def test_save_fail_shot_is_silent_on_exception(self):
        pg = ShotPage(fail=True)
        got = asyncio.run(cloudnest._save_fail_shot(pg, self.tmp, "kimi"))  # 不抛异常
        self.assertIsNone(got)
        self.assertFalse((self.tmp / "kimi.fail.png").exists())

    def test_save_fail_shot_handles_none_inputs(self):
        self.assertIsNone(asyncio.run(cloudnest._save_fail_shot(None, self.tmp, "kimi")))
        self.assertIsNone(asyncio.run(cloudnest._save_fail_shot(ShotPage(), None, "kimi")))


class TestAskOneFailShot(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hive_ask_"))
        self.addCleanup(lambda: shutil.rmtree(str(self.tmp), ignore_errors=True))
        self.site = {"id": "kimi", "name": "Kimi", "url": "https://www.kimi.com/",
                     "input": "div.chat-input-editor", "answer": ".markdown", "scope": "",
                     "drop_sel": "", "busy": "", "stable": 4.0, "send": "enter"}

    def test_failure_writes_fail_png_and_keeps_status(self):
        pg = ShotPage()

        async def fake_open(ctx, site, fresh=True):
            return pg

        async def fake_wait_ready(pg_, site, timeout=40):
            return False

        async def fake_login_state(pg_, site, tries=2, interval=1.5):
            return False

        with mock.patch.object(cloudnest, "open_site", fake_open), \
                mock.patch.object(cloudnest, "wait_ready", fake_wait_ready), \
                mock.patch.object(cloudnest, "login_state", fake_login_state):
            res = asyncio.run(cloudnest.ask_one(None, self.site, Q, 1, out_dir=self.tmp))
        self.assertEqual(res["status"], "not_logged_in")           # 状态判定不受截图影响
        self.assertEqual(res["end_reason"], "blocked")
        self.assertTrue((self.tmp / "kimi.fail.png").is_file())    # out/<site>.fail.png
        self.assertTrue((self.tmp / "debug" / "kimi.png").is_file())
        self.assertTrue((self.tmp / "debug" / "kimi.html").is_file())  # _save_debug 照旧保留 raw html
        self.assertTrue((self.tmp / "kimi.json").is_file())
        on_disk = json.loads((self.tmp / "kimi.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["status"], "not_logged_in")

    def test_timeout_writes_fail_png(self):
        pg = TimeoutPage()

        async def fake_open(ctx, site, fresh=True):
            return pg

        async def fake_wait_ready(pg_, site, timeout=40):
            return True

        async def fake_login_state(pg_, site, tries=2, interval=1.5):
            return True

        with mock.patch.object(cloudnest, "open_site", fake_open), \
                mock.patch.object(cloudnest, "wait_ready", fake_wait_ready), \
                mock.patch.object(cloudnest, "login_state", fake_login_state):
            res = asyncio.run(cloudnest.ask_one(None, self.site, Q, 0.1, out_dir=self.tmp))
        self.assertIn(res["status"], ("timeout", "empty"))
        self.assertNotEqual(res["status"], "ok")
        self.assertTrue((self.tmp / "kimi.fail.png").is_file())
        self.assertTrue((self.tmp / "debug" / "kimi.html").is_file())

    def test_fail_shot_error_does_not_break_ask_one(self):
        pg = ShotPage(fail=True)

        async def fake_open(ctx, site, fresh=True):
            return pg

        async def fake_wait_ready(pg_, site, timeout=40):
            return False

        async def fake_login_state(pg_, site, tries=2, interval=1.5):
            return False

        with mock.patch.object(cloudnest, "open_site", fake_open), \
                mock.patch.object(cloudnest, "wait_ready", fake_wait_ready), \
                mock.patch.object(cloudnest, "login_state", fake_login_state):
            res = asyncio.run(cloudnest.ask_one(None, self.site, Q, 1, out_dir=self.tmp))
        self.assertEqual(res["status"], "not_logged_in")           # 截图失败静默，不改状态
        self.assertFalse((self.tmp / "kimi.fail.png").exists())
        self.assertTrue((self.tmp / "kimi.json").is_file())

    def test_keep_raw_writes_raw_html_for_failed_site(self):
        pg = ShotPage()

        async def fake_open(ctx, site, fresh=True):
            return pg

        async def fake_wait_ready(pg_, site, timeout=40):
            return False

        async def fake_login_state(pg_, site, tries=2, interval=1.5):
            return False

        with mock.patch.object(cloudnest, "open_site", fake_open), \
                mock.patch.object(cloudnest, "wait_ready", fake_wait_ready), \
                mock.patch.object(cloudnest, "login_state", fake_login_state):
            res = asyncio.run(cloudnest.ask_one(None, self.site, Q, 1, out_dir=self.tmp, keep_raw=True))
        self.assertEqual(res["status"], "not_logged_in")
        self.assertTrue((self.tmp / "kimi.raw.html").is_file())    # out/<site>.raw.html 失败站也落盘
        self.assertIn("raw", (self.tmp / "kimi.raw.html").read_text(encoding="utf-8"))


# ---------- v2.2：converge 实时输出 ----------

class TestConvergeLiveOutput(ConvergeFlowBase):
    """逐站完成即回显：phase1 每站一行、phase2 每站一行、phase3 开始/完成各一行；
    只走 stdout，progress.json 结构不变。"""

    def run_live(self, eng, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            data = asyncio.run(cloudnest.converge_core(self.sites, Q, 30, self.tmp, engine=eng, **kw))
        return data, buf.getvalue()

    def test_phase1_prints_one_line_per_site_completion_and_failure(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"),
                           "b": ("乙" * 40, "ok", "stable"),
                           "c": ("", "timeout", "timeout")})
        _, out = self.run_live(eng)
        lines = out.splitlines()
        self.assertIn(f"[1/3 初答] 并发提问 3 站：{self.sites[0]['name']}、{self.sites[1]['name']}、{self.sites[2]['name']}…",
                      lines)
        done = [x for x in lines if x.startswith("[1/3 初答] ✅ 完成")]
        fail = [x for x in lines if x.startswith("[1/3 初答] ❌ 失败")]
        self.assertEqual(len(done), 2)
        self.assertEqual(len(fail), 1)
        self.assertIn("甲站：", done[0])
        self.assertIn("10 字", done[0])
        self.assertIn("乙站：", done[1])
        self.assertIn("40 字", done[1])
        self.assertIn("丙站：", fail[0])
        self.assertIn("timeout", fail[0])

    def test_phase2_prints_each_critique_line_and_phase3_start_done(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"),
                           "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 20, "ok", "stable")}, crit_fail=("a",))
        _, out = self.run_live(eng)
        lines = out.splitlines()
        # phase2：主站 b，a 评审超时、c 评审成功
        self.assertTrue(any(x.startswith("[2/3 评审] ✅ 完成 丙站") and "6 字" in x for x in lines))
        self.assertTrue(any(x.startswith("[2/3 评审] ❌ 失败 甲站") and "评审超时" in x for x in lines))
        # phase3：开始行 + 完成行（含字数/耗时）
        self.assertIn("[3/3 终稿] 主站 乙站 出终稿…（超时 30s）", lines)
        fin = [x for x in lines if x.startswith("[3/3 终稿] ✅ 完成")]
        self.assertEqual(len(fin), 1)
        self.assertIn("乙站：", fin[0])
        self.assertIn("7 字", fin[0])          # "最终修订版答案" 7 字
        self.assertRegex(fin[0], r"\d+\.\d+s")

    def test_skip_critique_prints_skip_lines_and_no_phase2_ask(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"),
                           "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 20, "ok", "stable")})
        data, out = self.run_live(eng, skip_critique=True)
        lines = out.splitlines()
        self.assertIn("[2/3 评审] --skip-critique：跳过 2 站评审", lines)
        skips = [x for x in lines if x.startswith("[2/3 评审] ⏭ 跳过")]
        self.assertEqual(len(skips), 2)
        self.assertTrue(all("--skip-critique" in x for x in skips))
        self.assertEqual(data["final"]["degraded"], False)
        # 只有 phase1 三站 + 主站终稿一次，无评审追问
        self.assertEqual(len(eng.calls), 4)

    def test_phase3_degraded_prints_fallback_line(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"),
                           "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 20, "ok", "stable")}, final_fail=True)
        data, out = self.run_live(eng)
        self.assertTrue(data["final"]["degraded"])
        self.assertTrue(any(x.startswith("[3/3 终稿] ❌ 失败") and "degraded" in x and "回退主站初答" in x
                            for x in out.splitlines()))

    def test_echo_false_is_silent(self):
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"),
                           "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 20, "ok", "stable")})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            asyncio.run(cloudnest.converge_core(self.sites, Q, 30, self.tmp, engine=eng, echo=False))
        self.assertEqual(buf.getvalue(), "")

    def test_phase_line_builders_cover_failure_variants(self):
        site = {"id": "kimi", "name": "Kimi"}
        ok = {"status": "ok", "answer": "答" * 12, "chars": 12, "elapsed": 3.456}
        self.assertEqual(cloudnest.converge_phase1_line(site, ok), "[1/3 初答] ✅ 完成 Kimi：3.5s，12 字")
        bad = {"status": "timeout", "answer": "", "elapsed": 20.0, "error": "超时 20s 没等到答案"}
        self.assertEqual(cloudnest.converge_phase1_line(site, bad), "[1/3 初答] ❌ 失败 Kimi：超时 20s 没等到答案（20.0s）")
        # 无 error 时回退 end_reason / status；超长原因截 80 字
        no_err = {"status": "error", "answer": "", "elapsed": 0, "end_reason": "x" * 120}
        line = cloudnest.converge_phase1_line(site, no_err)
        self.assertTrue(line.startswith("[1/3 初答] ❌ 失败 Kimi：xxx"))
        self.assertEqual(len(line.split("Kimi：", 1)[1].rsplit("（", 1)[0]), 80)
        # phase2 三态
        self.assertEqual(cloudnest.converge_phase2_line(site, {"status": "ok", "answer": "评审" * 3}, 2.0),
                         "[2/3 评审] ✅ 完成 Kimi：2.0s，6 字")
        self.assertIn("⏭ 跳过 Kimi：已指定 --skip-critique",
                      cloudnest.converge_phase2_line(site, {"status": "skipped", "answer": "", "error": "已指定 --skip-critique"}))
        self.assertEqual(cloudnest.converge_phase2_line(site, {"status": "failed", "answer": "", "error": "评审超时"}, 9.9),
                         "[2/3 评审] ❌ 失败 Kimi：评审超时（9.9s）")
        # phase3 四态
        self.assertEqual(cloudnest.converge_phase3_start_line(site, 60), "[3/3 终稿] 主站 Kimi 出终稿…（超时 60s）")
        self.assertEqual(cloudnest.converge_phase3_line(site, {"degraded": False, "answer": "终" * 5}, 4.0),
                         "[3/3 终稿] ✅ 完成 Kimi：4.0s，5 字")
        self.assertEqual(cloudnest.converge_phase3_line(site, {"degraded": True, "answer": "初答", "end_reason": "timeout"}, 30.0),
                         "[3/3 终稿] ❌ 失败 Kimi：timeout；已回退主站初答（degraded，30.0s）")
        self.assertIn("主站初答为空，跳过终稿",
                      cloudnest.converge_phase3_line(site, {"degraded": True, "answer": ""}))

    def test_progress_json_structure_unchanged_by_live_output(self):
        """实时输出只走 stdout：progress.json 字段集合与既有结构一致（无新增 phase 输出字段）。"""
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable"),
                           "b": ("乙" * 40, "ok", "stable"),
                           "c": ("丙" * 20, "ok", "stable")})
        self.run_live(eng)
        prog = self.read_progress()
        self.assertEqual(set(prog.keys()),
                         {"run_id", "state", "question", "started_at", "mode", "sites",
                          "results", "total_elapsed"})
        self.assertEqual([r["site"] for r in prog["results"]], ["a", "b", "c"])
        for r in prog["results"]:
            self.assertNotIn("live_line", r)

    def test_single_site_still_converges_without_critique(self):
        """kimi 被踢出默认队伍后 --sites kimi 单站也能跑完：无评审对象，主站自我修订。"""
        self.sites = [s for s in mini_sites() if s["id"] == "a"]
        eng = flow_engine({"a": ("甲" * 10, "ok", "stable")})
        eng.calls = []
        data, out = self.run_live(eng)
        self.assertEqual(data["main_site"], "a")
        self.assertEqual(data["critiques"], [])
        self.assertEqual(data["final"]["degraded"], False)
        self.assertIn("其余 0 站评审", out)
        self.assertEqual([c["site"] for c in eng.calls], ["a", "a"])


class TestConvergeOutOption(unittest.TestCase):
    """v2.4：converge --out 由调用方指定输出目录（工作台用它让轮次 id 与目录名严格一致）。"""

    def _run_cmd_converge(self, out_arg):
        cfg = {"sites": [{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}]}
        args = types.SimpleNamespace(sites="", fast=False, question="q", question_file="",
                                     judge="", timeout=5, skip_critique=True, keep_raw=False,
                                     tag="", out=out_arg)
        fake_data = {
            "question": "q",
            "phase1": {"results": [{"site": "a", "name": "甲", "status": "ok", "answer": "甲答",
                                     "elapsed": 0.1, "chars": 2, "end_reason": "stable"}]},
            "critiques": [], "final": {"status": "ok", "degraded": False, "answer": "终稿"},
            "main_site": "a", "judge": "", "total_elapsed": 0.2, "time": "2026-12-30 19:30:00",
        }
        captured = {}

        async def fake_core(sites, q, timeout, out_dir, **kw):
            captured["out_dir"] = Path(out_dir)
            return fake_data

        with mock.patch.object(cloudnest, "resolve_sites",
                               return_value=[{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}]), \
             mock.patch.object(cloudnest, "converge_core", side_effect=fake_core), \
             mock.patch.object(cloudnest, "resolve_question", return_value="q"), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = asyncio.run(cloudnest.cmd_converge(cfg, args))
        return rc, captured

    def test_cmd_converge_uses_out_argument(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "20261230-193000-converge"
            rc, cap = self._run_cmd_converge(str(target))
            self.assertEqual(rc, 0)
            self.assertEqual(cap["out_dir"], target)
            self.assertTrue(target.is_dir())


if __name__ == "__main__":
    unittest.main()
