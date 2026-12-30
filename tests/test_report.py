# -*- coding: utf-8 -*-
"""report.py 的离线单测。

契约来源：SPEC v2 §4（report.py 接口）与 §3（result.json schema v2）。
全部离线：不 import cloudnest、不联网、不碰浏览器。渲染类测试只断言语义与安全性质，
不锁死具体版式，避免与实现细节耦合。
"""
import copy
import json
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import report
    IMPORT_ERROR = None
except Exception as exc:  # pragma: no cover - 交付时应可导入
    report = None
    IMPORT_ERROR = exc

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_result.json"
V1_OLD = ROOT / "out" / "20261230-155523" / "result.json"


def sample_v2():
    """重新读一份 v2 样例（深拷贝，避免测试间互相污染）。"""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def sample_v1():
    """最小的 v1 result.json：只有 time/question/results，没有 schema_version 等新字段。"""
    return {
        "time": "2026-12-30 15:55:23",
        "question": "1+1等于几？只回答数字。",
        "results": [
            {
                "site": "doubao",
                "name": "豆包",
                "status": "ok",
                "answer": "2",
                "error": "",
                "elapsed": 1.2,
                "url": "https://www.doubao.com/chat/v1-doubao",
            },
            {
                "site": "kimi",
                "name": "Kimi",
                "status": "ok",
                "answer": "2",
                "error": "",
                "elapsed": 1.3,
                "url": "https://www.kimi.com/chat/v1-kimi",
            },
        ],
    }


def result(site, name, answer, status="ok", **extra):
    """构造一条站级结果（用于 compute_insights 的受控输入）。"""
    r = {
        "site": site,
        "name": name,
        "status": status,
        "answer": answer,
        "error": "",
        "elapsed": 1.0,
        "chars": len(answer),
        "end_reason": "stable" if status == "ok" else "timeout",
        "truncated": False,
        "busy_at_end": False,
        "attempts": 1,
        "stages": {},
        "url": "",
        "conversation_url": "",
        "sources": [],
    }
    r.update(extra)
    return r


def _pick(mapping, site_id, name):
    """lengths/structure 的键可能是 site id 或站点名，两者都接受。"""
    if site_id in mapping:
        return mapping[site_id]
    if name in mapping:
        return mapping[name]
    raise AssertionError("findings 中找不到站点 %r/%r，实际键: %r" % (site_id, name, list(mapping)))


def _flag(struct_item, key):
    """结构标记键可能是 table 或 has_table，两者都接受。"""
    item = struct_item or {}
    for k in (key, "has_" + key):
        if k in item:
            return bool(item[k])
    raise AssertionError("结构标记中找不到 %r，实际键: %r" % (key, list(item)))


class ReportTestBase(unittest.TestCase):
    def setUp(self):
        if report is None:
            self.fail("report.py 尚未就绪或导入失败，无法运行契约测试: %r" % (IMPORT_ERROR,))
        self.tmp = tempfile.mkdtemp(prefix="hive_report_test_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    # -- 小工具 ---------------------------------------------------------
    def _run_dir(self, parent, name, data):
        """用 report.write_run 在 parent/name 下写一轮结果，返回目录。"""
        d = Path(parent) / name
        report.write_run(d, data)
        return d

    def _out_root(self):
        root = Path(self.tmp) / "out"
        root.mkdir(parents=True, exist_ok=True)
        return root


class TestConstants(ReportTestBase):
    def test_schema_version(self):
        self.assertEqual(report.SCHEMA_VERSION, 2)

    def test_status_label_all_nine(self):
        expected = {
            "ok": "✅ 完成",
            "incomplete": "⚠️ 未完成",
            "timeout": "⌛ 超时",
            "empty": "⚠️ 空回答",
            "not_logged_in": "⏳ 未登录",
            "nav_error": "🌐 导航失败",
            "ready_timeout": "⌛ 页面未就绪",
            "blocked": "🚫 需人工验证",
            "error": "❌ 出错",
        }
        for status, label in expected.items():
            self.assertIn(status, report.STATUS_LABEL, "STATUS_LABEL 缺少状态 %s" % status)
            self.assertEqual(report.STATUS_LABEL[status], label)


class TestSuccessCount(ReportTestBase):
    def test_fixture_only_ok_counts(self):
        data = sample_v2()
        ok, total = report.success_count(data)
        self.assertEqual((ok, total), (1, 4))  # 仅 doubao=ok；incomplete/timeout/blocked 都不算

    def test_returns_two_ints(self):
        ok, total = report.success_count(sample_v2())
        self.assertIsInstance(ok, int)
        self.assertIsInstance(total, int)

    def test_all_ok(self):
        data = {
            "schema_version": 2,
            "results": [
                result("a", "甲", "x"),
                result("b", "乙", "y"),
                result("c", "丙", "z"),
            ],
        }
        self.assertEqual(report.success_count(data), (3, 3))

    def test_empty_results(self):
        self.assertEqual(report.success_count({"results": []}), (0, 0))

    def test_v1_compat(self):
        ok, total = report.success_count(sample_v1())
        self.assertEqual((ok, total), (2, 2))

    def test_incomplete_and_others_not_ok(self):
        data = {
            "results": [
                result("a", "甲", "x", status="ok"),
                result("b", "乙", "y", status="incomplete", truncated=True),
                result("c", "丙", "", status="empty"),
                result("d", "丁", "", status="blocked"),
                result("e", "戊", "", status="not_logged_in"),
                result("f", "己", "", status="nav_error"),
                result("g", "庚", "", status="ready_timeout"),
                result("h", "辛", "", status="error"),
                result("i", "壬", "", status="timeout"),
            ]
        }
        self.assertEqual(report.success_count(data), (1, 9))


class TestComputeInsights(ReportTestBase):
    def _matrix_results(self):
        same = "云巢智协是一个把同一问题同时发给多个网页版AI并汇总回答的小工具。"
        diff = "今天天气晴朗，适合到操场上散步和打太极拳。"
        return [
            result("doubao", "豆包", same),
            result("kimi", "Kimi", same),
            result("yuanbao", "腾讯元宝", ""),
            result("tongyi", "通义千问", diff),
        ]

    def test_shape(self):
        ins = report.compute_insights(self._matrix_results())
        for key in ("lengths", "structure", "similarity", "pairs"):
            self.assertIn(key, ins, "compute_insights 缺少 %s" % key)

    def test_lengths(self):
        rs = self._matrix_results()
        ins = report.compute_insights(rs)
        for r in rs:
            self.assertEqual(
                _pick(ins["lengths"], r["site"], r["name"]),
                len(r["answer"]),
                "站点 %s 字数不符" % r["name"],
            )

    def test_structure_detection(self):
        rs = [
            result("s1", "表站", "对比如下：\n\n| 项 | 值 |\n|---|---|\n| a | 1 |\n"),
            result("s2", "码站", "示例：\n\n```python\nprint('hi')\n```\n"),
            result("s3", "列站", "要点：\n\n- 第一条\n- 第二条\n"),
            result("s4", "白站", "这是一段普通文字，没有任何特殊结构。"),
        ]
        st = report.compute_insights(rs)["structure"]
        s1 = _pick(st, "s1", "表站")
        self.assertTrue(_flag(s1, "table"), "含管道表的回答应识别 table=True: %r" % (s1,))
        self.assertFalse(_flag(s1, "code"))
        self.assertFalse(_flag(s1, "list"))

        s2 = _pick(st, "s2", "码站")
        self.assertTrue(_flag(s2, "code"), "含围栏代码的回答应识别 code=True: %r" % (s2,))
        self.assertFalse(_flag(s2, "table"))
        self.assertFalse(_flag(s2, "list"))

        s3 = _pick(st, "s3", "列站")
        self.assertTrue(_flag(s3, "list"), "含列表的回答应识别 list=True: %r" % (s3,))
        self.assertFalse(_flag(s3, "table"))
        self.assertFalse(_flag(s3, "code"))

        s4 = _pick(st, "s4", "白站")
        self.assertFalse(_flag(s4, "table"))
        self.assertFalse(_flag(s4, "code"))
        self.assertFalse(_flag(s4, "list"))

    def test_similarity_matrix_rules(self):
        rs = self._matrix_results()
        ins = report.compute_insights(rs)
        sim = ins["similarity"]
        self.assertEqual(len(sim), 4)
        for row in sim:
            self.assertEqual(len(row), 4)
        # 相同非空文本相似度 = 1
        self.assertAlmostEqual(sim[0][1], 1.0, places=6)
        self.assertAlmostEqual(sim[1][0], 1.0, places=6)
        self.assertAlmostEqual(sim[0][0], 1.0, places=6)
        # 空文本 = 0（对任何文本，含自身）
        for i in range(4):
            self.assertAlmostEqual(sim[2][i], 0.0, places=6, msg="空文本相似度应为 0（行 2 列 %d）" % i)
            self.assertAlmostEqual(sim[i][2], 0.0, places=6, msg="空文本相似度应为 0（行 %d 列 2）" % i)
        # 对称、范围 [0,1]
        for i in range(4):
            for j in range(4):
                self.assertAlmostEqual(sim[i][j], sim[j][i], places=6)
                self.assertGreaterEqual(sim[i][j], 0.0)
                self.assertLessEqual(sim[i][j], 1.0 + 1e-9)
        # 不同文本：0 <= sim < 1
        self.assertLess(sim[0][3], 1.0)
        self.assertGreaterEqual(sim[0][3], 0.0)

    def test_pairs(self):
        rs = self._matrix_results()
        ins = report.compute_insights(rs)
        pairs = ins["pairs"]
        self.assertEqual(len(pairs), 6, "4 站两两组合应为 6 对")
        by_key = {}
        for p in pairs:
            self.assertEqual(len(p), 3, "pairs 每项应为 (name1, name2, score): %r" % (p,))
            n1, n2, score = p
            by_key[frozenset((n1, n2))] = float(score)
        self.assertAlmostEqual(by_key[frozenset(("豆包", "Kimi"))], 1.0, places=6)
        # 空文本那站与任何站的相似度 = 0
        for other in ("豆包", "Kimi", "通义千问"):
            self.assertAlmostEqual(by_key[frozenset(("腾讯元宝", other))], 0.0, places=6)

    def test_fixture_insights(self):
        data = sample_v2()
        ins = report.compute_insights(data["results"])
        self.assertEqual(_pick(ins["lengths"], "doubao", "豆包"), 465)
        self.assertEqual(_pick(ins["lengths"], "kimi", "Kimi"), 0)
        st = _pick(ins["structure"], "doubao", "豆包")
        self.assertTrue(_flag(st, "table"))
        self.assertTrue(_flag(st, "code"))
        self.assertTrue(_flag(st, "list"))
        sim = ins["similarity"]
        self.assertEqual(len(sim), 4)
        # kimi/tongyi 无正文 -> 它们所在行列全 0
        for k in (2, 3):
            for i in range(4):
                self.assertAlmostEqual(sim[k][i], 0.0, places=6)
                self.assertAlmostEqual(sim[i][k], 0.0, places=6)

    def test_empty_results_ok(self):
        ins = report.compute_insights([])
        self.assertEqual(ins["lengths"], {})
        self.assertEqual(ins["similarity"], [])
        self.assertEqual(ins["pairs"], [])


class TestDemoteHeadings(ReportTestBase):
    def test_demote_outside_fence_only(self):
        text = (
            "# 一级标题\n"
            "## 二级标题\n"
            "### 三级标题\n"
            "#### 四级标题\n"
            "##### 五级标题\n"
            "###### 六级标题\n"
            "普通正文，中间有 # 号不受影响。\n"
            "\n"
            "```python\n"
            "# 代码里的注释不能被当成标题\n"
            "## 代码里的二级注释\n"
            "print('# 行内井号')\n"
            "```\n"
            "\n"
            "# 围栏之后的一级标题\n"
        )
        out = report.demote_headings(text)
        lines = out.splitlines()
        self.assertIn("#### 一级标题", lines)
        self.assertIn("#### 二级标题", lines)
        self.assertIn("#### 三级标题", lines)
        self.assertIn("#### 四级标题", lines)  # 已是 #### 不变
        self.assertIn("#### 五级标题", lines)
        self.assertIn("###### 六级标题", lines)  # 六级不动
        self.assertIn("普通正文，中间有 # 号不受影响。", lines)
        # 围栏内原样保留
        self.assertIn("# 代码里的注释不能被当成标题", lines)
        self.assertIn("## 代码里的二级注释", lines)
        self.assertIn("print('# 行内井号')", lines)
        # 围栏外中段标题降到 ####
        self.assertIn("#### 围栏之后的一级标题", lines)
        # 不能再出现原样的一级/二级标题（围栏外）
        self.assertNotIn("# 一级标题", lines)
        self.assertNotIn("## 二级标题", lines)
        # 代码围栏行仍是一对 ```
        self.assertEqual(sum(1 for ln in lines if ln.strip().startswith("```")), 2)

    def test_idempotent(self):
        text = "# 标题\n\n```\n# 注释\n```\n\n## 小标题\n"
        once = report.demote_headings(text)
        twice = report.demote_headings(once)
        self.assertEqual(once, twice)

    def test_plain_text_unchanged(self):
        text = "没有标题的普通段落。\n第二行。\n"
        self.assertEqual(report.demote_headings(text), text)

    def test_empty(self):
        self.assertEqual(report.demote_headings(""), "")


class TestRenderMd(ReportTestBase):
    def test_fixture_basic(self):
        data = sample_v2()
        md = report.render_md(data)
        self.assertIsInstance(md, str)
        self.assertGreater(len(md), 300)
        # 问题与站点名
        self.assertIn("云巢智协 v2 最值得优先做的 3 项优化是什么", md)
        for name in ("豆包", "腾讯元宝", "Kimi", "通义千问"):
            self.assertIn(name, md)
        # 状态表列（站点/状态/用时/字数/截断/重试/来源数）
        for col in ("站点", "状态", "用时", "字数", "截断", "重试", "来源数"):
            self.assertIn(col, md, "result.md 状态表缺少列：%s" % col)

    def test_status_labels(self):
        data = sample_v2()
        md = report.render_md(data)
        self.assertIn(report.STATUS_LABEL["ok"], md)
        self.assertIn(report.STATUS_LABEL["incomplete"], md)
        self.assertIn(report.STATUS_LABEL["timeout"], md)
        self.assertIn(report.STATUS_LABEL["blocked"], md)

    def test_station_sections_are_h2_and_answers_demoted(self):
        data = sample_v2()
        md = report.render_md(data)
        lines = md.splitlines()
        # 站点节固定 ##（如 "## 豆包" / "## 1. 豆包"）
        for name in ("豆包", "腾讯元宝", "Kimi", "通义千问"):
            self.assertTrue(
                any(ln.startswith("## ") and name in ln for ln in lines),
                "应有以 ## 开头的站点节：%s" % name,
            )
        # 回答里的 ##/### 标题降为 ####
        self.assertIn("#### 核心结论", lines)
        self.assertIn("#### 1. 优先事项", lines)
        self.assertIn("#### 回答要点", lines)
        self.assertNotIn("## 核心结论", lines)
        self.assertNotIn("### 1. 优先事项", lines)
        self.assertNotIn("## 回答要点", lines)

    def test_code_and_table_preserved(self):
        data = sample_v2()
        md = report.render_md(data)
        # 代码围栏与代码内容保留
        self.assertIn("```python", md)
        self.assertIn('return sum(1 for r in results if r.get("status") == "ok")', md)
        self.assertIn("def ok_count(results):", md)
        # 表格保留为管道表
        self.assertIn("| 维度 | v1 | v2 |", md)
        self.assertIn("|---|---|---|", md)
        self.assertIn("| 超时处理 | 直接丢弃 | 保留正文并标记 incomplete |", md)

    def test_sources_listed(self):
        data = sample_v2()
        md = report.render_md(data)
        self.assertIn("来源", md)
        for src in data["results"][0]["sources"] + data["results"][1]["sources"]:
            self.assertIn(src["title"], md, "来源标题缺失: %s" % src["title"])
            self.assertIn(src["href"], md, "来源链接缺失: %s" % src["href"])

    def test_truncated_annotation(self):
        data = sample_v2()
        md = report.render_md(data)
        self.assertIn("截断", md)
        # 被截断的元宝站需要明确标注（状态为 incomplete 且 truncated=true）
        yuanbao_block = md.split("腾讯元宝")[-1]
        self.assertIn("截断", yuanbao_block)
        # 未截断的豆包站不应被误标为已截断（在站内信息不明显断言，仅检查整体存在截断标注即可）

    def test_conversation_url_and_error(self):
        data = sample_v2()
        md = report.render_md(data)
        self.assertIn(data["results"][0]["conversation_url"], md)
        # 失败站的错误信息要给出（blocked 的提示）
        self.assertIn("人机验证", md)

    def test_v1_compat(self):
        md = report.render_md(sample_v1())
        self.assertIn("1+1等于几", md)
        self.assertIn("豆包", md)
        self.assertIn("Kimi", md)
        self.assertIn("2", md)

    def test_question_differs_from_raw_shows_both(self):
        data = sample_v2()
        md = report.render_md(data)
        self.assertIn(data["raw_question"], md)


class TestRenderHtml(ReportTestBase):
    def _assert_self_contained(self, html):
        # 无外链脚本 / 样式 / 图片 / iframe / CSS @import / url(http)
        self.assertNotRegex(html, r"<script[^>]+\bsrc\s*=")
        self.assertNotRegex(html, r"<link[^>]+\bhref\s*=\s*[\"']https?://")
        self.assertNotRegex(html, r"<img[^>]+\bsrc\s*=\s*[\"']https?://")
        self.assertNotRegex(html, r"<iframe\b")
        self.assertNotRegex(html, r"@import\s+(?:url\()?['\"]?https?://")
        self.assertNotRegex(html, r"url\(\s*['\"]?https?://")
        # 不得引用常见 CDN
        for cdn in ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com", "fonts.googleapis.com"):
            self.assertNotIn(cdn, html)

    def test_self_contained_and_content(self):
        data = sample_v2()
        html = report.render_html(data)
        self.assertIsInstance(html, str)
        self.assertGreater(len(html), 800)
        self.assertRegex(html.lstrip()[:60].lower(), r"^<!doctype html>")
        self._assert_self_contained(html)
        # 站点名与回答正文
        for name in ("豆包", "腾讯元宝", "Kimi", "通义千问"):
            self.assertIn(name, html)
        self.assertIn("云巢智协 v2 最值得优先做的 3 项优化是什么", html)
        self.assertIn("核心结论", html)
        self.assertIn("结果可信", html)
        # 状态信息
        self.assertIn(report.STATUS_LABEL["ok"], html)
        self.assertIn(report.STATUS_LABEL["blocked"], html)
        # 来源可点
        self.assertRegex(html, r"href=[\"']https://example\.com/cloudnest/spec[\"']")
        self.assertIn("云巢智协 v2 改造规格", html)
        # 内联样式/脚本：自包含页面应有 style，且允许内联 script（不能要求外链）
        self.assertIn("<style", html.lower())

    def test_escapes_script_injection(self):
        data = sample_v2()
        payload = (
            '正常正文。\n\n<script>alert("xss")</script>\n\n'
            '<img src=x onerror="alert(1)">\n\n'
            '<a href="javascript:alert(2)">点我</a>\n'
        )
        data["results"][0]["answer"] = payload
        # 来源标题里的 HTML 也要转义
        data["results"][0]["sources"].append(
            {"title": "<script>alert('src')</script>", "href": "https://example.com/ok"}
        )
        html = report.render_html(data)
        # 原始可执行标签不得出现（页面自己的 <script> 除外：payload 带 alert 特征）
        self.assertNotIn('<script>alert("xss")</script>', html)
        self.assertNotIn("<script>alert('src')</script>", html)
        self.assertNotIn('<img src=x onerror="alert(1)">', html)
        # 原始 <a href="javascript:..."> 不得成为可执行标签；转义成文本是允许的（安全）
        self.assertNotIn('<a href="javascript:alert(2)">', html)
        self.assertNotRegex(html, r"<a\b[^>]*href=[\"']\s*javascript:", "不得输出 javascript: 可执行链接")
        # 转义后的文本可见
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;img", html)
        self.assertIn("&lt;script&gt;alert(", html)
        # 不应因为来源/正文注入而出现额外的外链脚本
        self._assert_self_contained(html)

    def test_escapes_question_injection(self):
        data = sample_v2()
        data["question"] = '问题里有 <script>alert("q")</script> 和 <b>粗体</b>'
        html = report.render_html(data)
        self.assertNotIn('<script>alert("q")</script>', html)
        self.assertIn("&lt;script&gt;", html)

    def test_v1_compat(self):
        html = report.render_html(sample_v1())
        self.assertRegex(html.lstrip()[:60].lower(), r"^<!doctype html>")
        self._assert_self_contained(html)
        self.assertIn("1+1等于几", html)
        self.assertIn("豆包", html)
        self.assertIn("Kimi", html)


class TestWriteRun(ReportTestBase):
    def test_writes_three_files_and_returns_paths(self):
        data = sample_v2()
        out_dir = Path(self.tmp) / "run1"
        res = report.write_run(out_dir, data)
        for fn in ("result.json", "result.md", "result.html"):
            self.assertTrue((out_dir / fn).is_file(), "write_run 应写出 %s" % fn)
        # 返回值是 dict，且能对应到三件套
        self.assertIsInstance(res, dict)
        flat = " ".join(str(v) for v in res.values())
        for fn in ("result.json", "result.md", "result.html"):
            self.assertIn(fn, flat, "write_run 返回值中应包含 %s 路径: %r" % (fn, res))
            self.assertTrue(any(str(v).endswith(fn) and Path(v).is_file() for v in res.values()),
                            "write_run 返回的 %s 路径必须存在: %r" % (fn, res))
        # json 可解析且内容一致
        loaded = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded["question"], data["question"])
        self.assertEqual(len(loaded["results"]), 4)
        self.assertEqual(loaded["schema_version"], 2)
        # md / html 内容
        md = (out_dir / "result.md").read_text(encoding="utf-8")
        self.assertIn("豆包", md)
        html = (out_dir / "result.html").read_text(encoding="utf-8")
        self.assertRegex(html.lstrip()[:60].lower(), r"^<!doctype html>")
        self.assertIn("腾讯元宝", html)

    def test_idempotent(self):
        data = sample_v2()
        out_dir = Path(self.tmp) / "run2"
        report.write_run(out_dir, data)
        first = {fn: (out_dir / fn).read_bytes() for fn in ("result.json", "result.md", "result.html")}
        report.write_run(out_dir, data)
        second = {fn: (out_dir / fn).read_bytes() for fn in ("result.json", "result.md", "result.html")}
        self.assertEqual(first, second, "write_run 重复调用应幂等（同样输入产出同样文件）")

    def test_accepts_str_path(self):
        data = sample_v2()
        out_dir = str(Path(self.tmp) / "run3")
        report.write_run(out_dir, data)
        self.assertTrue((Path(out_dir) / "result.json").is_file())

    def test_creates_missing_parent_dirs(self):
        out_dir = Path(self.tmp) / "deep" / "nested" / "run4"
        report.write_run(out_dir, sample_v2())
        self.assertTrue((out_dir / "result.html").is_file())


class TestScanHistory(ReportTestBase):
    def _seed(self):
        root = self._out_root()
        # 旧一轮：2/2 成功
        old = sample_v1()
        old["time"] = "2026-12-30 16:00:00"
        old["question"] = "旧问题：1+1等于几？"
        self._run_dir(root, "20261230-160000", old)
        # 新一 轮：4 站里 2 ok（含 incomplete 不算成功）
        new = sample_v2()
        new["time"] = "2026-12-30 16:10:00"
        new["question"] = "新问题：云巢智协 v2 怎么改？"
        new["tag"] = "回归"
        new["total_elapsed"] = 120.7
        new["mode"] = "ask"
        # 4 站里 2 站 ok（doubao + yuanbao），kimi=timeout、tongyi=blocked -> ok=2 / total=4
        new["results"][0]["status"] = "ok"
        new["results"][1]["status"] = "ok"
        new["results"][1]["truncated"] = False
        new["results"][1]["end_reason"] = "stable"
        new["results"][2]["status"] = "timeout"
        self._run_dir(root, "20261230-161000", new)
        # 坏目录：空目录、坏 JSON、非目录文件
        (root / "20261230-160200").mkdir()
        bad = root / "20261230-160300"
        bad.mkdir()
        (bad / "result.json").write_text("{not valid json", encoding="utf-8")
        (root / "README.txt").write_text("hello", encoding="utf-8")
        (root / "board.html").write_text("<html></html>", encoding="utf-8")
        return root

    def test_scan_sort_and_skip_bad(self):
        root = self._seed()
        rows = report.scan_history(root)
        self.assertIsInstance(rows, list)
        names = [r["name"] for r in rows]
        self.assertEqual(names, ["20261230-161000", "20261230-160000"],
                         "应跳过坏目录，且按时间倒序（新→旧）")
        required = {"dir", "name", "time", "question", "tag", "ok", "total", "mode", "total_elapsed"}
        for r in rows:
            self.assertTrue(required.issubset(set(r.keys())),
                            "scan_history 行缺字段: %r" % (required - set(r.keys())))
        newest = rows[0]
        self.assertEqual(newest["question"], "新问题：云巢智协 v2 怎么改？")
        self.assertEqual(newest["tag"], "回归")
        self.assertEqual(newest["ok"], 2)
        self.assertEqual(newest["total"], 4)
        self.assertEqual(newest["mode"], "ask")
        self.assertAlmostEqual(float(newest["total_elapsed"]), 120.7, places=1)
        self.assertEqual(Path(newest["dir"]).name, "20261230-161000")
        oldest = rows[1]
        self.assertEqual(oldest["ok"], 2)
        self.assertEqual(oldest["total"], 2)
        self.assertEqual(oldest["question"], "旧问题：1+1等于几？")

    def test_scan_empty_dir(self):
        root = self._out_root()
        self.assertEqual(report.scan_history(root), [])

    def test_render_history(self):
        root = self._seed()
        rows = report.scan_history(root)
        text = report.render_history(rows)
        self.assertIsInstance(text, str)
        self.assertIn("新问题：云巢智协 v2 怎么改？", text)
        self.assertIn("旧问题：1+1等于几？", text)
        # 空列表也应能渲染不报错
        empty = report.render_history([])
        self.assertIsInstance(empty, str)

    def test_render_board(self):
        root = self._seed()
        out = report.render_board(root)
        self.assertIsInstance(out, Path)
        self.assertTrue(out.is_file(), "render_board 应写出 board.html: %r" % (out,))
        self.assertEqual(out.name, "board.html")
        html = out.read_text(encoding="utf-8")
        self.assertRegex(html.lstrip()[:60].lower(), r"^<!doctype html>")
        self.assertIn("新问题：云巢智协 v2 怎么改？", html)
        self.assertIn("旧问题：1+1等于几？", html)
        self.assertIn("回归", html)
        # 自包含：不引外链脚本/样式
        self.assertNotRegex(html, r"<script[^>]+\bsrc\s*=")
        self.assertNotRegex(html, r"<link[^>]+\bhref\s*=\s*[\"']https?://")
        for cdn in ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com"):
            self.assertNotIn(cdn, html)


class TestExportRun(ReportTestBase):
    def _prepared(self):
        run_dir = Path(self.tmp) / "out" / "20261230-161000"
        report.write_run(run_dir, sample_v2())
        return run_dir

    def test_export_html(self):
        run_dir = self._prepared()
        p = report.export_run(run_dir, "html")
        self.assertIsInstance(p, Path)
        self.assertTrue(p.is_file(), "export html 应生成文件: %r" % (p,))
        html = p.read_text(encoding="utf-8")
        self.assertRegex(html.lstrip()[:60].lower(), r"^<!doctype html>")
        self.assertIn("豆包", html)
        self.assertTrue((run_dir / "result.json").is_file(), "导出不应破坏原 run 目录")

    def test_export_md(self):
        run_dir = self._prepared()
        p = report.export_run(run_dir, "md")
        self.assertTrue(Path(p).is_file(), "export md 应生成文件: %r" % (p,))
        md = Path(p).read_text(encoding="utf-8")
        self.assertIn("豆包", md)
        self.assertIn("云巢智协 v2 最值得优先做的 3 项优化是什么", md)

    def test_export_default_is_html(self):
        run_dir = self._prepared()
        p = report.export_run(run_dir)
        self.assertTrue(Path(p).is_file())
        txt = Path(p).read_text(encoding="utf-8")
        self.assertRegex(txt.lstrip()[:60].lower(), r"^<!doctype html>")

    def test_export_zip(self):
        run_dir = self._prepared()
        p = report.export_run(run_dir, "zip")
        self.assertIsInstance(p, Path)
        self.assertTrue(p.is_file(), "export zip 应生成文件: %r" % (p,))
        self.assertTrue(zipfile.is_zipfile(p), "export zip 产物应为合法 zip")
        with zipfile.ZipFile(p) as zf:
            self.assertIsNone(zf.testzip(), "zip 内文件 CRC 校验应通过")
            names = zf.namelist()
        self.assertTrue(names, "zip 不应为空")
        self.assertTrue(any(n.endswith("result.json") for n in names), "zip 应包含 result.json: %r" % names)
        self.assertTrue(any(n.endswith(("result.html", ".html")) for n in names), "zip 应包含 html: %r" % names)

    def test_export_accepts_str_dir(self):
        run_dir = str(self._prepared())
        p = report.export_run(run_dir, "html")
        self.assertTrue(Path(p).is_file())


class TestV1OldResult(ReportTestBase):
    @unittest.skipUnless(V1_OLD.is_file(), "旧 v1 result.json 不存在（%s），跳过" % V1_OLD)
    def test_old_run_renders_and_exports(self):
        data = json.loads(V1_OLD.read_text(encoding="utf-8"))
        self.assertNotIn("schema_version", data)  # 确认确实是 v1 旧格式
        ok, total = report.success_count(data)
        self.assertEqual(total, len(data["results"]))
        self.assertEqual(ok, total)
        md = report.render_md(data)
        html = report.render_html(data)
        self.assertIn("云巢智协", md)
        self.assertIn("豆包", md)
        self.assertIn("Kimi", md)
        self.assertRegex(html.lstrip()[:60].lower(), r"^<!doctype html>")
        self.assertIn("豆包", html)
        # 复制到临时 run 目录后能走 write_run / export 全链路
        run_dir = Path(self.tmp) / "out" / "20261230-155523"
        run_dir.mkdir(parents=True)
        (run_dir / "result.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        rows = report.scan_history(run_dir.parent)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["total"], total)
        report.write_run(run_dir, data)
        for fn in ("result.json", "result.md", "result.html"):
            self.assertTrue((run_dir / fn).is_file())
        p = report.export_run(run_dir, "zip")
        self.assertTrue(zipfile.is_zipfile(p))


class TestV21AutoAdjudication(ReportTestBase):
    """v2.1 自动裁决：启发式评分 / 共识 / 分歧 / 综合对比 / converge 容错。

    说明：本类只断言“结构 + 关键语义”，全部标注「启发式」，不把评分/共识/分歧
    当作精确 NLP 结论；样本为受控构造，见各测试里的 _five_sites / _converge_data。
    """

    def _five_sites(self):
        """5 站样本：共享「可靠性高」「响应时间」与数字 12；「项/天/预算」互相分歧。"""
        texts = [
            "支持 3 项优化，采用深度学习方案，需要 5 天完成，预算 99 元。可靠性高。响应时间 12 秒。",
            "支持 4 项优化，采用深度学习方案，需要 7 天完成，预算 199 元。可靠性高。响应时间 12 秒。",
            "支持 2 项优化，采用深度学习方案，需要 5 天完成，预算 99 元。可靠性高。响应时间 12 秒。",
            "支持 3 项优化，采用深度学习方案，需要 7 天完成，预算 199 元。可靠性高。响应时间 12 秒。",
            "支持 3 项优化，采用深度学习方案，需要 5 天完成，预算 99 元。可靠性高。响应时间 12 秒。",
        ]
        ids = ["deepseek", "doubao", "tongyi", "kimi", "yuanbao"]
        names = ["DeepSeek", "豆包", "通义", "Kimi", "元宝"]
        return [result(s, n, t) for s, n, t in zip(ids, names, texts)]

    def _converge_data(self, final=True, critiques=True):
        """按 v2.1 converge 契约构造 result.json（final/critiques 不带 name，靠 site 映射）。"""
        data = {
            "schema": "converge-1",
            "mode": "converge",
            "question": "云巢智协 v2.1 应该先做哪三件事？",
            "tag": "v21",
            "created_at": "2026-12-30T18:00:00",
            "total_elapsed": 42.5,
            "phase1": {"mode": "ask", "results": self._five_sites()},
            "main_site": "deepseek",
            "judge": "tongyi",
            "skip_critique": False,
            "critiques": [],
        }
        if final:
            data["final"] = {
                "site": "deepseek",
                "status": "ok",
                "answer": "最终答案：支持 3 项优化，预算 99 元，可靠性高。",
                "end_reason": "stable",
                "degraded": False,
            }
        if critiques:
            data["critiques"] = [
                {"site": "doubao", "status": "ok", "answer": "评审：同意主站结论。", "error": ""},
                {"site": "kimi", "status": "failed", "answer": "", "error": "timeout"},
            ]
        return data

    # ---- score_answer：启发式评分 ----
    def test_score_answer_shape_and_heuristic_label(self):
        out = report.score_answer(result("a", "甲", "这是一段足够长的回答。" * 12))
        self.assertIsInstance(out, dict)
        self.assertTrue({"score", "reasons", "dimensions"} <= set(out))
        self.assertIsInstance(out["score"], int)
        self.assertTrue(0 <= out["score"] <= 100)
        self.assertIsInstance(out["reasons"], list)
        self.assertTrue(all(isinstance(x, str) for x in out["reasons"]))
        self.assertIsInstance(out["dimensions"], dict)
        self.assertTrue(any("启发式" in x for x in out["reasons"]), out["reasons"])

    def test_score_short_answer_penalized(self):
        out = report.score_answer(result("a", "甲", "短"))
        self.assertEqual(out["dimensions"]["length"]["points"], -20)
        self.assertEqual(out["score"], 50)  # 基准 50 - 20（短）+ 20（stable）
        self.assertTrue(any("字数" in x for x in out["reasons"]), out["reasons"])

    def test_score_long_answer_bonus(self):
        out = report.score_answer(result("a", "甲", "好" * 450))
        self.assertEqual(out["dimensions"]["length"]["points"], 10)
        self.assertEqual(out["score"], 80)  # 50 + 10 + 20（stable）

    def test_score_structure_points(self):
        r = result("a", "甲", "好" * 90, flags={"has_table": True, "has_code": True, "has_list": True})
        out = report.score_answer(r)
        self.assertEqual(out["dimensions"]["structure"]["points"], 13)  # 表格 5 + 代码 5 + 列表 3
        self.assertEqual(out["score"], 83)  # 50 + 13 + 20

    def test_score_end_reason_and_truncated(self):
        ok_out = report.score_answer(result("a", "甲", "好" * 90, end_reason="ok"))
        self.assertEqual(ok_out["dimensions"]["end_reason"]["points"], 20)
        bad = result("a", "甲", "好" * 90, status="timeout", end_reason="timeout", truncated=True)
        out = report.score_answer(bad)
        self.assertEqual(out["dimensions"]["end_reason"]["points"], 0)
        self.assertEqual(out["dimensions"]["truncated"]["points"], -30)
        self.assertEqual(out["score"], 20)  # 50 + 0 - 30

    def test_score_shared_numbers_similarity(self):
        r = result("a", "甲", "12 34 56 78")
        other = result("b", "乙", "12 34")
        out = report.score_answer(r, [r, other])
        sh = out["dimensions"]["shared_numbers"]
        self.assertEqual(sh["points"], 8)  # 4 个数字里共享 2 个 → round(15 * 0.5) = 8
        self.assertAlmostEqual(sh["ratio"], 0.5)
        # 5 站共享「12」：占比 1.0 → +15；短文本 50 - 20 + 20 + 15
        row_a = result("a", "甲", "共 12 项")
        others = [result("b", "乙", "共 12 项"), result("c", "丙", "共 12 项")]
        out2 = report.score_answer(row_a, others)
        self.assertEqual(out2["dimensions"]["shared_numbers"]["points"], 15)
        self.assertEqual(out2["score"], 65)
        # 没有其他站时共享分为 0
        solo = report.score_answer(result("a", "甲", "共 12 项"), [])
        self.assertEqual(solo["dimensions"]["shared_numbers"]["points"], 0)

    def test_score_clamped_to_100(self):
        r = result("a", "甲", "好" * 450 + " 12", flags={"has_table": True, "has_code": True, "has_list": True})
        other = result("b", "乙", "共 12 项")
        out = report.score_answer(r, [r, other])
        self.assertEqual(out["dimensions"]["total_raw"], 108)  # 50+10+13+20+15
        self.assertEqual(out["score"], 100)
        self.assertTrue(any("clamp" in x for x in out["reasons"]), out["reasons"])

    def test_score_floor_zero_for_bad_answer(self):
        bad = result("a", "甲", "短", status="timeout", end_reason="timeout", truncated=True)
        out = report.score_answer(bad)
        self.assertEqual(out["dimensions"]["total_raw"], 0)  # 50 - 20 - 30
        self.assertEqual(out["score"], 0)
        self.assertGreaterEqual(out["score"], 0)
        # 超长 + 失败但未截断仍不为负
        long_bad = result("a", "甲", "好" * 450, status="timeout", end_reason="timeout")
        self.assertGreaterEqual(report.score_answer(long_bad)["score"], 0)

    def test_score_answer_docstring_lists_rules(self):
        doc = report.score_answer.__doc__ or ""
        for token in ("80", "400", "has_table", "has_code", "has_list", "truncated", "共享数字串", "启发式"):
            self.assertIn(token, doc, "score_answer 的 docstring 应写明规则：缺 %r" % (token,))

    # ---- compute_insights：共识 / 分歧 / 评分 ----
    def test_insights_heuristic_keys_and_labels(self):
        ins = report.compute_insights(self._five_sites())
        for key in ("consensus", "divergences", "scores", "heuristic", "threshold", "note"):
            self.assertIn(key, ins)
        self.assertIs(ins["heuristic"], True)
        self.assertEqual(ins["threshold"], 3)  # 5 站 → 3/5
        self.assertIn("启发式", ins["note"])
        self.assertIn("NLP", ins["note"])
        for old in ("lengths", "structure", "similarity", "pairs"):
            self.assertIn(old, ins)

    def test_insights_consensus_keyword_and_number(self):
        ins = report.compute_insights(self._five_sites())
        kws = [c for c in ins["consensus"] if c["kind"] == "keyword"]
        self.assertTrue(any(c["point"] == "可靠性高" and len(c["sites"]) == 5 for c in kws), ins["consensus"])
        nums = [c for c in ins["consensus"] if c["kind"] == "number"]
        self.assertTrue(any(c["point"] == "12" for c in nums), nums)
        for c in ins["consensus"]:
            self.assertTrue({"point", "sites", "kind"} <= set(c))
            self.assertIsInstance(c["point"], str)
            self.assertIsInstance(c["sites"], list)

    def test_insights_consensus_requires_three_of_five(self):
        rows = [
            result("a", "甲", "大熊猫很可爱，每天吃竹子。"),
            result("b", "乙", "大熊猫很可爱，每天吃竹子。"),
            result("c", "丙", "小猫咪也调皮，喜欢晒太阳。"),
            result("d", "丁", "金鱼缸里游泳，安静又悠闲。"),
            result("e", "戊", "鹦鹉学人说话，热闹又聪明。"),
        ]
        ins = report.compute_insights(rows)
        self.assertFalse(any("大熊猫" in c["point"] for c in ins["consensus"]), ins["consensus"])
        # 2 站时阈值为 2：同一词出现在 2 站即记共识
        two = report.compute_insights(rows[:2])
        self.assertEqual(two["threshold"], 2)
        self.assertTrue(any(c["point"] == "大熊猫" for c in two["consensus"]), two["consensus"])

    def test_insights_divergence_by_unit(self):
        ins = report.compute_insights(self._five_sites())
        d = {x["point"]: x for x in ins["divergences"]}
        self.assertIn("数值·项", d)
        vals = d["数值·项"]["values"]
        self.assertGreaterEqual(len(vals), 2)
        for v in vals:
            self.assertTrue({"site", "text"} <= set(v))
            self.assertTrue(v["site"])
            self.assertTrue(v["text"])
        self.assertEqual({v["site"] for v in vals}, {"DeepSeek", "豆包", "通义", "Kimi", "元宝"})

    def test_insights_divergence_by_label(self):
        rows = [
            result("a", "甲", "预算 99 元，周期 3 个月。"),
            result("b", "乙", "预算 199 元，周期 3 个月。"),
            result("c", "丙", "预算 99 元，周期 3 个月。"),
        ]
        ins = report.compute_insights(rows)
        points = [x["point"] for x in ins["divergences"]]
        self.assertIn("预算", points)
        # 「周期 3 个月」三站一致，不应记分歧
        self.assertNotIn("周期", points)
        self.assertNotIn("数值·月", points)

    def test_insights_no_divergence_when_identical(self):
        rows = [result(s, n, "共 3 项，需要 5 天。") for s, n in
                [("a", "甲"), ("b", "乙"), ("c", "丙"), ("d", "丁")]]
        ins = report.compute_insights(rows)
        self.assertEqual(ins["divergences"], [])
        # 一致的数字 3 仍作为数字串共识出现
        self.assertTrue(any(c["kind"] == "number" and c["point"] == "3" for c in ins["consensus"]))

    def test_insights_scores_match_score_answer(self):
        rows = self._five_sites()
        ins = report.compute_insights(rows)
        self.assertEqual(len(ins["scores"]), 5)
        for item, r in zip(ins["scores"], rows):
            self.assertTrue({"site", "score", "chars", "has_table", "has_code", "end_reason"} <= set(item))
            self.assertEqual(item["score"], report.score_answer(r, rows)["score"])
            self.assertEqual(item["chars"], len(r["answer"]))
            self.assertEqual(item["end_reason"], "stable")
            self.assertIsInstance(item["has_table"], bool)
            self.assertIsInstance(item["has_code"], bool)

    def test_insights_scores_detect_structure(self):
        table_answer = "| 项 | 值 |\n|---|---|\n| a | 1 |\n\n```python\nprint(1)\n```\n\n- 列表项一\n- 列表项二\n"
        rows = [result("a", "甲", table_answer), result("b", "乙", "纯文本回答，没有表格与代码。")]
        ins = report.compute_insights(rows)
        s0 = ins["scores"][0]
        self.assertTrue(s0["has_table"])
        self.assertTrue(s0["has_code"])
        self.assertFalse(ins["scores"][1]["has_table"])
        self.assertFalse(ins["scores"][1]["has_code"])
        self.assertEqual(s0["chars"], len(table_answer))

    def test_insights_empty_and_single_site(self):
        empty = report.compute_insights([])
        self.assertEqual(empty["scores"], [])
        self.assertEqual(empty["consensus"], [])
        self.assertEqual(empty["divergences"], [])
        one = report.compute_insights([result("a", "甲", "只有一站 12 项。")])
        self.assertEqual(one["consensus"], [])
        self.assertEqual(one["divergences"], [])
        self.assertEqual(len(one["scores"]), 1)

    # ---- 综合对比：md / html 新节与首屏卡片 ----
    def test_md_compare_section_on_normal_results(self):
        data = {"time": "2026-12-30 18:00:00", "question": "普通结果", "results": self._five_sites()}
        md = report.render_md(data)
        for token in ("## 综合对比", "### 评分表（启发式）", "### 共识要点（启发式）", "### 分歧提示（启发式）",
                      "| 站 | 分数 | 字数 | 表格 | 代码 | 结束原因 |", "启发式", "可靠性高", "数值·项"):
            self.assertIn(token, md, "md 缺少 %r" % (token,))
        self.assertNotIn("最终答案（协同收敛", md)
        self.assertNotIn("## 评审意见", md)

    def test_html_compare_section_and_summary_cards(self):
        data = {"time": "2026-12-30 18:00:00", "question": "普通结果", "results": self._five_sites()}
        html = report.render_html(data)
        self.assertRegex(html.lstrip()[:60].lower(), r"^<!doctype html>")
        for token in ("03</span>综合对比", "评分表（启发式）", "共识要点（启发式）", "分歧提示（启发式）",
                      "平均分 · 启发式", "最高分 · ", "共识要点 · 启发式", "分歧提示 · 启发式", "可靠性高", "数值·项"):
            self.assertIn(token, html, "html 缺少 %r" % (token,))
        # 首屏汇总卡片在「01 各站状态」之前出现
        self.assertLess(html.index("平均分 · 启发式"), html.index("各站状态"))
        self.assertNotIn("最终答案（协同收敛）", html)
        self.assertNotIn("04</span>评审意见", html)

    def test_md_html_empty_consensus_and_divergence_notes(self):
        rows = [
            result("a", "甲", "第一站只谈天气与季节变化。"),
            result("b", "乙", "另一站专讲交通与城市规划。"),
        ]
        data = {"time": "2026-12-30 18:00:00", "question": "无共识无分歧", "results": rows}
        md = report.render_md(data)
        html = report.render_html(data)
        self.assertIn("未检测到跨站共识要点", md)
        self.assertIn("未检测到同单位/同标签数字冲突", md)
        self.assertIn("未检测到跨站共识要点", html)
        self.assertIn("未检测到同单位/同标签数字冲突", html)
        # 站点不足 2 个的提示
        one = {"time": "2026-12-30 18:00:00", "question": "单站", "results": rows[:1]}
        self.assertIn("站点不足 2 个", report.render_md(one))
        self.assertIn("站点不足 2 个", report.render_html(one))

    def test_html_escapes_compare_content(self):
        rows = [
            result("a", "甲", "预算 99 元 <script>alert(1)</script>，可靠性高。"),
            result("b", "乙", "预算 199 元，可靠性高。"),
            result("c", "丙", "预算 99 元，可靠性高。"),
        ]
        html = report.render_html({"time": "2026-12-30 18:00:00", "question": "转义", "results": rows})
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_normal_render_unchanged_without_converge(self):
        data = {"time": "2026-12-30 18:00:00", "question": "普通轮次", "results": self._five_sites()}
        md = report.render_md(data)
        html = report.render_html(data)
        self.assertIn("## 自动速览", md)
        self.assertIn("自动速览", html)
        self.assertIn("各站回答", html)
        self.assertNotIn("未记录 final 字段", md)
        self.assertNotIn("未记录 final 字段", html)

    # ---- converge 容错 ----
    def test_converge_render_md_html_contains_new_sections(self):
        data = self._converge_data()
        md = report.render_md(data)
        html = report.render_html(data)
        for token in ("## 最终答案（协同收敛）", "## 评审意见", "## 综合对比", "评分表（启发式）",
                      "最终答案：支持 3 项优化", "同意主站结论", "评审指定站：通义", "各站初答"):
            self.assertIn(token, md, "md 缺少 %r" % (token,))
        # phase1.results 的 insights 生效：共识/分歧只在初答里出现
        self.assertIn("响应时间", md)
        self.assertIn("数值·项", md)
        for token in ("最终答案（协同收敛）", "评审意见", "03</span>综合对比", "评分表（启发式）",
                      "各站初答（phase1）", "同意主站结论", "响应时间", "数值·项"):
            self.assertIn(token, html, "html 缺少 %r" % (token,))
        # 最终答案卡片在各站回答之前
        self.assertLess(html.index('id="final-answer"'), html.index('id="compare"'))

    def test_converge_without_final_or_critiques_tolerated(self):
        base = {"mode": "converge", "question": "只有 phase1", "phase1": {"results": self._five_sites()}}
        md = report.render_md(base)
        html = report.render_html(base)
        self.assertIn("未记录 final 字段", md)
        self.assertIn("未记录 final 字段", html)
        self.assertIn("（无评审记录）", md)
        self.assertNotIn("04</span>评审意见", html)
        self.assertIn("综合对比", md)
        self.assertIn("可靠性高", md)  # 仍能对 phase1.results 做 insights
        # 极限空数据也不崩
        for d in ({"mode": "converge"}, {"mode": "converge", "phase1": {"results": []}},
                  {"schema": "converge-1", "final": {"site": "x", "status": "failed"}}):
            self.assertIn("综合对比", report.render_md(d))
            self.assertIn("综合对比", report.render_html(d))

    def test_converge_write_run_preserves_phase1_and_final(self):
        data = self._converge_data()
        d = self._run_dir(self._out_root(), "20261230-180000", data)
        saved = json.loads((d / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["mode"], "converge")
        self.assertEqual(saved["schema"], "converge-1")
        self.assertEqual(len(saved["phase1"]["results"]), 5)
        self.assertEqual(saved["phase1"]["mode"], "ask")
        self.assertEqual(saved["final"]["answer"], data["final"]["answer"])
        self.assertEqual(saved["critiques"][1]["status"], "failed")
        self.assertEqual(saved["critiques"][1]["error"], "timeout")
        for r in saved["phase1"]["results"]:
            self.assertIn("chars", r)
            self.assertIn("flags", r)
        self.assertIn("综合对比", (d / "result.md").read_text(encoding="utf-8"))
        self.assertIn("最终答案（协同收敛）", (d / "result.html").read_text(encoding="utf-8"))

    def test_converge_phase1_underscore_keys_stripped(self):
        data = self._converge_data()
        data["_private"] = {"x": 1}
        data["phase1"]["results"][0]["_tmp"] = "internal"
        payload = report._prepare_payload(data)
        self.assertNotIn("_private", payload)
        r0 = payload["phase1"]["results"][0]
        self.assertNotIn("_tmp", r0)
        self.assertIn("chars", r0)
        self.assertIn("flags", r0)
        self.assertEqual(r0["answer"], data["phase1"]["results"][0]["answer"])
        self.assertEqual(r0["site"], "deepseek")
        # 不修改调用方传入的原始对象
        self.assertIn("_tmp", data["phase1"]["results"][0])

    def test_converge_default_mode_and_degraded_final(self):
        data = self._converge_data()
        del data["mode"]  # 没有 mode，但含 phase1.results → 仍识别为 converge
        data["final"] = {"site": "deepseek", "status": "failed", "answer": "降级后的主站初答。",
                         "end_reason": "timeout", "degraded": True}
        data["critiques"] = [{"site": "doubao", "status": "failed", "answer": "", "error": "boom"}]
        md = report.render_md(data)
        html = report.render_html(data)
        self.assertIn("最终答案（协同收敛）", md)
        self.assertIn("degraded（降级：沿用主站初答）", md)
        self.assertIn("end_reason=timeout", md)
        self.assertIn("错误：boom", md)
        self.assertIn("degraded", html)
        self.assertIn("错误：boom", html)
        self.assertIn("各站初答（phase1）", html)
        self.assertIn("降级后的主站初答。", html)

    def test_converge_skip_critique_and_judge(self):
        data = self._converge_data(critiques=False)
        data["skip_critique"] = True
        md = report.render_md(data)
        html = report.render_html(data)
        self.assertIn("评审指定站：通义", md)
        self.assertIn("跳过评审（--skip-critique）", md)
        self.assertIn("（已跳过评审）", md)
        self.assertIn("跳过（--skip-critique）", html)
        self.assertNotIn("04</span>评审意见", html)

    def test_scan_history_created_at_and_converge_mode(self):
        root = self._out_root()
        d = root / "19990101-000000"  # 目录名时间故意与 created_at 不同
        d.mkdir(parents=True)
        data = self._converge_data()
        (d / "result.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        rows = report.scan_history(root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mode"], "converge")
        self.assertEqual(rows[0]["time"], "2026-12-30 18:00:00")
        self.assertEqual(rows[0]["total"], 5)


_Q_OLYMPIC = "用一张表格列出2024年巴黎奥运会金牌榜前三名国家及金牌数，然后用一段Python代码计算斐波那契数列前10项。"
_OLYMPIC_TABLE = ("| 排名 | 国家 | 金牌数 |\n|---|---|---|\n"
                  "| 1 | 美国 | 40 |\n| 2 | 中国 | 40 |\n| 3 | 日本 | 20 |")
_OLYMPIC_ROWS = (
    ("doubao", "豆包",
     "2024 年巴黎奥运会金牌榜前三名如下：\n\n" + _OLYMPIC_TABLE +
     "\n\n```python\ndef fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n        print(a)\n"
     "        a, b = b, a + b\nfib(10)\n```\n运行输出：0, 1, 1, 2, 3, 5, 8, 13, 21, 34"),
    ("yuanbao", "元宝",
     "2024年巴黎奥运会金牌榜（前三名）：\n\n" + _OLYMPIC_TABLE +
     "\n\n注：美国与中国金牌数同为 40 枚，日本 20 枚。"),
    ("kimi", "Kimi",
     "排名\t国家\t金牌数\n\n" + _OLYMPIC_TABLE +
     "\n\n美国与中国同为 40 金，日本 20 金；下面用 Python 计算斐波那契数列前 10 项。\n\n"
     "```python\nprint([0, 1, 1, 2, 3, 5, 8, 13, 21, 34])\n```"),
    ("tongyi", "通义", "我会先理解你的目标，再选择合适的方式继续处理。"),
)


def olympic_data():
    """4 站真实问答样本（内联构造，不依赖 out/ 目录）。"""
    return {
        "schema": "ask-1",
        "mode": "ask",
        "question": _Q_OLYMPIC,
        "results": [result(s, n, t) for s, n, t in _OLYMPIC_ROWS],
    }


class TestV21InsightPrecision(unittest.TestCase):
    """验收审查修复：题干词/序号剔除、关键词整段、分歧按 (标签, 单位) 分组、时间单位规则。"""

    def test_question_words_excluded_from_consensus(self):
        q = ("请用一张表格列出2024年巴黎奥运会金牌榜前三名国家及金牌数，"
             "并说明地理信息系统的三个主要功能。")
        text = ("地理信息系统的主要功能：数据采集、空间分析、可视化。"
                "金牌数前三名：美国 40、中国 40、日本 20。")
        rows = [result(s, n, text) for s, n in (("a", "甲"), ("b", "乙"), ("c", "丙"), ("d", "丁"))]
        ins = report.compute_insights(rows, question=q)
        kws = [c["point"] for c in ins["consensus"] if c["kind"] == "keyword"]
        nums = [c["point"] for c in ins["consensus"] if c["kind"] == "number"]
        for bad in ("金牌数", "金牌", "巴黎奥运", "地理信息系统", "主要功能", "表格"):
            self.assertFalse(any(bad in w for w in kws), (bad, kws))
        for good in ("数据采集", "空间分析", "可视化"):
            self.assertIn(good, kws)
        self.assertNotIn("2024", nums)
        self.assertIn("40", nums)
        # 向后兼容：不传 question 时旧行为保留（题干词照常成为候选）
        kws_old = [c["point"] for c in report.compute_insights(rows)["consensus"]
                   if c["kind"] == "keyword"]
        self.assertIn("金牌数前", kws_old)
        self.assertIn("地理信息系统", kws_old)

    def test_two_char_question_word_excluded(self):
        # 2 字题干词（北京）借助 2-gram 过滤：候选“北京地区”不再入共识
        q = "北京有哪些主要景点？"
        rows = [result(s, n, "北京地区有故宫和长城。")
                for s, n in (("a", "甲"), ("b", "乙"), ("c", "丙"), ("d", "丁"))]
        kws = [c["point"] for c in report.compute_insights(rows, question=q)["consensus"]
               if c["kind"] == "keyword"]
        self.assertEqual(kws, [])
        kws_old = [c["point"] for c in report.compute_insights(rows)["consensus"]
                   if c["kind"] == "keyword"]
        self.assertIn("北京地区", kws_old)

    def test_rank_numbers_excluded_from_number_consensus(self):
        q = "列出前三名国家及金牌数"
        text = _OLYMPIC_TABLE + "\n\n美国 40 金，中国 40 金，日本 20 金。"
        rows = [result(s, n, text) for s, n in (("a", "甲"), ("b", "乙"), ("c", "丙"), ("d", "丁"))]
        nums = {c["point"] for c in report.compute_insights(rows, question=q)["consensus"]
                if c["kind"] == "number"}
        self.assertFalse(nums & {"1", "2", "3"}, nums)
        self.assertEqual(nums, {"40", "20"})
        # 行首编号（1.）/ 排名·第·序号 之后的 1/2/3 同样不算；事实量 12 仍计
        rows2 = [result(s, n, "1. 美国\n2. 中国\n3. 日本\n共 12 项。")
                 for s, n in (("a", "甲"), ("b", "乙"), ("c", "丙"), ("d", "丁"))]
        nums2 = {c["point"] for c in report.compute_insights(rows2)["consensus"]
                 if c["kind"] == "number"}
        self.assertFalse(nums2 & {"1", "2", "3"}, nums2)
        self.assertIn("12", nums2)
        rows3 = [result(s, n, "排名 1：美国；第 2 名：中国；序号 3：日本；共 12 项。")
                 for s, n in (("a", "甲"), ("b", "乙"), ("c", "丙"), ("d", "丁"))]
        nums3 = {c["point"] for c in report.compute_insights(rows3)["consensus"]
                 if c["kind"] == "number"}
        self.assertFalse(nums3 & {"1", "2", "3"}, nums3)
        self.assertIn("12", nums3)

    def test_year_pair_not_divergence_and_time_units_need_same_label(self):
        q = "用一张表格列出2024年巴黎奥运会金牌榜前三名国家及金牌数。"
        rows = [
            result("a", "甲", "巴黎奥运会于 2024 年举办。"),
            result("b", "乙", "相关规划预计 2035 年完成。"),
            result("c", "丙", "巴黎奥运会于 2024 年举办。"),
        ]
        for qq in (q, ""):
            divs = report.compute_insights(rows, question=qq)["divergences"]
            self.assertFalse(any("年" in d["point"] or "2024" in d["point"] or "2035" in d["point"]
                                 for d in divs), divs)
        # 同一 label 的时长不同仍报分歧
        same = [
            result("a", "甲", "耗时 5 天完成。"),
            result("b", "乙", "耗时 7 天完成。"),
            result("c", "丙", "耗时 5 天完成。"),
        ]
        pts = [d["point"] for d in report.compute_insights(same)["divergences"]]
        self.assertIn("耗时", pts)
        # 无标签的“需要 X 天”不报“数值·天”分歧，也不报任何时间分歧
        vague = [result(s, n, "需要 %d 天完成。" % v)
                 for s, n, v in (("a", "甲", 5), ("b", "乙", 7), ("c", "丙", 5))]
        pts2 = [d["point"] for d in report.compute_insights(vague)["divergences"]]
        self.assertNotIn("数值·天", pts2)
        self.assertFalse(any("天" in p or "年" in p for p in pts2), pts2)

    def test_divergence_grouped_by_label_and_unit(self):
        # “3 项成果” vs “5 项任务”：清单不同，不算同一口径的分歧
        rows = [
            result("a", "甲", "今年取得 3 项成果。"),
            result("b", "乙", "今年取得 5 项任务。"),
            result("c", "丙", "今年取得 3 项成果。"),
        ]
        self.assertEqual(report.compute_insights(rows)["divergences"], [])
        # 同是“成果”时才报分歧
        rows2 = [
            result("a", "甲", "今年取得 3 项成果。"),
            result("b", "乙", "今年取得 5 项成果。"),
            result("c", "丙", "今年取得 3 项成果。"),
        ]
        pts = [d["point"] for d in report.compute_insights(rows2)["divergences"]]
        self.assertIn("数值·项", pts)
        # “预算 99 元” vs “预算 199 元”：按 (标签, 单位) 分组 → 预算；同值周期不报
        rows3 = [
            result("a", "甲", "预算 99 元，周期 3 个月。"),
            result("b", "乙", "预算 199 元，周期 3 个月。"),
            result("c", "丙", "预算 99 元，周期 3 个月。"),
        ]
        pts3 = [d["point"] for d in report.compute_insights(rows3)["divergences"]]
        self.assertEqual(pts3, ["预算"])
        self.assertNotIn("数值·月", pts3)

    def test_real_olympiad_sample_consensus_facts_only(self):
        data = olympic_data()
        ins = report.compute_insights(data, question=data["question"])
        self.assertTrue(ins["heuristic"])
        nums = {c["point"] for c in ins["consensus"] if c["kind"] == "number"}
        kws = [c["point"] for c in ins["consensus"] if c["kind"] == "keyword"]
        self.assertEqual(nums, {"40", "20"})
        for bad in ("金牌", "奥运", "巴黎", "斐波那契", "前三名", "表格", "排名"):
            self.assertFalse(any(bad in w for w in kws), (bad, kws))
        self.assertEqual(kws, [])
        self.assertEqual(ins["divergences"], [])

    def test_real_out_fixture_if_present(self):
        p = ROOT / "out" / "20261230-162914" / "result.json"
        if not p.exists():
            self.skipTest("真实 4 站样本 out/20261230-162914/result.json 不存在，跳过")
        data = json.loads(p.read_text(encoding="utf-8"))
        ins = report.compute_insights(data, question=data.get("question", ""))
        nums = {c["point"] for c in ins["consensus"] if c["kind"] == "number"}
        kws = [c["point"] for c in ins["consensus"] if c["kind"] == "keyword"]
        self.assertEqual(nums, {"40", "20"})
        self.assertEqual(kws, [])
        self.assertEqual(ins["divergences"], [])

    def test_render_passes_question_to_insights(self):
        data = olympic_data()
        md = report.render_md(data)
        sec = md[md.index("## 综合对比"):]
        end = sec.find("\n## ")
        if end != -1:
            sec = sec[:end]
        self.assertIn("数字串「40」", sec)
        self.assertNotIn("金牌数", sec)
        self.assertNotIn("巴黎奥运会", sec)
        html = report.render_html(data)
        hsec = html[html.index('id="compare"'):]
        hend = hsec.find("</section>")
        if hend != -1:
            hsec = hsec[:hend]
        self.assertIn("40", hsec)
        self.assertNotIn("金牌数", hsec)
        self.assertNotIn("巴黎奥运会", hsec)


if __name__ == "__main__":
    unittest.main(verbosity=2)
