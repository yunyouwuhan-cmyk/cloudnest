# -*- coding: utf-8 -*-
"""workbench.py 的离线冒烟单测（纯函数部分，不启服务、不联网、不写 out/）。

覆盖：
- 模块可安全 import，核心纯函数可调用
- site_config() 读到 v2 的 5 站（含 deepseek）与名称
- default_site_ids() 仍是默认四站（deepseek 不参与默认）
- list_templates() 能列出模板
- compute_summary(fixture) 的汇总口径与 report.success_count / compute_insights 一致
  （ok_count、total、lengths、相似度矩阵同源）
- _structure / _bigrams / _jaccard 基础性质
- v1 旧结果（无 status）也能汇总：有 answer 即算成功
- 站点管理（v2.2）：GET /api/sites 实时读 sites.json；toggle/remove/add 的校验、原子写与键序保持
- 站点管理路由与 UI 入口（离线模拟 handler，不发真实 HTTP 请求）
- /api/converge 是 spawn 后立即返回（不阻塞等子进程结束）
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import workbench
    WB_IMPORT_ERROR = None
except BaseException as exc:  # noqa: BLE001
    workbench = None
    WB_IMPORT_ERROR = exc

try:
    import report
    REPORT_IMPORT_ERROR = None
except BaseException as exc:  # noqa: BLE001
    report = None
    REPORT_IMPORT_ERROR = exc

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_result.json"
EXPECTED_FOUR = ["doubao", "yuanbao", "kimi", "tongyi"]


def sample_v2():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class WorkbenchTestBase(unittest.TestCase):
    def setUp(self):
        if workbench is None:
            self.fail("workbench.py 导入失败: %r" % (WB_IMPORT_ERROR,))


class TestWorkbenchConfig(WorkbenchTestBase):
    def test_module_importable(self):
        for name in ("compute_summary", "site_config", "default_site_ids", "list_templates"):
            self.assertTrue(callable(getattr(workbench, name, None)), "workbench.%s 应可调用" % name)

    def test_site_config_has_five_v2_sites(self):
        sites = workbench.site_config()
        ids = [s.get("id") for s in sites]
        # 站点列表可由工作台「站点管理」增删（v2.2）：只强制默认队与结构约束，
        # 标准站点存在时仍按 v2.2 约定校验字段。
        self.assertGreaterEqual(len(ids), 4, "site_config 至少应有 4 站：%r" % (ids,))
        self.assertEqual(len(ids), len(set(ids)), "站点 id 不能重复：%r" % (ids,))
        by_id = {s["id"]: s for s in sites}
        self.assertEqual(by_id["doubao"].get("name"), "豆包")
        if "deepseek" in by_id:
            self.assertEqual(by_id["deepseek"].get("name"), "DeepSeek")
            self.assertIn("chat.deepseek.com", by_id["deepseek"].get("url", ""))
        # default 标记（v2.2 起）：未写或 true=默认出战；kimi（若仍在配置里）default=false
        for sid in ("doubao", "yuanbao", "tongyi", "deepseek"):
            if sid in by_id:
                self.assertIsNot(by_id[sid].get("default"), False, "%s 应为默认站" % sid)
        if "kimi" in by_id:
            self.assertFalse(by_id["kimi"].get("default"), "kimi 默认不参与（sites.json 里 default=false）")

    def test_default_site_ids_are_the_classic_five(self):
        self.assertEqual(workbench.default_site_ids(), ["doubao", "yuanbao", "tongyi", "deepseek"],
                         "默认圆桌应含 doubao/yuanbao/tongyi/deepseek 四站（kimi 默认不参与）")

    def test_list_templates(self):
        tpls = workbench.list_templates()
        self.assertIsInstance(tpls, list)
        self.assertTrue(tpls, "应至少列出一个模板（多AI交叉验证）")
        for t in tpls:
            self.assertIn("name", t)
            self.assertIn("file", t)
        names = [t["name"] for t in tpls]
        self.assertIn("多AI交叉验证", names)


class TestComputeSummary(WorkbenchTestBase):
    def test_fixture_summary(self):
        s = workbench.compute_summary(sample_v2())
        self.assertEqual(s["ok_count"], 1, "只有 ok 才算成功")
        self.assertEqual(s["total"], 4)
        self.assertEqual(s["total_elapsed"], 120.7)
        self.assertEqual(s["total_chars"], 668, "465 + 203 + 0 + 0")
        self.assertEqual(s["sources_count"], 3)
        self.assertTrue(s["with_sources"])
        self.assertEqual(s["tag"], "回归测试")
        self.assertEqual(s["template"], "多AI交叉验证")
        # 失败/可重试站点：incomplete/timeout/blocked 都不算 ok
        failed_sites = [x.get("site") for x in s["failed"]]
        self.assertEqual(sorted(failed_sites), sorted(["yuanbao", "kimi", "tongyi"]))
        self.assertEqual(sorted(s["retryable"]), sorted(["yuanbao", "kimi", "tongyi"]),
                         "incomplete / timeout / blocked 都应可重试")
        # 结构识别
        self.assertTrue(s["structure"]["doubao"]["table"])
        self.assertTrue(s["structure"]["doubao"]["code"])
        self.assertTrue(s["structure"]["doubao"]["list"])
        for flag in ("table", "code", "list"):
            self.assertFalse(s["structure"]["kimi"][flag], "空回答不应识别出 %s" % flag)

    def test_cross_tool_consistency_with_report(self):
        """workbench.compute_summary 与 report.success_count / compute_insights 口径一致。"""
        if report is None:
            self.skipTest("report.py 不可用: %r" % (REPORT_IMPORT_ERROR,))
        data = sample_v2()
        wb = workbench.compute_summary(data)
        ok, total = report.success_count(data)
        self.assertEqual((wb["ok_count"], wb["total"]), (ok, total),
                         "workbench 与 report 的成功数口径应一致")
        ins = report.compute_insights(data["results"])
        self.assertEqual(wb["lengths"], ins["lengths"], "两处字数口径应一致")
        # 相似度：workbench 保留 2 位、report 保留 4 位，四舍五入到 2 位后应一致
        wb_m = wb["similarity"]["matrix"]
        rp_m = ins["similarity"]
        self.assertEqual(len(wb_m), len(rp_m))
        for i in range(len(rp_m)):
            for j in range(len(rp_m)):
                self.assertAlmostEqual(wb_m[i][j], rp_m[i][j], places=2,
                                       msg="相似度 [%d][%d] 不一致: wb=%r report=%r"
                                           % (i, j, wb_m[i][j], rp_m[i][j]))

    def test_similarity_zero_for_empty_and_self_one(self):
        s = workbench.compute_summary(sample_v2())
        m = s["similarity"]["matrix"]
        # kimi(2)/tongyi(3) 无正文 -> 所在行列全 0
        for k in (2, 3):
            for i in range(4):
                self.assertEqual(m[k][i], 0.0)
                self.assertEqual(m[i][k], 0.0)
        # 非空站自身相似度 = 1
        self.assertEqual(m[0][0], 1.0)
        self.assertEqual(m[1][1], 1.0)
        # 对称
        for i in range(4):
            for j in range(4):
                self.assertEqual(m[i][j], m[j][i])
        self.assertEqual(s["similarity"]["names"], ["豆包", "腾讯元宝", "Kimi", "通义千问"])

    def test_v1_like_data_defaults(self):
        """缺 status 的 v1 结果：有 answer 视为成功，空 answer 视为失败。"""
        data = {
            "time": "2026-12-30 15:55:23",
            "question": "1+1等于几？",
            "results": [
                {"site": "doubao", "name": "豆包", "answer": "2", "elapsed": 1.0},
                {"site": "kimi", "name": "Kimi", "answer": "", "elapsed": 2.0},
            ],
        }
        s = workbench.compute_summary(data)
        self.assertEqual(s["total"], 2)
        self.assertEqual(s["ok_count"], 1, "v1 无 status 时，有正文即算成功")
        self.assertEqual([x.get("site") for x in s["failed"]], ["kimi"])


class TestSmallHelpers(WorkbenchTestBase):
    def test_structure_detection(self):
        cases = [
            ("对比如下：\n\n| 项 | 值 |\n|---|---|\n| a | 1 |\n", "table", True),
            ("示例：\n\n```python\nprint('hi')\n```\n", "code", True),
            ("要点：\n\n- 第一条\n- 第二条\n", "list", True),
            ("这是一段普通文字，没有任何特殊结构。", "table", False),
            ("这是一段普通文字，没有任何特殊结构。", "code", False),
            ("这是一段普通文字，没有任何特殊结构。", "list", False),
        ]
        for text, flag, expected in cases:
            st = workbench._structure(text)
            self.assertEqual(bool(st[flag]), expected, "_structure(%r)[%s] 应为 %r: %r"
                             % (text[:20], flag, expected, st))

    def test_bigrams_and_jaccard(self):
        a = workbench._bigrams("云巢智协是一个工具")
        self.assertTrue(a, "非空文本的 bigram 集合不应为空")
        self.assertEqual(workbench._jaccard(workbench._bigrams("同样的文本"), workbench._bigrams("同样的文本")), 1.0)
        self.assertEqual(workbench._jaccard(workbench._bigrams(""), workbench._bigrams("任意文本")), 0.0)
        x = workbench._jaccard(workbench._bigrams("甲乙丙丁"), workbench._bigrams("甲乙戊己"))
        y = workbench._jaccard(workbench._bigrams("甲乙戊己"), workbench._bigrams("甲乙丙丁"))
        self.assertEqual(x, y, "Jaccard 应满足对称性")
        self.assertGreaterEqual(x, 0.0)
        self.assertLessEqual(x, 1.0)


class _FakeProc:
    """假子进程：只记录命令行并表现得“一直在跑”，不真的启动任何东西。"""

    def __init__(self, cmd, **kw):
        self.cmd = list(cmd)
        self.kw = kw
        self.pid = 424242
        self.returncode = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class ConvergeTestBase(WorkbenchTestBase):
    """协同收敛相关测试的公共夹具：临时 out/、假站点表、假 Popen，全部离线。"""

    SITES = [
        {"id": "doubao", "name": "豆包", "configured": True, "fast": True},
        {"id": "deepseek", "name": "DeepSeek", "configured": True, "fast": True},
        {"id": "kimi", "name": "Kimi", "configured": True, "fast": False},
        {"id": "tongyi", "name": "通义千问", "configured": True, "fast": True},
    ]

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "out"
        self.out.mkdir()
        self._old_active = workbench._ACTIVE
        workbench._ACTIVE = None
        self.addCleanup(self._restore_active)
        patches = [
            mock.patch.object(workbench, "OUT_DIR", self.out),
            mock.patch.object(workbench, "site_config", return_value=[dict(s) for s in self.SITES]),
            mock.patch.object(workbench, "default_site_ids", return_value=["doubao", "kimi"]),
            mock.patch.object(workbench, "hive_caps", return_value={
                "hive_ok": True, "converge": True, "fast": True,
                "converge_fast": True, "converge_judge": True, "converge_skip_critique": True,
                "converge_out": True,
            }),
            mock.patch.object(workbench, "_log", lambda *a, **k: None),
            mock.patch.object(workbench, "_monitor", lambda active: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _restore_active(self):
        workbench._ACTIVE = self._old_active

    def _spawn(self, body):
        """调用 api_converge，返回 (响应, 捕获到的命令行列表)。Popen 被替换为假实现。"""
        calls = []

        def fake_popen(cmd, **kw):
            calls.append(list(cmd))
            return _FakeProc(cmd, **kw)

        workbench._ACTIVE = None  # 每次 spawn 都当作上一轮已经结束
        with mock.patch.object(workbench.subprocess, "Popen", side_effect=fake_popen):
            resp = workbench.api_converge(body)
        return resp, calls

    def _spawn_ask(self, body):
        """调用 api_ask，返回 (响应, 捕获到的命令行列表)。Popen 被替换为假实现。"""
        calls = []

        def fake_popen(cmd, **kw):
            calls.append(list(cmd))
            return _FakeProc(cmd, **kw)

        workbench._ACTIVE = None
        with mock.patch.object(workbench.subprocess, "Popen", side_effect=fake_popen):
            resp = workbench.api_ask(body)
        return resp, calls


class TestConvergeSpawn(ConvergeTestBase):
    def test_converge_spawn_command_all_flags(self):
        """fast 与 --sites 互斥（cloudnest 规则）：快问只问 fast 站；timeout/judge/skip_critique/tag 透传。"""
        body = {
            "question": "  为什么天空是蓝的？  ",
            "sites": ["doubao", "kimi", "deepseek"],
            "fast": True,
            "timeout": "300",
            "judge": "deepseek",
            "skip_critique": True,
            "tag": " 收敛测试 ",
        }
        resp, calls = self._spawn(body)
        self.assertEqual(len(calls), 1, "api_converge 应只启动一个后台进程")
        argv = calls[0]
        self.assertEqual(argv[:4], [workbench.PYTHON, "-u", str(workbench.CLOUDNEST_SCRIPT), "converge"],
                         "命令前缀应为 python -u cloudnest.py converge")
        self.assertIn("--question=为什么天空是蓝的？", argv)
        self.assertIn("--fast", argv)
        self.assertNotIn("--sites=doubao,kimi,deepseek", argv,
                         "cloudnest --fast 与 --sites 互斥：快问站点由 sites.json 的 fast 字段决定，不再拼 --sites")
        self.assertFalse([a for a in argv if a.startswith("--sites=")], "快问时不应出现任何 --sites=")
        self.assertIn("--timeout=300", argv)
        self.assertIn("--judge=deepseek", argv)
        self.assertIn("--skip-critique", argv)
        self.assertIn("--tag=收敛测试", argv)
        self.assertNotIn("--keep-raw", argv, "没传 keep_raw 时不应出现 --keep-raw")
        # 响应字段
        self.assertTrue(resp["ok"])
        self.assertTrue(resp["started"])
        self.assertEqual(resp["mode"], "converge")
        self.assertEqual(resp["id"], resp["run_id"])
        self.assertEqual(resp["dir"], resp["id"])
        self.assertRegex(resp["id"], r"^\d{8}-\d{6}-converge$",
                         "id 应与目录名/run 列表同一口径：<ts>-converge")
        # 实际席位 = fast=true 的站（sites.json 决定），不是请求里勾选的 [doubao, kimi, deepseek]
        self.assertEqual([s["id"] for s in resp["sites"]], ["doubao", "deepseek", "tongyi"])
        self.assertEqual([s["name"] for s in resp["sites"]], ["豆包", "DeepSeek", "通义千问"])
        self.assertTrue(resp["fast"])
        self.assertEqual(resp["judge"], "deepseek")
        self.assertTrue(resp["skip_critique"])
        self.assertEqual(resp["timeout"], 300)
        # 目录由 cloudnest 自建（这里不应提前建 out/<ts>-converge/），日志先落 out/ 根下
        self.assertFalse((self.out / resp["id"]).exists(),
                         "converge 目录应由 cloudnest 自己 unique_dir 建，workbench 不抢先建")
        log_file = self.out / (resp["id"] + ".log")
        self.assertTrue(log_file.is_file(), "启动日志应先写在 out/ 根下")
        self.assertIn("converge", log_file.read_text(encoding="utf-8"))
        # 进程登记为当前运行
        self.assertIsNotNone(workbench._ACTIVE)
        self.assertEqual(workbench._ACTIVE["kind"], "converge")
        self.assertEqual(workbench._ACTIVE["run_id"] + "-converge", resp["id"])
        self.assertEqual(workbench._ACTIVE["dir"].name, resp["id"])

    def test_converge_spawn_minimal_defaults(self):
        """只给问题：默认站点、无 fast/--timeout/--judge/--skip-critique/--tag/--keep-raw。"""
        resp, calls = self._spawn({"question": "1+1=?", "fast": False, "skip_critique": 0})
        argv = calls[0]
        self.assertEqual(argv, [workbench.PYTHON, "-u", str(workbench.CLOUDNEST_SCRIPT), "converge",
                                "--question=1+1=?", f"--out={self.out / resp['id']}",
                                "--sites=doubao,kimi"])
        self.assertFalse(resp["fast"])
        self.assertIsNone(resp["judge"])
        self.assertFalse(resp["skip_critique"])
        self.assertIsNone(resp["timeout"])

    def test_converge_spawn_passes_out_matching_returned_id(self):
        """v2.4：--out 让 cloudnest 直接写预期目录，返回 id 与目录名严格一致（不再跨秒错位）。"""
        resp, calls = self._spawn({"question": "q", "sites": ["doubao", "kimi"]})
        argv = calls[0]
        self.assertIn(f"--out={self.out / resp['id']}", argv)
        self.assertEqual(resp["id"], workbench._ACTIVE["run_id"] + "-converge")
        self.assertEqual(workbench._ACTIVE["dir"].name, resp["id"])

    def test_converge_spawn_old_engine_omits_out(self):
        """旧版 cloudnest 不认识 --out：不传，退回自建目录 + id 容错。"""
        with mock.patch.object(workbench, "hive_caps", return_value={"hive_ok": True, "converge": True}):
            resp, calls = self._spawn({"question": "q", "sites": ["doubao"]})
        self.assertFalse([a for a in calls[0] if a.startswith("--out=")])
        self.assertTrue(resp["started"])

    def test_converge_bool_variants_and_keep_raw(self):
        """fast/keep_raw 接受 1/'true'/'on' 等真值写法，keep_raw 透传 --keep-raw。"""
        resp, calls = self._spawn({
            "question": "q", "sites": "doubao,kimi", "fast": "on",
            "keep_raw": 1, "skip_critique": "yes", "timeout": 60,
        })
        argv = calls[0]
        self.assertIn("--fast", argv)
        self.assertIn("--keep-raw", argv)
        self.assertIn("--skip-critique", argv)
        self.assertIn("--timeout=60", argv)
        self.assertTrue(resp["fast"])
        self.assertEqual(resp["timeout"], 60)
        # 假值不产生开关
        resp2, calls2 = self._spawn({"question": "q2", "sites": ["doubao"], "fast": "no", "keep_raw": 0})
        self.assertNotIn("--fast", calls2[0])
        self.assertNotIn("--keep-raw", calls2[0])
        self.assertFalse(resp2["fast"])

    def test_converge_requires_hive_support(self):
        """cloudnest.py 未就绪 / 未实现 converge 子命令时拒绝启动，且不 spawn 进程。"""
        with mock.patch.object(workbench, "hive_caps", return_value={"hive_ok": True, "converge": False}):
            with mock.patch.object(workbench.subprocess, "Popen",
                                   side_effect=AssertionError("不应启动进程")):
                with self.assertRaises(workbench.WBError) as ctx:
                    workbench.api_converge({"question": "q", "sites": ["doubao"]})
        self.assertIn("不支持协同收敛", str(ctx.exception))
        with mock.patch.object(workbench, "hive_caps", return_value={"hive_ok": False}):
            with self.assertRaises(workbench.WBError) as ctx2:
                workbench.api_converge({"question": "q", "sites": ["doubao"]})
        self.assertEqual(ctx2.exception.status, 500)


class TestFastMode(ConvergeTestBase):
    """全局「快问」：ask 与 converge 都带 --fast，且按 sites.json 的 fast 字段取站点集合。"""

    def test_api_ask_fast_flag_and_sites(self):
        """/api/ask 带 fast：命令用 --fast（不拼 --sites），响应给出实际 fast 站点；不带 fast 时照旧。"""
        resp, calls = self._spawn_ask({"question": "快问 q", "sites": ["kimi"], "fast": True})
        argv = calls[0]
        self.assertEqual(argv[:4], [workbench.PYTHON, "-u", str(workbench.CLOUDNEST_SCRIPT), "run"],
                         "命令前缀应为 python -u cloudnest.py run")
        self.assertIn("--fast", argv)
        self.assertFalse([a for a in argv if a.startswith("--sites=")],
                         "cloudnest --fast 与 --sites 互斥：快问时不应出现 --sites=")
        self.assertIn("--question=快问 q", argv)
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["mode"], "ask")
        self.assertTrue(resp["fast"])
        self.assertEqual([s["id"] for s in resp["sites"]], ["doubao", "deepseek", "tongyi"])
        self.assertEqual([s["name"] for s in resp["sites"]], ["豆包", "DeepSeek", "通义千问"])

        resp2, calls2 = self._spawn_ask({"question": "普通 q", "sites": ["kimi"]})
        argv2 = calls2[0]
        self.assertIn("--sites=kimi", argv2)
        self.assertNotIn("--fast", argv2)
        self.assertFalse(resp2["fast"])
        self.assertEqual([s["id"] for s in resp2["sites"]], ["kimi"])

    def test_fast_requires_fast_sites_and_hive_support(self):
        """没有 fast=true 站点、或旧 cloudnest 不支持 --fast 时拒绝快问，且不 spawn 进程。"""
        no_fast = [dict(s, fast=False) for s in self.SITES]
        with mock.patch.object(workbench, "site_config", return_value=no_fast):
            with mock.patch.object(workbench.subprocess, "Popen",
                                   side_effect=AssertionError("不应启动进程")):
                for fn in (workbench.api_ask, workbench.api_converge):
                    with self.assertRaises(workbench.WBError) as ctx:
                        fn({"question": "q", "sites": ["doubao"], "fast": True})
                    self.assertIn("还没有 fast=true 的站点", str(ctx.exception))
        with mock.patch.object(workbench, "hive_caps", return_value={
                "hive_ok": True, "converge": True, "fast": False, "converge_fast": False}):
            with mock.patch.object(workbench.subprocess, "Popen",
                                   side_effect=AssertionError("不应启动进程")):
                with self.assertRaises(workbench.WBError) as ctx2:
                    workbench.api_ask({"question": "q", "sites": ["doubao"], "fast": True})
                self.assertIn("不支持快问", str(ctx2.exception))
                with self.assertRaises(workbench.WBError) as ctx3:
                    workbench.api_converge({"question": "q", "fast": True})
                self.assertIn("不支持快问", str(ctx3.exception))
        self.assertIsNone(workbench._ACTIVE, "拒绝快问后不应留下 active 运行")


class TestConvergeValidation(ConvergeTestBase):
    def _expect_error(self, body, fragment=None, status=None):
        with mock.patch.object(workbench.subprocess, "Popen",
                               side_effect=AssertionError("参数不合法时不应启动进程")):
            with self.assertRaises(workbench.WBError) as ctx:
                workbench.api_converge(body)
        exc = ctx.exception
        if fragment:
            self.assertIn(fragment, str(exc))
        if status is not None:
            self.assertEqual(exc.status, status)
        return exc

    def test_invalid_question(self):
        for q, frag in ((None, "问题不能为空"), ("", "问题不能为空"), ("   ", "问题不能为空"),
                        ("x" * 20001, "问题太长")):
            self._expect_error({"question": q, "sites": ["doubao"]}, frag)
        # 校验失败不应留下 active 运行
        self.assertIsNone(workbench._ACTIVE)

    def test_invalid_sites_and_judge(self):
        self._expect_error({"question": "q", "sites": ["gpt5"]}, "未知站点")
        self._expect_error({"question": "q", "sites": 123}, "sites 必须是")
        self._expect_error({"question": "q", "sites": ["doubao"], "judge": "kimi"},
                           "必须在已选席位里")
        self._expect_error({"question": "q", "sites": ["doubao"], "judge": "nobody"},
                           "未知的主站")
        # 未配置的站点不能上场/不能当主站
        sites = [dict(s) for s in self.SITES]
        sites[2]["configured"] = False  # kimi 未配置
        with mock.patch.object(workbench, "site_config", return_value=sites):
            self._expect_error({"question": "q", "sites": ["doubao", "kimi"]},
                               "还没在 sites.json 里配置好")
            self._expect_error({"question": "q", "sites": ["doubao"], "judge": "kimi"},
                               "还没在 sites.json 里配置好")

    def test_timeout_validation(self):
        for bad in (5, 1801, 0, -10, "abc", "30.5", 30.5, True, [60]):
            self._expect_error({"question": "q", "sites": ["doubao"], "timeout": bad},
                               "超时时间")
        # 合法边界与数字字符串
        self.assertIsNone(workbench._parse_converge_timeout(None))
        self.assertIsNone(workbench._parse_converge_timeout("  "))
        self.assertEqual(workbench._parse_converge_timeout(10), 10)
        self.assertEqual(workbench._parse_converge_timeout(1800), 1800)
        self.assertEqual(workbench._parse_converge_timeout("600"), 600)
        self.assertEqual(workbench._parse_converge_timeout(60.0), 60)
        resp, calls = self._spawn({"question": "q", "sites": ["doubao"], "timeout": 10})
        self.assertIn("--timeout=10", calls[0])
        self.assertEqual(resp["timeout"], 10)
        resp, calls = self._spawn({"question": "q", "sites": ["doubao"], "timeout": 1800})
        self.assertIn("--timeout=1800", calls[0])
        self.assertEqual(resp["timeout"], 1800)

    def test_busy_returns_409(self):
        """已有运行在跑时，/api/converge 与 /api/ask 一样返回 409，不启动第二个进程。"""
        with mock.patch.object(workbench, "_active_alive", return_value={"run_id": "busy"}):
            exc = self._expect_error({"question": "q", "sites": ["doubao"]},
                                     "圆桌正在会谈中", status=409)
        self.assertEqual(exc.status, 409)

    def test_converge_fast_judge_must_be_fast_site(self):
        """快问时主站必须也在 fast 集合里；合法主站正常透传 --judge。"""
        self._expect_error({"question": "q", "fast": True, "judge": "kimi"},
                           "快问模式下主站必须是")
        resp, calls = self._spawn({"question": "q", "fast": True, "judge": "tongyi"})
        self.assertIn("--fast", calls[0])
        self.assertIn("--judge=tongyi", calls[0])
        self.assertFalse([a for a in calls[0] if a.startswith("--sites=")])
        self.assertEqual(resp["judge"], "tongyi")

    def test_old_hive_converge_flags_rejected(self):
        """旧版 converge 缺 --fast/--judge/--skip-critique 时拒绝对应选项，不 spawn。"""
        cases = [
            ({"hive_ok": True, "converge": True, "converge_fast": False},
             {"question": "q", "fast": True}, "不支持快问"),
            ({"hive_ok": True, "converge": True, "converge_judge": False},
             {"question": "q", "sites": ["doubao"], "judge": "doubao"}, "不支持指定主站"),
            ({"hive_ok": True, "converge": True, "converge_skip_critique": False},
             {"question": "q", "sites": ["doubao"], "skip_critique": True}, "不支持跳过互评"),
        ]
        for caps, body, frag in cases:
            with mock.patch.object(workbench, "hive_caps", return_value=caps):
                self._expect_error(body, frag)

    def test_followup_rejected_for_converge_parent(self):
        """P2-3 后端兜底：协同收敛结果没有各站会话地址，followup 提前拒绝并给友好提示，不 spawn。"""
        d = self.out / "20261230-180500-converge"
        _write_json(d / "result.json", {
            "mode": "converge", "question": "q",
            "phase1": {"mode": "ask", "results": []},
            "final": {"site": "doubao", "answer": "最终答案", "status": "ok"},
        })
        caps = {"hive_ok": True, "converge": True, "fast": True, "followup": True,
                "converge_fast": True, "converge_judge": True, "converge_skip_critique": True}
        with mock.patch.object(workbench, "hive_caps", return_value=caps):
            with mock.patch.object(workbench.subprocess, "Popen",
                                   side_effect=AssertionError("不应启动进程")):
                with self.assertRaises(workbench.WBError) as ctx:
                    workbench.api_ask({"question": "继续", "sites": ["doubao"],
                                       "mode": "followup", "parent": d.name})
        self.assertIn("协同收敛结果不支持追问", str(ctx.exception))
        self.assertIn("另开一轮提问", str(ctx.exception))
        self.assertIsNone(workbench._ACTIVE, "拒绝追问后不应留下 active 运行")


class TestScanRunsConverge(ConvergeTestBase):
    def test_scan_runs_recognizes_converge_result(self):
        """out/<ts>-converge/ 与 ask 目录并列识别，模式为 converge；-2 冲突目录也算。"""
        d1 = self.out / "20261230-180000-converge"
        _write_json(d1 / "result.json", {
            "mode": "converge", "question": "协同收敛测试问题", "tag": "收敛",
            "time": "2026-12-30 18:00:00",
            "results": [
                {"site": "doubao", "name": "豆包", "status": "ok", "elapsed": 3.2, "chars": 100,
                 "answer": "x" * 100},
                {"site": "kimi", "name": "Kimi", "status": "ok", "elapsed": 4.1, "chars": 50,
                 "answer": "y" * 50},
                {"site": "deepseek", "name": "DeepSeek", "status": "timeout", "elapsed": 10,
                 "chars": 0, "answer": ""},
            ],
            "final": {"site": "deepseek", "answer": "最终答案", "degraded": False, "status": "ok"},
            "total_elapsed": 18.4,
        })
        d2 = self.out / "20261230-183000-converge-2"  # 冲突目录，result 里没写 mode
        _write_json(d2 / "result.json", {
            "question": "冲突目录", "results": [
                {"site": "doubao", "name": "豆包", "status": "ok", "elapsed": 1.0, "chars": 10,
                 "answer": "z" * 10},
            ],
            "total_elapsed": 2.0,
        })
        d3 = self.out / "20261230-175000"  # 普通提问目录，带 mode
        _write_json(d3 / "result.json", {
            "mode": "ask", "question": "普通提问", "results": [
                {"site": "doubao", "name": "豆包", "status": "ok", "elapsed": 1.0, "chars": 5},
            ],
        })
        d4 = self.out / "20261230-170000"  # 旧 ask 目录，没写 mode
        _write_json(d4 / "result.json", {
            "question": "旧目录", "results": [
                {"site": "kimi", "name": "Kimi", "status": "ok", "elapsed": 1.0, "chars": 5},
            ],
        })
        (self.out / "20261230-160000-empty").mkdir()  # 空壳目录应被忽略

        rows = {r["dir"]: r for r in workbench.scan_runs()}
        self.assertEqual(rows[d1.name]["mode"], "converge")
        self.assertEqual(rows[d1.name]["ok"], 2)
        self.assertEqual(rows[d1.name]["total"], 3)
        self.assertEqual(rows[d1.name]["total_elapsed"], 18.4)
        self.assertEqual(rows[d1.name]["tag"], "收敛")
        self.assertEqual(rows[d1.name]["question"], "协同收敛测试问题")
        self.assertTrue(rows[d1.name]["has_result"])
        self.assertEqual(rows[d2.name]["mode"], "converge", "conflict -2 目录应从目录名识别为 converge")
        self.assertEqual(rows[d2.name]["ok"], 1)
        self.assertEqual(rows[d2.name]["total"], 1)
        self.assertEqual(rows[d3.name]["mode"], "ask")
        self.assertEqual(rows[d4.name]["mode"], "ask")
        self.assertNotIn("20261230-160000-empty", rows)
        # 排序：按时间倒序
        ordered = [r["dir"] for r in workbench.scan_runs()]
        self.assertEqual(ordered[0], d2.name)
        self.assertEqual(ordered[1], d1.name)

    def test_scan_runs_converge_progress_only(self):
        """进行中的 converge 只有 progress.json：模式显示 converge，状态按 in-flight 规则改写。"""
        running = self.out / "20261230-190000-converge"
        _write_json(running / "progress.json", {
            "run_id": "20261230-190000", "state": "running", "question": "跑到一半的问题",
            "started_at": "2026-12-30 19:00:00", "mode": "converge",
            "sites": ["doubao", "kimi", "deepseek", "tongyi"],
            "results": [
                {"site": "doubao", "name": "豆包", "phase": "done", "status": "ok", "elapsed": 2.0},
                {"site": "kimi", "name": "Kimi", "phase": "generating", "status": "running"},
            ],
            "total_elapsed": None,
        })
        interrupted = self.out / "20261230-185000-converge"
        _write_json(interrupted / "progress.json", {
            "run_id": "20261230-185000", "state": "running", "question": "中断的收敛",
            "mode": "converge", "sites": ["doubao", "kimi"], "results": [],
            "total_elapsed": None,
        })
        by_dir = {r["dir"]: r for r in workbench.scan_runs()}
        r = by_dir[running.name]
        self.assertEqual(r["mode"], "converge")
        self.assertEqual(r["total"], 4, "进行中总数取 progress.sites")
        self.assertEqual(r["ok"], 1)
        self.assertEqual(r["state"], "interrupted", "没有活跃进程时卡在 running 的轮次按 interrupted 显示")
        self.assertEqual(by_dir[interrupted.name]["mode"], "converge")
        # 当前活跃进程正是这个目录 → running
        proc = _FakeProc(["x"])
        workbench._ACTIVE = {"proc": proc, "dir": running, "kind": "converge",
                             "run_id": "20261230-190000", "out_dir": running}
        by_dir2 = {r["dir"]: r for r in workbench.scan_runs()}
        self.assertEqual(by_dir2[running.name]["state"], "running")

    def test_converge_run_id_is_resolvable_and_matches_runs(self):
        """P2-4：/api/runs 与 POST 用的 <ts>-converge 能被 RUN_ID_RE/resolve_dir 认，重启后按 id 可取结果。"""
        d = self.out / "20261230-180000-converge"
        _write_json(d / "result.json", {
            "mode": "converge", "question": "重启反查",
            "phase1": {"mode": "ask", "results": []},
            "final": {"site": "doubao", "answer": "最终答案", "status": "ok"},
            "total_elapsed": 3.2,
        })
        for ok_name in ("20261230-180000", "20261230-180000-2",
                        "20261230-180000-converge", "20261230-180000-converge-2"):
            self.assertTrue(workbench.RUN_ID_RE.match(ok_name), f"RUN_ID_RE 应接受 {ok_name}")
        for bad_name in ("20261230-180000-convergex", "20261230-180000-followup-2",
                         "20261230-180000-converge-x", "../20261230-180000"):
            self.assertFalse(workbench.RUN_ID_RE.match(bad_name), f"RUN_ID_RE 不应接受 {bad_name}")
        rows = {r["id"]: r for r in workbench.scan_runs()}
        self.assertIn(d.name, rows, "/api/runs 的 id 就是目录名 <ts>-converge")
        self.assertEqual(rows[d.name]["mode"], "converge")
        self.assertEqual(rows[d.name]["id"], rows[d.name]["dir"])
        # 模拟重启：_ACTIVE 为空，按 runs 里的 id / POST 返回的 id 都能解析到同一目录
        workbench._ACTIVE = None
        self.assertEqual(workbench.resolve_dir(d.name), d)
        self.assertEqual(workbench.resolve_dir(rows[d.name]["id"]), d)
        self.assertEqual(workbench.resolve_dir("20261230-180000"), d,
                         "裸 <ts> 也能反查到 <ts>-converge（旧链接兼容）")


class TestConvergeUi(WorkbenchTestBase):
    def test_ui_has_converge_and_fast_controls(self):
        """ui/index.html 含华山论剑模式、主站/跳过互评/快剑控件，并请求 /api/converge。"""
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for needle, why in [
            ('data-mode="converge"', "提问模式选择处应有「华山论剑」"),
            ('id="judgeSelect"', "应有 judge 主站下拉框"),
            ('id="skipCritToggle"', "应有「跳过互评」勾选"),
            ('id="fastToggle"', "应有全局「快剑」勾选"),
            ("'/api/converge'", "converge 应提交到 /api/converge"),
            ("body.fast = true", "ask 与 converge 都应带 fast:true"),
            ("body.judge", "应透传 judge"),
            ("body.skip_critique", "应透传 skip_critique"),
            ("function convergeFinalHTML", "应渲染最终答案"),
            ("converge: '华山论剑'", "模式名显示为华山论剑"),
            ("华山论剑", "模式名显示为华山论剑"),
        ]:
            self.assertIn(needle, html, why)
        self.assertGreaterEqual(html.count("body.fast = true"), 2, "ask 与 converge 两条路径都要带 fast")
        self.assertNotIn("<script src=\"http", html, "前端不得引入外部 CDN/脚本")
        self.assertNotIn("<link rel=\"stylesheet\" href=\"http", html, "前端不得引入外部样式")

    def test_ui_fast_semantics_follow_sites_json(self):
        """快剑选中时按 sites.json 的 fast 标记取集合：门派条、主站下拉、提交、切换都走 fast。"""
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for needle, why in [
            ("const on = fast ? (!!site.fast && !unavailable) : state.selected.has(site.id);",
             "快剑时门派条按 fast 显示"),
            ("btn.disabled = !!state.run || unavailable || fast;",
             "快剑时门派条禁用（勾选不生效，避免误以为能自选）"),
            ("return fast ? !!s.fast : state.selected.has(s.id);",
             "快剑时主站下拉只列 fast 站点"),
            ("return s.fast && s.configured !== false;",
             "提交时按 fast 取站点，而不是勾选集合"),
            ("ft.addEventListener('change'", "切换快剑要重画门派条与主站下拉"),
            ("快剑模式下门派由 sites.json 的 fast 标记决定", "快剑时点门派给出说明"),
        ]:
            self.assertIn(needle, html, why)

    def test_ui_hides_followup_button_for_converge(self):
        """P2-3 前端：converge 结果页不显示「再问这一轮」（隐藏按钮 + followupQuick 兜底提示）。"""
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function actionsHTML(failed, mode){", html, "actionsHTML 应接收当前轮 mode")
        self.assertIn("h += actionsHTML(failed, mode);", html, "调用处应把 mode 传进 actionsHTML")
        self.assertIn("华山论剑结果没有各站会话地址，无法再问", html, "followupQuick 应兜底拒绝并说明原因")
        seg = html[html.index("function actionsHTML"):html.index("function answerHTML")]
        self.assertEqual(seg.count('data-action="followup-quick"'), 1, "再问按钮只应出现一处")
        self.assertLess(seg.index("if (mode !== 'converge') {"), seg.index('data-action="followup-quick"'),
                        "再问按钮必须在 mode !== 'converge' 分支内，converge 结果页不显示")
        self.assertIn("const curMode = (cd.computed && cd.computed.mode) || (cd.data && cd.data.mode) || 'ask';",
                      html, "followupQuick 按当前结果 mode 判断")


# ==========================================================================
# 站点管理（v2.2）：list / toggle / remove / add
#   离线：临时目录里的 sites.json + mock 掉 cloudnest 能力/模板/状态探测，不发真实请求。
# ==========================================================================
SITES_FIXTURE = {
    "_说明": "站点配置（测试夹具）：不要动",
    "sites": [
        {"id": "doubao", "name": "豆包", "url": "https://www.doubao.com/chat/",
         "calibrated": True, "calibrated_at": "2026-12-30", "fast": True},
        {"id": "kimi", "name": "Kimi", "url": "https://www.kimi.com/",
         "calibrated": True, "calibrated_at": "2026-12-30", "fast": False, "default": False},
        {"id": "tongyi", "name": "通义千问", "url": "https://www.tongyi.com/",
         "calibrated": True, "calibrated_at": "2026-12-30", "fast": True},
    ],
}
ADD_BODY = {"id": "zhihu", "name": "知乎", "url": "https://www.zhihu.com/"}


class SitesAdminTestBase(unittest.TestCase):
    """站点管理测试夹具：临时 sites.json；不启动服务器、不联网、不 spawn 子进程。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.sites_file = self.dir / "sites.json"
        self.sites_file.write_text(json.dumps(SITES_FIXTURE, ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8")
        self._orig_status = dict(workbench._STATUS_CACHE)
        workbench._STATUS_CACHE["data"] = None
        workbench._STATUS_CACHE["t"] = 0.0
        self.addCleanup(self._restore_status)
        patches = [
            mock.patch.object(workbench, "SITES_FILE", self.sites_file),
            mock.patch.object(workbench, "hive_caps", return_value={}),
            mock.patch.object(workbench, "list_templates", return_value=[]),
            mock.patch.object(workbench, "get_status",
                              side_effect=AssertionError("站点管理不应触发 cloudnest status 探测")),
            mock.patch.object(workbench, "_log", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _restore_status(self):
        workbench._STATUS_CACHE.clear()
        workbench._STATUS_CACHE.update(self._orig_status)

    def _read(self):
        return json.loads(self.sites_file.read_text(encoding="utf-8"))

    def _raw_ids(self):
        return [s["id"] for s in self._read()["sites"] if isinstance(s, dict) and s.get("id")]


class TestSitesList(SitesAdminTestBase):
    def test_list_fields_and_login_from_cache(self):
        """GET /api/sites 行含 id/name/url/enabled/fast/calibrated/calibrated_at/login；登录态只读缓存。"""
        workbench._STATUS_CACHE["data"] = {"sites": [
            {"id": "doubao", "name": "豆包", "state": "logged_in"},
            {"id": "kimi", "name": "Kimi", "state": "not_logged_in"},
        ]}
        res = workbench.api_sites_list()
        self.assertTrue(res["ok"])
        rows = {r["id"]: r for r in res["sites"]}
        self.assertEqual(rows["doubao"]["url"], "https://www.doubao.com/chat/")
        self.assertIs(rows["doubao"]["enabled"], True)
        self.assertIs(rows["doubao"]["fast"], True)
        self.assertIs(rows["doubao"]["calibrated"], True)
        self.assertEqual(rows["doubao"]["calibrated_at"], "2026-12-30")
        self.assertEqual(rows["doubao"]["login"], "logged_in")
        self.assertIs(rows["kimi"]["enabled"], False)
        self.assertIs(rows["kimi"]["fast"], False)
        self.assertEqual(rows["kimi"]["login"], "not_logged_in")
        self.assertEqual(rows["tongyi"]["login"], "unknown")
        self.assertIs(rows["tongyi"]["enabled"], True, "缺 default 字段的旧站仍按默认参与")
        self.assertEqual(res["defaults"], ["doubao", "tongyi"])
        for k in ("id", "name", "url", "enabled", "fast", "calibrated", "calibrated_at", "login"):
            self.assertIn(k, rows["doubao"], "GET /api/sites 行应含 %s" % k)

    def test_list_reads_sites_json_live(self):
        """改过 sites.json 后立刻生效：每次 GET 都重读文件，不缓存站点列表。"""
        first = workbench.api_sites_list()
        self.assertEqual([r["id"] for r in first["sites"]],
                         ["doubao", "kimi", "tongyi", "deepseek"])
        data = self._read()
        data["sites"].append({"id": "zhihu", "name": "知乎", "url": "https://www.zhihu.com/",
                              "calibrated": False, "calibrated_at": "", "fast": False, "default": False})
        self.sites_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        by_id = {r["id"]: r for r in workbench.api_sites_list()["sites"]}
        self.assertIn("zhihu", by_id, "GET /api/sites 应实时重读 sites.json，不缓存")
        self.assertIs(by_id["zhihu"]["calibrated"], False)
        self.assertIs(by_id["zhihu"]["enabled"], False)
        workbench.hive_caps.assert_called_with(refresh=True)

    def test_list_placeholder_is_not_default(self):
        """sites.json 里没有 deepseek 时给占位行（configured=False），但不算默认站点。"""
        res = workbench.api_sites_list()
        by_id = {r["id"]: r for r in res["sites"]}
        self.assertIn("deepseek", by_id)
        self.assertIs(by_id["deepseek"]["configured"], False)
        self.assertIs(by_id["deepseek"]["enabled"], False)
        self.assertIs(by_id["deepseek"]["calibrated"], False)
        self.assertEqual(by_id["deepseek"]["login"], "unknown")
        self.assertNotIn("deepseek", res["defaults"])


class TestSitesToggle(SitesAdminTestBase):
    def test_toggle_keeps_key_order_and_other_sites(self):
        """改 default 不重排 key、不碰其它站、不留临时文件。"""
        before = self._read()
        before_keys = list(before["sites"][1].keys())
        before_other = [s for s in before["sites"] if s["id"] != "kimi"]
        res = workbench.api_site_toggle({"id": "kimi", "enabled": True})
        self.assertTrue(res["ok"])
        self.assertEqual(res["id"], "kimi")
        self.assertTrue(res["enabled"])
        self.assertEqual(res["defaults"], ["doubao", "kimi", "tongyi"])
        after = self._read()
        self.assertEqual(list(after.keys()), ["_说明", "sites"])
        self.assertEqual(list(after["sites"][1].keys()), before_keys, "改 default 不应改变条目键序")
        self.assertIs(after["sites"][1]["default"], True)
        self.assertEqual([s for s in after["sites"] if s["id"] != "kimi"], before_other,
                         "其它站点内容不应被改动")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["sites.json"],
                         "原子写不应留下临时文件")

    def test_toggle_off_removes_from_defaults(self):
        res = workbench.api_site_toggle({"id": "doubao", "enabled": False})
        self.assertTrue(res["ok"])
        self.assertFalse(res["enabled"])
        self.assertEqual(res["defaults"], ["tongyi"])
        after = self._read()
        self.assertIs(after["sites"][0]["default"], False)

    def test_toggle_unknown_id_404_without_writing(self):
        before_bytes = self.sites_file.read_bytes()
        with self.assertRaises(workbench.WBError) as cm:
            workbench.api_site_toggle({"id": "nope", "enabled": True})
        self.assertEqual(cm.exception.status, 404)
        self.assertIn("站点不存在", cm.exception.message)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)

    def test_toggle_rejects_non_bool_and_empty_id(self):
        before_bytes = self.sites_file.read_bytes()
        for body in ({"id": "kimi", "enabled": "true"}, {"id": "kimi", "enabled": 1},
                     {"id": "kimi", "enabled": None}, {"id": "kimi"},
                     {"id": "", "enabled": True}, {"id": "  ", "enabled": False},
                     {"enabled": True}):
            with self.assertRaises(workbench.WBError) as cm:
                workbench.api_site_toggle(body)
            self.assertEqual(cm.exception.status, 400, body)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)

    def test_toggle_write_is_atomic_on_replace_failure(self):
        """os.replace 失败时原文件保持完整，临时文件被清理。"""
        before_bytes = self.sites_file.read_bytes()
        with mock.patch.object(workbench.os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                workbench.api_site_toggle({"id": "kimi", "enabled": True})
        self.assertEqual(self.sites_file.read_bytes(), before_bytes, "replace 失败时原文件应保持完整")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["sites.json"],
                         "失败后应清理临时文件")


class TestSitesRemove(SitesAdminTestBase):
    def test_remove_deletes_entry_and_keeps_others(self):
        before = self._read()
        res = workbench.api_site_remove({"id": "kimi"})
        self.assertTrue(res["ok"])
        self.assertTrue(res["removed"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["defaults"], ["doubao", "tongyi"])
        after = self._read()
        self.assertEqual([s["id"] for s in after["sites"]], ["doubao", "tongyi"])
        self.assertEqual(after["_说明"], before["_说明"])
        self.assertEqual(after["sites"][0], before["sites"][0])
        self.assertEqual([p.name for p in self.dir.iterdir()], ["sites.json"])

    def test_remove_unknown_id_404_without_writing(self):
        before_bytes = self.sites_file.read_bytes()
        with self.assertRaises(workbench.WBError) as cm:
            workbench.api_site_remove({"id": "nope"})
        self.assertEqual(cm.exception.status, 404)
        self.assertIn("站点不存在", cm.exception.message)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)

    def test_remove_last_site_rejected_400(self):
        workbench.api_site_remove({"id": "doubao"})
        workbench.api_site_remove({"id": "kimi"})
        self.assertEqual(self._raw_ids(), ["tongyi"])
        with self.assertRaises(workbench.WBError) as cm:
            workbench.api_site_remove({"id": "tongyi"})
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("至少保留 1 个站点", cm.exception.message)
        self.assertEqual(self._raw_ids(), ["tongyi"])

    def test_remove_requires_id(self):
        before_bytes = self.sites_file.read_bytes()
        for body in ({"id": ""}, {"id": "  "}, {}):
            with self.assertRaises(workbench.WBError) as cm:
                workbench.api_site_remove(body)
            self.assertEqual(cm.exception.status, 400, body)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)


class TestSitesAdd(SitesAdminTestBase):
    def test_add_creates_skeleton_with_safe_defaults(self):
        before = self._read()
        res = workbench.api_site_add({"id": " zhihu ", "name": " 知乎 ",
                                      "url": " https://www.zhihu.com/ "})
        self.assertTrue(res["ok"])
        self.assertTrue(res["added"])
        self.assertEqual(res["id"], "zhihu")
        self.assertIn("登录", res["message"])
        self.assertIn("校准", res["message"])
        self.assertIn("未校准", res["message"])
        self.assertFalse(res["site"]["enabled"])
        self.assertFalse(res["site"]["calibrated"])
        self.assertNotIn("zhihu", res["defaults"])
        after = self._read()
        self.assertEqual([s["id"] for s in after["sites"]], ["doubao", "kimi", "tongyi", "zhihu"])
        self.assertEqual(after["_说明"], before["_说明"])
        self.assertEqual(after["sites"][:3], before["sites"], "原有站点条目不应被改动")
        entry = after["sites"][3]
        self.assertEqual(list(entry.keys())[:3], ["id", "name", "url"])
        self.assertEqual(entry["id"], "zhihu")
        self.assertEqual(entry["name"], "知乎")
        self.assertEqual(entry["url"], "https://www.zhihu.com/")
        self.assertIs(entry["default"], False)
        self.assertIs(entry["fast"], False)
        self.assertIs(entry["calibrated"], False)
        self.assertEqual(entry["calibrated_at"], "")
        for k in ("input", "scope", "answer", "drop_sel", "captcha_sel"):
            self.assertEqual(entry[k], "", k)
        self.assertEqual(entry["clean_cut"], [])
        self.assertEqual(entry["send"], "enter")
        self.assertEqual(entry["stable"], 4.0)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["sites.json"])

    def test_add_then_enable_stays_uncalibrated(self):
        """新增站可以先开着（default=True），但 calibrated 仍为 False，列表里没有任何登录态。"""
        workbench.api_site_add(ADD_BODY)
        res = workbench.api_site_toggle({"id": "zhihu", "enabled": True})
        self.assertIn("zhihu", res["defaults"])
        rows = {r["id"]: r for r in workbench.api_sites_list()["sites"]}
        self.assertTrue(rows["zhihu"]["enabled"])
        self.assertIs(rows["zhihu"]["calibrated"], False)
        self.assertEqual(rows["zhihu"]["login"], "unknown")

    def test_add_duplicate_id_400(self):
        before_bytes = self.sites_file.read_bytes()
        with self.assertRaises(workbench.WBError) as cm:
            workbench.api_site_add({"id": "kimi", "name": "Kimi 2", "url": "https://www.kimi.com/"})
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("已存在", cm.exception.message)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)

    def test_add_bad_url_400(self):
        before_bytes = self.sites_file.read_bytes()
        for url in ("ftp://x.example/", "www.zhihu.com", "zhihu.com",
                    "javascript:alert(1)", "https://", "http://", "", "   "):
            with self.assertRaises(workbench.WBError) as cm:
                workbench.api_site_add({"id": "zhihu", "name": "知乎", "url": url})
            self.assertEqual(cm.exception.status, 400, url)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)

    def test_add_empty_or_non_string_fields_400(self):
        before_bytes = self.sites_file.read_bytes()
        for body in (
            {"id": "", "name": "知乎", "url": "https://www.zhihu.com/"},
            {"id": "zhihu", "name": "  ", "url": "https://www.zhihu.com/"},
            {"id": "zhihu", "name": "知乎", "url": ""},
            {"id": None, "name": "知乎", "url": "https://www.zhihu.com/"},
            {"id": 123, "name": "知乎", "url": "https://www.zhihu.com/"},
            {"id": "zhihu", "name": 123, "url": "https://www.zhihu.com/"},
            {"id": "zhihu", "name": "知乎"},
        ):
            with self.assertRaises(workbench.WBError) as cm:
                workbench.api_site_add(body)
            self.assertEqual(cm.exception.status, 400, body)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)

    def test_add_invalid_id_400(self):
        before_bytes = self.sites_file.read_bytes()
        for sid in ("a b", "../x", "<script>", "x" * 33, "知乎", "-x", "a/b"):
            with self.assertRaises(workbench.WBError) as cm:
                workbench.api_site_add({"id": sid, "name": "知乎", "url": "https://www.zhihu.com/"})
            self.assertEqual(cm.exception.status, 400, sid)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)

    def test_add_creates_file_when_missing(self):
        self.sites_file.unlink()
        ids = [r["id"] for r in workbench.api_sites_list()["sites"]]
        self.assertEqual(ids, ["doubao", "yuanbao", "kimi", "tongyi", "deepseek"])
        res = workbench.api_site_add(ADD_BODY)
        self.assertTrue(res["ok"])
        self.assertEqual(self._raw_ids(), ["zhihu"])

    def test_corrupt_sites_json_refuses_write(self):
        """手改坏了的 sites.json 不会被管理接口覆盖：列表照常回退，写操作 500 且字节不变。"""
        self.sites_file.write_text("{ not json", encoding="utf-8")
        before_bytes = self.sites_file.read_bytes()
        res = workbench.api_sites_list()
        self.assertTrue(res["ok"])
        self.assertTrue(res["sites"])
        with self.assertRaises(workbench.WBError) as cm:
            workbench.api_site_add(ADD_BODY)
        self.assertEqual(cm.exception.status, 500)
        self.assertIn("sites.json", cm.exception.message)
        self.assertEqual(self.sites_file.read_bytes(), before_bytes, "读不出来的 sites.json 不应被覆盖")
        with self.assertRaises(workbench.WBError):
            workbench.api_site_toggle({"id": "kimi", "enabled": True})
        self.assertEqual(self.sites_file.read_bytes(), before_bytes)


class TestSitesAdminRoutes(SitesAdminTestBase):
    """路由与 UI 接线：离线模拟 Handler（不 bind 端口、不走 socket），只验证分发到正确接口。"""

    def _handler(self, path, body=None):
        h = object.__new__(workbench.Handler)
        h.path = path
        sent = []
        h._json = lambda obj, status=200: sent.append(("json", status, obj))
        h._err = lambda msg, status=400, **kw: sent.append(("err", status, msg))
        h._body_json = lambda: dict(body or {})
        return h, sent

    def test_routes_wired_without_http_server(self):
        h, sent = self._handler("/api/sites")
        h.do_GET()
        self.assertEqual(sent[0][0], "json")
        self.assertEqual(sent[0][1], 200)
        self.assertTrue(sent[0][2]["ok"])

        h, sent = self._handler("/api/sites/toggle", {"id": "kimi", "enabled": True})
        h.do_POST()
        self.assertEqual(sent[0][0], "json")
        self.assertTrue(sent[0][2]["enabled"])

        h, sent = self._handler("/api/sites/add", ADD_BODY)
        h.do_POST()
        self.assertEqual(sent[0][0], "json")
        self.assertTrue(sent[0][2]["added"])

        h, sent = self._handler("/api/sites/remove", {"id": "kimi"})
        h.do_POST()
        self.assertEqual(sent[0][0], "json")
        self.assertTrue(sent[0][2]["removed"])

        h, sent = self._handler("/api/sites/remove", {"id": "nope"})
        h.do_POST()
        self.assertEqual(sent[0][0], "err")
        self.assertEqual(sent[0][1], 404)
        self.assertIn("站点不存在", sent[0][2])

    def test_ui_has_sites_admin_panel(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for needle, why in [
            ('data-action="open-sites"', "顶栏应有打开站点管理的按钮"),
            ('id="sitesModal"', "应有站点管理弹窗"),
            ('id="sitesAdminList"', "站列表容器"),
            ('id="siteAddForm"', "新增站点表单"),
            ('id="newSiteId"', "id 输入框"),
            ('id="newSiteName"', "名称输入框"),
            ('id="newSiteUrl"', "网址输入框"),
            ("/api/sites/toggle", "开关应 POST toggle"),
            ("/api/sites/remove", "删除应 POST remove"),
            ("/api/sites/add", "添加应 POST add"),
            ("function renderSitesAdmin", "站列表渲染函数"),
            ("window.confirm(", "删除前先 confirm"),
            ("未校准", "未校准站要显示「未校准」标记"),
            ("新增站需在浏览器登录并校准后才能用", "要告知新增站需登录并校准"),
            ('data-site-toggle="', "开关用 data-site-toggle 绑定 change"),
            ('data-action="site-remove"', "删除按钮"),
        ]:
            self.assertIn(needle, html, why)
        js = html[html.index("async function loadSitesAdmin"):html.index("function renderSitesAdmin")]
        self.assertIn("/api/sites", js, "loadSitesAdmin 应拉取 /api/sites")
        self.assertIn("sitesAdmin", js, "列表数据应存进 state.sitesAdmin")


class TestConvergeNonBlocking(ConvergeTestBase):
    def test_api_converge_returns_before_child_exits(self):
        """卡顿核查：/api/converge 只 spawn 子进程后立即返回（state=running），不等子进程结束。"""
        resp, calls = self._spawn({"question": "为什么天空是蓝的？"})
        self.assertEqual(len(calls), 1)
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["state"], "running")
        self.assertTrue(resp["id"])
        active = workbench._ACTIVE
        self.assertIsNotNone(active, "spawn 后应登记为当前运行中的一轮")
        self.assertIsNone(active["proc"].poll(), "子进程仍在运行；api_converge 应已返回")
        self.assertIs(workbench._active_alive(), active)


class TestConvergeIdResilience(ConvergeTestBase):
    """v2.4：兼容旧轮次——预期 id <ts>-converge 与实际目录 <ts+1>-converge 差一秒时仍能解析/报进度。"""

    def _active(self, base, actual):
        class _Proc:
            pid = 4321

            def poll(self):
                return None

        log_path = self.out / (base + "-converge.log")
        log_path.write_text("", encoding="utf-8")
        return {"run_id": base, "kind": "converge", "cmd": [], "proc": _Proc(),
                "out_dir": actual, "dir": actual, "log": log_path,
                "started": time.time(), "question": "爬泰山攻略", "sites": ["doubao"],
                "parent": None, "before": set(), "stopped": False,
                "returncode": None, "ended": None}

    def test_progress_resolves_across_second_converge_dir(self):
        actual = self.out / "20261230-193001-converge"
        actual.mkdir()
        (actual / "progress.json").write_text(json.dumps({
            "run_id": "20261230-193000", "state": "running", "question": "爬泰山攻略",
            "sites": ["doubao"],
            "results": [{"site": "doubao", "name": "豆包", "phase": "done",
                         "status": "", "elapsed": 1.0, "chars": 0}],
            "total_elapsed": None, "started_at": "2026-12-30 19:30:00", "mode": "converge"}),
            encoding="utf-8")
        workbench._ACTIVE = self._active("20261230-193000", actual)
        out = workbench._progress_payload("20261230-193000-converge")
        self.assertTrue(out["running"])
        self.assertEqual(out["state"], "running")
        self.assertEqual(out["dir"], actual.name)

    def test_resolve_dir_finds_converge_dir_with_shifted_second(self):
        actual = self.out / "20261230-193001-converge"
        actual.mkdir()
        self.assertEqual(workbench.resolve_dir("20261230-193000-converge"), actual)

    def test_new_run_id_avoids_existing_converge_dir(self):
        import datetime as _real_dt
        fixed = _real_dt.datetime(2026, 12, 30, 19, 30, 0)
        (self.out / "20261230-193000-converge").mkdir()
        with mock.patch.object(workbench._dt, "datetime") as fdt, \
             mock.patch.dict(workbench._ALIASES, {}, clear=True):
            fdt.now.return_value = fixed
            rid = workbench._new_run_id()
        self.assertEqual(rid, "20261230-193001")


class TestWuxiaThemeUi(WorkbenchTestBase):
    """v2.3 换肤回归：只动 CSS/class/图标/文案，不改 id、接口与交互逻辑。"""

    KEY_IDS = [
        "sidebar", "histSearch", "histList", "modeSeg", "judgeWrap", "judgeSelect",
        "skipCritWrap", "skipCritToggle", "fastToggle", "tplSelect", "srcToggle", "tagInput",
        "ta", "chips", "chipsRow", "askBtn", "stopBtn", "composer", "seats", "runBar",
        "runBarText", "runBarFill", "runBarTime", "venueSub", "venueTimer", "notice",
        "resultArea", "statusPill", "statusText", "sitesBtn", "sitesModal", "sitesAdminList",
        "siteAddForm", "newSiteId", "newSiteName", "newSiteUrl", "siteAddBtn", "toasts",
    ]

    def _html(self):
        return (ROOT / "ui" / "index.html").read_text(encoding="utf-8")

    def test_key_ids_preserved(self):
        """换肤回归：既有 DOM id 一个不能少、也不能重复（否则 getElementById / 事件绑定会挂）。"""
        html = self._html()
        for dom_id in self.KEY_IDS:
            self.assertEqual(html.count('id="%s"' % dom_id), 1, "关键 id 丢失或重复：%s" % dom_id)
        for marker in ["data-mode=\"converge\"", "data-action=\"open-sites\"", "data-action=\"ask\"",
                       "data-action=\"stop\"", "data-action=\"mode\"", "data-action=\"followup-quick\""]:
            self.assertIn(marker, html, "关键交互标记丢失：%s" % marker)

    def test_wuxia_theme_tokens_and_inline_art(self):
        """新皮肤：浅色国潮武侠（不用宣纸米黄）、朱砂/玄青/鎏金、楷体标题、纯内联毛笔 SVG 素材。"""
        html = self._html()
        for needle, why in [
            ('<meta name="color-scheme" content="light">', "应切到浅色 color-scheme"),
            ("--cinnabar", "应有朱砂红主强调 token"),
            ("--dai", "应有玄青（黛蓝）辅助 token"),
            ("--gold", "应有鎏金点缀 token"),
            ('"STKaiti"', "标题字体栈应含楷体 STKaiti"),
            ('"KaiTi"', "标题字体栈应含 KaiTi 兜底"),
            ('class="bg-art"', "页面应有浅色远山背景层"),
            ('class="hero-scene"', "hero 应有远山飞鹤插画层"),
            ('class="hero-seal"', "hero 应有朱砂印章"),
            ('class="side-art"', "侧栏应有竹影"),
            ('class="tb-seal"', "顶栏 brand 应为朱砂印"),
            ('id="i-brush"', "应有手绘毛笔图标"),
            ('id="i-sword"', "应有剑气/剑图标"),
            ('id="i-seal"', "应有朱砂印章图标"),
            ('id="i-crane"', "应有飞鹤图标"),
            ('id="i-bamboo"', "应有竹影图标"),
            ('id="i-scroll"', "应有卷轴图标"),
            ('id="i-mountain"', "应有远山图标"),
            ('id="i-ink"', "应有墨迹飞白图标"),
        ]:
            self.assertIn(needle, html, why)
        self.assertNotIn("#0f0e0c", html, "不应残留旧深色底 token")
        self.assertNotIn("rgba(245,185,66", html, "不应残留旧琥珀色内联样式")
        for beige in ["#f5f0e6", "#f7f2e7", "#f3ecd9", "#efe6d3", "#e8dcc3"]:
            self.assertNotIn(beige, html, "不应使用宣纸米黄底色：%s" % beige)
        self.assertNotIn("<script src=\"http", html, "前端不得引入外部 CDN/脚本")
        self.assertNotIn("<link rel=\"stylesheet\" href=\"http", html, "前端不得引入外部样式")
        self.assertNotIn("<img", html, "不应引入外部图片素材（插画全部内联 SVG）")
        self.assertNotRegex(html, "[\U0001F300-\U0001FAFF\u2600-\u27BF]", "不应使用 emoji")

    def test_wuxia_copy_and_functional_words(self):
        """江湖话术：模式/按钮/门派/快剑/再战改名到位；功能词保留原词不戏改。"""
        html = self._html()
        for needle, why in [
            (">请教</button>", "模式「提问」应改为「请教」"),
            (">再问</button>", "模式「追问」应改为「再问」"),
            (">华山论剑</button>", "模式「协同收敛」应改为「华山论剑」"),
            (">开坛论剑</span>", "主按钮「开启圆桌会谈」应改为「开坛论剑」"),
            (">快剑</span>", "「快问」应改为「快剑」"),
            ("快剑（快问）", "快剑 hover 说明应保留“快问”解释"),
            ("上阵门派", "「上场席位」应改为上阵门派"),
            ("江湖录", "「历史会谈」应改为「江湖录」"),
            ("再战失败门派", "「重试失败站」应改为「再战失败门派」"),
            ("各门派先答", "converge 按钮说明应改门派话术"),
            ("云AI江湖", "标题区副标题应有武侠味"),
        ]:
            self.assertIn(needle, html, why)
        for gone in ["开启圆桌会谈", "协同收敛", "历史会谈", "重试失败站", "快问模式下",
                     "圆桌席位", "历史提问", "追问这一轮", "上场席位"]:
            self.assertNotIn(gone, html, "旧话术不应残留在 UI 中：%s" % gone)
        for word in ["导出", "复制", "模板", "标签", "带来源", "速览", "原对话", "独立报告",
                     "重新提问", "未登录", "未校准", "验证码"]:
            self.assertIn(word, html, "功能词应保留原词：%s" % word)


class TestUpdateCheckApi(WorkbenchTestBase):
    """v2.5：/api/update-check 版本检查（走 cloudnest.py 子进程 + 缓存 + 路由）。"""

    def setUp(self):
        super().setUp()
        workbench._UPDATE_CACHE["at"] = 0.0
        workbench._UPDATE_CACHE["info"] = None

    @staticmethod
    def _res(rc, stdout):
        return mock.Mock(returncode=rc, stdout=stdout, stderr="")

    PAYLOAD = {"ok": True, "current": "2.5.0", "latest": "2.6.0", "has_update": True,
               "error": "", "repo": "https://github.com/yunyouwuhan-cmyk/cloudnest",
               "zip": "https://codeload.github.com/yunyouwuhan-cmyk/cloudnest/zip/refs/heads/main",
               "prompt": "升级指令：下载 ZIP 解压后跑 升级.ps1", "checked_at": "2026-12-30 20:00:00"}

    def test_uses_cloudnest_json_and_caches(self):
        with mock.patch.object(workbench.subprocess, "run",
                               return_value=self._res(0, json.dumps(self.PAYLOAD))) as m:
            first = workbench.api_update_check()
            second = workbench.api_update_check()
        self.assertEqual(m.call_count, 1, "第二次调用应命中缓存，不再跑子进程")
        self.assertTrue(first["ok"])
        self.assertTrue(first["has_update"])
        self.assertEqual(first["latest"], "2.6.0")
        self.assertEqual(first["prompt"], self.PAYLOAD["prompt"])
        self.assertEqual(second["cached"], True)
        self.assertEqual(second["latest"], "2.6.0")
        argv = m.call_args[0][0]
        self.assertIn("update-check", argv)
        self.assertIn("--json", argv)

    def test_force_bypasses_cache(self):
        payload = dict(self.PAYLOAD, has_update=False, latest="2.5.0")
        with mock.patch.object(workbench.subprocess, "run",
                               return_value=self._res(0, json.dumps(payload))) as m:
            workbench.api_update_check()
            workbench.api_update_check(force=True)
        self.assertEqual(m.call_count, 2)

    def test_old_engine_graceful(self):
        # 旧 cloudnest.py 不认识 update-check：stdout 为空 → 不抛异常，ok False 带说明
        with mock.patch.object(workbench.subprocess, "run", return_value=self._res(2, "")):
            info = workbench.api_update_check()
        self.assertFalse(info["ok"])
        self.assertIn("update-check", info["error"])

    def test_route_wired(self):
        h = object.__new__(workbench.Handler)
        h.path = "/api/update-check?force=1"
        sent = []
        h._json = lambda obj, status=200: sent.append(("json", status, obj))
        h._err = lambda msg, status=400, **kw: sent.append(("err", status, msg))
        with mock.patch.object(workbench.subprocess, "run",
                               return_value=self._res(0, json.dumps(self.PAYLOAD))):
            h.do_GET()
        self.assertEqual(sent[0][0], "json")
        self.assertEqual(sent[0][1], 200)
        self.assertTrue(sent[0][2]["has_update"])
        self.assertEqual(sent[0][2]["latest"], "2.6.0")


class TestUpdateUi(WorkbenchTestBase):
    """v2.5：工作台上的版本胶囊 + 更新提示条 + 升级指令复制。"""

    def _html(self):
        return (ROOT / "ui" / "index.html").read_text(encoding="utf-8")

    def test_update_ui_ids_and_wiring(self):
        html = self._html()
        for dom_id in ("versionPill", "versionText", "updateBar", "updateText", "updateCopy", "updateClose"):
            self.assertEqual(html.count('id="%s"' % dom_id), 1, "更新提示相关 id 应存在且唯一：%s" % dom_id)
        for needle, why in [
            ('data-action="check-update"', "版本胶囊应触发检查新版本"),
            ('data-action="copy-update-prompt"', "更新条应有复制升级指令按钮"),
            ('data-action="dismiss-update"', "更新条应有关闭按钮"),
            ("/api/update-check", "前端应调用 /api/update-check"),
            ("发现新版本", "更新提示文案应含「发现新版本」"),
            ("复制升级指令", "按钮文案应为「复制升级指令」"),
            (">v2.6.0<", "顶栏应显示当前版本 v2.6.0"),
            ("checkUpdate(false)", "boot 时应自动检查一次新版本"),
        ]:
            self.assertIn(needle, html, why)

    def test_version_constant(self):
        self.assertEqual(workbench.VERSION, "2.6.0")

    def test_disclaimer_in_footer(self):
        html = self._html()
        for needle, why in [
            ("非官方个人项目", "页脚应声明非官方个人项目"),
            ("与各AI平台无关联", "页脚应声明与各平台无关联"),
            ("仅限个人学习研究", "页脚应限定个人学习研究用途"),
            ("不绕过登录与验证码", "页脚应声明不绕过登录与验证码"),
        ]:
            self.assertIn(needle, html, why)



# ==========================================================================
# v2.6 手机端：访问口令 / 局域网地址 / 二维码 / 通知推送
# ==========================================================================

class TestMobileHelpers(WorkbenchTestBase):
    def test_resolve_auth_matrix(self):
        self.assertEqual(workbench.resolve_auth("127.0.0.1", ""), (False, ""))
        self.assertEqual(workbench.resolve_auth("localhost", ""), (False, ""))
        enabled, tok = workbench.resolve_auth("0.0.0.0", "")
        self.assertTrue(enabled)
        self.assertEqual(len(tok), 6)
        self.assertEqual(workbench.resolve_auth("0.0.0.0", "ABCD12"), (True, "ABCD12"))
        self.assertEqual(workbench.resolve_auth("127.0.0.1", "ABCD12"), (True, "ABCD12"))
        enabled2, tok2 = workbench.resolve_auth("192.168.1.7", "")
        self.assertTrue(enabled2)
        self.assertEqual(len(tok2), 6)

    def test_gen_access_token_shape(self):
        for _ in range(20):
            t = workbench.gen_access_token()
            self.assertEqual(len(t), 6)
            for ch in t:
                self.assertIn(ch, "ABCDEFGHJKLMNPQRSTUVWXYZ23456789", "口令字符集不应含 0/O/1/I")

    def test_compose_push_message_states(self):
        base = {"question": "为什么冬天白天比夏天短？", "dir": "out/20261230-120000",
                "results": [{"site": "doubao", "status": "ok", "answer": "a"}]}
        title, body = workbench.compose_push_message(dict(base, state="done", total_elapsed=42))
        self.assertIn("本轮完成", title)
        self.assertIn("1/1", body)
        self.assertIn("42s", body)
        self.assertIn("冬天白天", body)
        partial = dict(base, state="done", total_elapsed=42,
                       results=[{"site": "doubao", "status": "ok"}, {"site": "kimi", "status": "timeout"}])
        title, body = workbench.compose_push_message(partial)
        self.assertIn("部分完成", title)
        self.assertIn("1/2", body)
        failed = dict(base, state="done", results=[{"site": "doubao", "status": "error"}])
        title, _ = workbench.compose_push_message(failed)
        self.assertIn("全部失败", title)
        title, _ = workbench.compose_push_message({"state": "stopped", "question": "q", "results": []})
        self.assertIn("已停止", title)
        title, body = workbench.compose_push_message({"state": "error", "question": "q", "error": "炸了"})
        self.assertIn("未完成", title)
        self.assertIn("炸了", body)
        title, body = workbench.compose_push_message({"state": "done", "question": "q", "dir": "out/1-converge",
                                                     "results": [{"status": "ok"}]})
        self.assertIn("本轮完成", title)
        self.assertIn("华山论剑", body)

    def test_push_channels_from_config(self):
        self.assertEqual(workbench.push_channels({}), [])
        self.assertEqual(workbench.push_channels({"bark_key": "k"}), ["bark"])
        self.assertEqual(workbench.push_channels({"ntfy_topic": "t"}), ["ntfy"])
        self.assertEqual(workbench.push_channels({"webhook_url": "https://x"}), ["webhook"])
        self.assertEqual(workbench.push_channels({"bark_key": "k", "ntfy_topic": "t", "webhook_url": "u"}),
                         ["bark", "ntfy", "webhook"])

    def test_load_push_config_reads_file_and_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "push_config.json"
            p.write_text(json.dumps({"bark_key": "BK", "ntfy_topic": "tt", "webhook_headers": {"X-A": "1"}}),
                         encoding="utf-8")
            with mock.patch.object(workbench, "PUSH_CONFIG_FILE", p):
                cfg = workbench.load_push_config()
            self.assertEqual(cfg["bark_key"], "BK")
            self.assertEqual(cfg["ntfy_topic"], "tt")
            self.assertEqual(cfg["bark_server"], "https://api.day.app")
            self.assertEqual(cfg["webhook_headers"], {"X-A": "1"})
            with mock.patch.object(workbench, "PUSH_CONFIG_FILE", Path(td) / "nope.json"):
                empty = workbench.load_push_config()
            self.assertEqual(workbench.push_channels(empty), [])

    def test_send_push_dispatches_channels(self):
        calls = []

        def fake_http(url, data=None, headers=None, method="POST", timeout=8.0):
            calls.append((url, data, headers, method))
            return 200, "ok"

        cfg = {"bark_key": "BK", "bark_server": "https://api.day.app",
               "ntfy_topic": "my-topic", "ntfy_server": "https://ntfy.sh", "ntfy_token": "ntfy-token",
               "webhook_url": "https://hook.example/x", "webhook_headers": {"X-Token": "1"},
               "public_base_url": ""}
        with mock.patch.object(workbench, "_push_http", side_effect=fake_http):
            res = workbench.send_push("标题", "正文", "http://192.168.1.5:8765/?k=ABC#/run/x", cfg)
        self.assertEqual(len(res), 3)
        self.assertTrue(all(r["ok"] for r in res))
        # bark 走 GET，URL 里带 key / title / body / 跳转链接
        bark_url, bark_data, _, bark_method = calls[0]
        self.assertEqual(bark_method, "GET")
        self.assertIn("/BK/", bark_url)
        self.assertIn("group=cloudnest", bark_url)
        # ntfy 走 POST JSON + Bearer
        ntfy_url, ntfy_data, ntfy_h, ntfy_method = calls[1]
        self.assertEqual(ntfy_method, "POST")
        self.assertEqual(ntfy_h.get("Authorization"), "Bearer ntfy-token")
        payload = json.loads(ntfy_data.decode("utf-8"))
        self.assertEqual(payload["topic"], "my-topic")
        self.assertEqual(payload["title"], "标题")
        self.assertIn("click", payload)
        # webhook 走 POST 带自定义头
        wb_url, wb_data, wb_h, _ = calls[2]
        self.assertEqual(wb_h.get("X-Token"), "1")
        self.assertEqual(json.loads(wb_data.decode("utf-8"))["app"], "cloudnest")

    def test_send_push_only_filter(self):
        called = []
        with mock.patch.object(workbench, "_push_http", side_effect=lambda url, *a, **k: (called.append(url) or (200, "ok"))):
            workbench.send_push("t", "b", "", {"bark_key": "k", "ntfy_topic": "t"}, only=["ntfy"])
        self.assertEqual(len(called), 1)
        self.assertIn("ntfy", called[0])

    def test_api_push_test_no_channels(self):
        with mock.patch.object(workbench, "PUSH_CONFIG_FILE", Path(tempfile.gettempdir()) / "cn_nonexistent_push.json"):
            with self.assertRaises(workbench.WBError) as cm:
                workbench.api_push_test()
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("push_config.json", cm.exception.message)

    def test_api_connect_lan_urls_and_qr(self):
        old = (workbench.AUTH_ENABLED, workbench.AUTH_TOKEN, workbench.SERVER_PORT, workbench.HOST)
        try:
            workbench.AUTH_ENABLED, workbench.AUTH_TOKEN = True, "ABC123"
            workbench.SERVER_PORT, workbench.HOST = 8765, "0.0.0.0"
            with mock.patch.object(workbench, "get_lan_ips", return_value=["192.168.1.5"]):
                d = workbench.api_connect()
            self.assertTrue(d["ok"])
            self.assertEqual(d["urls"]["mobile"], ["http://192.168.1.5:8765/m?k=ABC123"])
            self.assertEqual(d["qr_target"], "http://192.168.1.5:8765/m?k=ABC123")
            self.assertIn("<svg", d["qr_svg"])
            self.assertEqual(d["token"], "ABC123")
            self.assertTrue(d["auth_enabled"])
            # 没有局域网 IP 且未开口令：不生成二维码
            workbench.AUTH_ENABLED, workbench.AUTH_TOKEN = False, ""
            with mock.patch.object(workbench, "get_lan_ips", return_value=[]):
                d2 = workbench.api_connect()
            self.assertIsNone(d2["qr_svg"])
            self.assertFalse(d2["auth_enabled"])
            self.assertTrue(any("局域网" in t for t in d2["tips"]))
            self.assertEqual(d2["urls"]["lan"], [])
        finally:
            workbench.AUTH_ENABLED, workbench.AUTH_TOKEN, workbench.SERVER_PORT, workbench.HOST = old

    def test_qr_svg_and_ascii(self):
        svg = workbench.make_qr_svg("http://192.168.1.5:8765/m?k=ABC123")
        self.assertTrue(svg and "<svg" in svg)
        ascii_qr = workbench.make_qr_ascii("http://192.168.1.5:8765/m?k=ABC123")
        self.assertIn("█", ascii_qr)


class TestMobileUi(WorkbenchTestBase):
    @classmethod
    def setUpClass(cls):
        cls.ui = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        cls.m = (ROOT / "ui" / "m.html").read_text(encoding="utf-8")
        cls.manifest = json.loads((ROOT / "ui" / "manifest.webmanifest").read_text(encoding="utf-8"))
        cls.sw = (ROOT / "ui" / "sw.js").read_text(encoding="utf-8")

    def test_index_has_mobile_entry(self):
        for s in ('rel="manifest"', 'id="connectBtn"', 'id="connectModal"', 'id="connectQr"',
                  'data-action="open-connect"', 'data-action="push-test"', "手机连接", "X-Auth-Token",
                  "v2.6.0", "serviceWorker"):
            self.assertIn(s, self.ui, "index.html 应包含手机端元素：%s" % s)

    def test_mobile_page_self_contained(self):
        self.assertIn("<!doctype html>", self.m.lower())
        for s in ("/api/sites", "/api/ask", "/api/progress", "快剑", "请教群侠", "再问一个"):
            self.assertIn(s, self.m, "m.html 应包含：%s" % s)
        for bad in ('<script src="http', "<script src='http", '<link rel="stylesheet" href="http',
                    '@import url(http'):
            self.assertNotIn(bad, self.m, "手机页不应依赖外部资源：%s" % bad)

    def test_manifest_and_sw(self):
        self.assertIn("云巢智协", self.manifest["name"])
        self.assertEqual(self.manifest["start_url"], "/")
        self.assertEqual(len(self.manifest["icons"]), 3)
        self.assertIn("cloudnest-shell", self.sw)
        self.assertIn("/m", self.sw)

    def test_icons_exist(self):
        for name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
            p = ROOT / "ui" / name
            self.assertTrue(p.is_file(), "缺少图标 %s" % name)
            self.assertTrue(p.read_bytes().startswith(b"\x89PNG"), "%s 应为 PNG" % name)


class TestMobileAuthRoutes(WorkbenchTestBase):
    """: 起真实 WorkbenchServer（绑定 127.0.0.1:0），验证口令中间件与手机端路由。"""

    def setUp(self):
        super().setUp()
        self._old = (workbench.AUTH_ENABLED, workbench.AUTH_TOKEN, workbench.SERVER_PORT,
                     workbench.HOST, workbench.OUT_DIR)
        self._tmp = tempfile.TemporaryDirectory()
        workbench.AUTH_ENABLED, workbench.AUTH_TOKEN = True, "TEST12"
        workbench.HOST = "127.0.0.1"
        workbench.OUT_DIR = Path(self._tmp.name)
        self.server = workbench.WorkbenchServer(("127.0.0.1", 0), workbench.Handler)
        self.port = self.server.server_address[1]
        workbench.SERVER_PORT = self.port
        self.thread = __import__("threading").Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        finally:
            self._tmp.cleanup()
            (workbench.AUTH_ENABLED, workbench.AUTH_TOKEN, workbench.SERVER_PORT,
             workbench.HOST, workbench.OUT_DIR) = self._old
        super().tearDown()

    def _req(self, path, token=None, cookie=None, method="GET", data=None):
        import urllib.error
        import urllib.request
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        req = urllib.request.Request(url, method=method)
        if token:
            req.add_header("X-Auth-Token", token)
        if cookie:
            req.add_header("Cookie", "cn_auth=" + cookie)
        if data is not None:
            req.data = json.dumps(data).encode("utf-8")
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def test_ping_exempt_and_api_protected(self):
        code, _, _ = self._req("/api/ping")
        self.assertEqual(code, 200)
        code, body, _ = self._req("/api/sites")
        self.assertEqual(code, 401)
        self.assertTrue(json.loads(body).get("need_auth"))
        code, _, _ = self._req("/api/sites", token="TEST12")
        self.assertEqual(code, 200)

    def test_root_401_and_token_cookie(self):
        code, body, _ = self._req("/")
        self.assertEqual(code, 401)
        self.assertIn("输入".encode("utf-8"), body)
        code, _, headers = self._req("/?k=TEST12")
        self.assertEqual(code, 200)
        self.assertIn("cn_auth=TEST12", headers.get("Set-Cookie", ""))
        code, _, _ = self._req("/?k=WRONG")
        self.assertEqual(code, 401)
        code, _, _ = self._req("/", cookie="TEST12")
        self.assertEqual(code, 200)

    def test_mobile_static_routes_public(self):
        code, body, _ = self._req("/m")
        self.assertEqual(code, 200)
        self.assertIn("手机快问".encode("utf-8"), body)
        code, _, headers = self._req("/manifest.webmanifest")
        self.assertEqual(code, 200)
        self.assertIn("manifest", headers.get("Content-Type", ""))
        code, body, _ = self._req("/sw.js")
        self.assertEqual(code, 200)
        self.assertIn(b"cloudnest-shell", body)
        code, body, _ = self._req("/icon-192.png")
        self.assertEqual(code, 200)
        self.assertTrue(body.startswith(b"\x89PNG"))

    def test_connect_requires_auth(self):
        code, _, _ = self._req("/api/connect")
        self.assertEqual(code, 401)
        code, body, _ = self._req("/api/connect", token="TEST12")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertTrue(d["ok"])
        self.assertEqual(d["port"], self.port)
        self.assertEqual(d["token"], "TEST12")
        self.assertEqual(d["urls"]["local"], "http://127.0.0.1:%d/?k=TEST12" % self.port)
        self.assertTrue(d["auth_enabled"])

    def test_push_test_route(self):
        with mock.patch.object(workbench, "PUSH_CONFIG_FILE", Path(self._tmp.name) / "none.json"):
            code, body, _ = self._req("/api/push/test", token="TEST12", method="POST", data={})
        self.assertEqual(code, 400)
        err = json.loads(body)
        self.assertFalse(err["ok"])
        self.assertIn("push_config", err["error"])
        code, _, _ = self._req("/api/push/test", method="POST", data={})
        self.assertEqual(code, 401)

    def test_ask_requires_auth_and_watcher_hook(self):
        code, _, _ = self._req("/api/ask", method="POST", data={"question": "x"})
        self.assertEqual(code, 401)
        with mock.patch.object(workbench, "start_push_watcher") as m:
            fake = {"ok": True, "run_id": "20261230-000000", "dir": "out/20261230-000000", "state": "running"}
            with mock.patch.object(workbench, "api_ask", return_value=fake):
                code, body, _ = self._req("/api/ask", token="TEST12", method="POST", data={"question": "x"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["run_id"], "20261230-000000")
        m.assert_called_once()
        self.assertEqual(m.call_args[0][0], "20261230-000000")

    def test_auth_disabled_keeps_old_behavior(self):
        workbench.AUTH_ENABLED, workbench.AUTH_TOKEN = False, ""
        code, _, _ = self._req("/api/sites")
        self.assertEqual(code, 200)
        code, _, _ = self._req("/")
        self.assertEqual(code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
