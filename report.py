#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云巢智协 v2 报告与交付模块（report.py）。

纯 Python 标准库：不 import cloudnest、不联网、不调用浏览器、不做任何 AI 调用。
供 cloudnest.py / workbench.py 直接 import，也可命令行单独使用：

    python report.py <run_dir>            # 重建该目录的 result.md / result.html（不改 result.json）
    python report.py --board              # 生成 <out>/board.html 历史看板
    python report.py --history [--grep 词] [--tag 标签] [--limit N]
    python report.py <run_dir> --export html|md|zip

接口清单（与 SPEC v2 §4 一致）：
    SCHEMA_VERSION = 2
    STATUS_LABEL                     状态中文标签（含图标）
    success_count(data) -> (ok, total)
    compute_insights(results, question="") -> 速览统计 + 启发式评分/共识/分歧
    score_answer(r, others=None) -> {"score","reasons","dimensions"}
    demote_headings(text) -> str
    render_md(data) -> str
    render_html(data) -> str
    write_run(out_dir, data) -> {"json": path, "md": path, "html": path}
    scan_history(out_root) -> list[dict]
    render_history(rows) -> str
    render_board(out_root) -> Path
    export_run(run_dir, fmt="html") -> Path

口径约定（写进 docstring，避免多处实现漂移）：
* 成功：仅 status == "ok" 计成功（incomplete 不算）。旧 v1 结果没有 status 时，
  answer 非空视为 ok、为空视为 empty；没有 schema_version 时按 v1 兼容渲染。
* 字数：去空白后的字符数（len(re.sub(r"\\s+", "", answer))），与 cloudnest 的 chars 口径一致；
  若结果自带数值型 chars 字段则优先采用它。
* 结构特征：table=含 `|` 的行；code=含 ``` 围栏（也识别 ~~~）；list=行首 `-`/`*`/`+` 或
  `1.`/`1、`/`1）` 列表标记（检测表格与列表时忽略围栏内代码，避免代码里的 `|` 误判）。
* 相似度：去空白、英文转小写后的“字符 bigram 集合”的 Jaccard 系数（0–1，四舍五入 4 位）；
  空文本得 0（对角线也为 0），非空文本自身为 1。
* compute_insights 的 lengths / structure 以 result 的 site id（如 "doubao"）为键；
  pairs 用显示名 [(name1, name2, score)]；similarity 顺序与 results 一致且对称。
* demote_headings：代码围栏（``` 或 ~~~，行首最多 3 个空格）之外，`^#{1,5}` 后跟空白的
  标题行统一降为四级 `#### `（已是 #### 不变）；6 个 `#` 的标题保持不动（避免误改未识别的
  六级标题）；围栏内的代码原样保留。
* source 链接仅输出 http/https；其它协议退化为纯文本，不生成可点击链接。

返回路径约定：
* write_run(out_dir, data)：写 <out_dir>/result.json、<out_dir>/result.md、<out_dir>/result.html，
  返回 {"json": str, "md": str, "html": str}（字符串路径，与传入 out_dir 同基准）。
  result.json 以调用方传入的 data 原样写入（ensure_ascii=False, indent=2），仅做三件事：
  剔除 `_` 开头的临时键（如 `_paths`）、补齐缺失的 result.chars、补齐/规范化缺失的
  result.flags（{"has_table","has_code","has_list"}，由文本计算，与速览口径一致）；幂等可重复调用。
* export_run(run_dir, "html")：确保 <run_dir>/result.html 存在（缺失则从 result.json 重建），
  返回该文件 Path；不另建 export 目录。
* export_run(run_dir, "md")：确保 <run_dir>/result.md 存在（缺失则从 result.json 重建），返回该 Path。
* export_run(run_dir, "zip")：确保 result.json/md/html 都存在，打包到
  <run_dir>/export/<run 目录名>.zip（zip 内为 result.json、result.md、result.html 及 run_dir 下
  已有的截图：顶层图片、debug/、sources/、screenshots/、shots/ 内的图片），返回该 zip 的 Path。
* render_board(out_root)：写 <out_root>/board.html，返回该 Path（卡片链接为 <目录名>/result.html 相对路径）。

报告边界（B2/B5）：脚本只做字数、结构特征、相似度等“统计与保真展示”，以及 v2.1 的
「启发式」自动评分、共识与分歧抽取（纯规则统计，不是 NLP 语义结论，也不代表回答正确）；
语义共识/分歧、评分与结论仍由会话里的 agent 阅读各站回答后补充，脚本不内置第五个 AI。
"""

from __future__ import annotations

import argparse
import html as _html
import json
import re
import sys
import zipfile
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

__all__ = [
    "SCHEMA_VERSION", "STATUS_LABEL", "STATUS_TEXT", "STATUS_ORDER",
    "success_count", "count_chars", "compute_structure", "compute_insights",
    "score_answer",
    "demote_headings", "render_md", "render_html", "write_run",
    "scan_history", "render_history", "render_board", "export_run",
]

BASE = Path(__file__).resolve().parent
DEFAULT_OUT_ROOT = BASE / "out"

SCHEMA_VERSION = 2

#: 状态中文标签（含图标），与 SPEC v2 完全一致
STATUS_LABEL = {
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

#: 纯文字状态（用于标题/提示/看板省略图标处）
STATUS_TEXT = {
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

STATUS_ORDER = ["ok", "incomplete", "timeout", "empty", "not_logged_in",
                "nav_error", "ready_timeout", "blocked", "error"]

#: 浏览器/看板里的状态颜色类别：ok=绿、warn=琥珀、bad=红、muted=灰
_STATUS_CLASS = {
    "ok": "ok",
    "incomplete": "warn",
    "timeout": "warn",
    "empty": "warn",
    "not_logged_in": "muted",
    "nav_error": "bad",
    "ready_timeout": "bad",
    "blocked": "bad",
    "error": "bad",
}

MODE_LABEL = {"ask": "提问", "followup": "追问", "retry": "补跑", "batch": "批量",
              "converge": "协同收敛"}

_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_HEADING_RE = re.compile(r"^(#{1,5})[ \t]+(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_UL_RE = re.compile(r"^[ \t]{0,3}[-*+][ \t]+(.*)$")
_OL_RE = re.compile(r"^[ \t]{0,3}(?:\d+[.)][ \t]+|\d+[、）)][ \t]*)(.*)$")
_HR_RE = re.compile(r"^[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_BLOCKQUOTE_RE = re.compile(r"^[ \t]{0,3}>[ \t]?(.*)$")
_SAFE_URL_RE = re.compile(r"^https?://", re.I)
_WS_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# 基础小工具
# ---------------------------------------------------------------------------

def _text(value) -> str:
    """把任意值安全地转成字符串（None -> ""）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _results_of(data) -> list:
    """从 data（dict 或 results 列表）中取出结果列表，过滤非 dict 元素。

    v2.1 converge 数据没有顶层 results：自动回退到 phase1.results（各站初答）。
    """
    if isinstance(data, dict):
        rows = data.get("results")
        if not isinstance(rows, (list, tuple)) or not rows:
            p1 = data.get("phase1")
            if isinstance(p1, dict):
                rows = p1.get("results")
    elif isinstance(data, (list, tuple)):
        rows = data
    else:
        rows = None
    if not isinstance(rows, (list, tuple)):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _site_key(r: dict, index: int = 0) -> str:
    """结果的稳定键：优先 site id，其次 name，最后 siteN。"""
    return _text(r.get("site")).strip() or _text(r.get("name")).strip() or f"site{index + 1}"


def _name(r: dict, index: int = 0) -> str:
    """结果的显示名：优先 name，其次 site id。"""
    return _text(r.get("name")).strip() or _site_key(r, index)


def _answer(r: dict) -> str:
    return _text(r.get("answer"))


def effective_status(r: dict) -> str:
    """结果的有效状态：显式 status 优先；缺失时按旧 v1 规则（answer 非空 -> ok，否则 empty）。"""
    st = _text(r.get("status")).strip()
    if st:
        return st
    return "ok" if _answer(r).strip() else "empty"


def status_text(status: str) -> str:
    """状态纯文字（未知状态原样返回）。"""
    return STATUS_TEXT.get(status, status)


def status_label(status: str) -> str:
    """状态中文标签（含图标）；未知状态给 ❔ 前缀。"""
    return STATUS_LABEL.get(status, "❔ " + status)


def count_chars(text) -> int:
    """字数口径：去掉所有空白后的字符数。"""
    return len(_WS_RE.sub("", _text(text)))


def _chars(r: dict) -> int:
    """结果字数：优先用自带数值型 chars，否则按去空白字符数计算。"""
    c = r.get("chars")
    if isinstance(c, bool):
        c = None
    if isinstance(c, (int, float)) and c >= 0:
        return int(c)
    return count_chars(r.get("answer"))


def _fmt_sec(value) -> str:
    """秒数显示：1 位小数；缺失/非法给破折号。"""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return "—"


def _oneline(text) -> str:
    """压成单行（用于元信息、表格单元格、问题摘要）。"""
    return _WS_RE.sub(" ", _text(text)).strip()


def _shorten(text, limit: int) -> str:
    s = _oneline(text)
    if limit and len(s) > limit:
        return s[: max(1, limit - 1)].rstrip() + "…"
    return s


def _md_cell(text) -> str:
    """Markdown 表格单元格：单行 + 转义竖线。"""
    return _oneline(text).replace("|", "\\|")


def _safe_href(url) -> str:
    """只允许 http/https 链接；其它协议返回空串（不生成可点击链接）。"""
    u = _text(url).strip()
    if _SAFE_URL_RE.match(u):
        return u
    return ""


# ---------------------------------------------------------------------------
# 成功数 / 结构特征 / 自动速览
# ---------------------------------------------------------------------------

def success_count(data):
    """返回 (成功数, 总数)。成功仅 status == "ok"；incomplete 不算成功。

    data 可以是 result.json 的 dict，也可以是 results 列表。旧 v1 结果无 status 时，
    answer 非空按 ok 计。
    """
    rows = _results_of(data)
    ok = sum(1 for r in rows if effective_status(r) == "ok")
    return ok, len(rows)


def _fence_open(line: str) -> bool:
    return bool(_FENCE_OPEN_RE.match(line))


def _fence_char(line: str) -> str:
    stripped = line.lstrip(" \t")
    return stripped[0] if stripped else "`"


def _fence_close(line: str, ch: str) -> bool:
    s = line.strip()
    return len(s) >= 3 and set(s) == {ch}


def _strip_fences(text: str) -> str:
    """去掉代码围栏及其内部内容，返回围栏外的文本（用于表格/列表结构检测）。"""
    out = []
    fence = None
    for line in _text(text).splitlines():
        if fence is None:
            if _fence_open(line):
                fence = _fence_char(line)
                continue
            out.append(line)
        else:
            if _fence_close(line, fence):
                fence = None
    return "\n".join(out)


_TABLE_LINE_RE = re.compile(r"(?m)^[^\n]*\|[^\n]*$")
_LIST_LINE_RE = re.compile(
    r"(?m)^[ \t]{0,3}(?:[-*+][ \t]+\S|\d+[.)][ \t]+\S|\d+[、）)][ \t]*\S)"
)


def compute_structure(text) -> dict:
    """检测回答的 Markdown 结构特征：{"table": bool, "code": bool, "list": bool}。

    * table：围栏外存在含 `|` 的行（Markdown 管道表）
    * code：存在 ``` 代码围栏
    * list：围栏外存在行首列表标记（- / * / + 或 1. / 1、 / 1））
    """
    t = _text(text)
    code = "```" in t
    plain = _strip_fences(t)
    table = bool(_TABLE_LINE_RE.search(plain))
    has_list = bool(_LIST_LINE_RE.search(plain))
    return {"table": table, "code": code, "list": has_list}


def _bigrams(text) -> set:
    """去空白、英文小写后的字符 bigram 集合；空文本给空集合。"""
    t = _WS_RE.sub("", _text(text)).lower()
    if not t:
        return set()
    if len(t) == 1:
        return {t}
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    if not union:
        return 0.0
    return round(inter / union, 4)


# ---------------------------------------------------------------------------
# v2.1 启发式评分 / 共识与分歧抽取（纯规则，不调用任何模型）
# ---------------------------------------------------------------------------

#: 启发式评分的基准分与上下限（规则见 score_answer docstring）
SCORE_BASE = 50
SCORE_MIN = 0
SCORE_MAX = 100
#: 自动结论统一使用的标注词：避免把统计结果当成语义判断
HEURISTIC_LABEL = "启发式"

#: 数字串：阿拉伯数字（可带小数）；前面紧跟 ascii 字母/数字/点（如 v2、GPT4）的不算。
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?")
#: 数字后紧跟的量词/单位（允许中间空白），用于分歧分组；本身不计入数字串。
_UNIT_RE = re.compile(
    r"\s*(小时|分钟|毫秒|个月|万元|亿元|版本|GB|MB|KB|TB|cm|mm|km|kg|ms|"
    r"元|块|角|个|项|条|次|种|款|台|人|名|位|家|天|日|周|月|年|秒|倍|成|折|"
    r"字|页|篇|份|步|轮|站|岁|度|层|级|类|组|批|套|张|幅|件|辆|[%％])",
    re.I,
)
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_LABEL_TRIM = set(
    "的了是在有约为共达至从按每将已仅只占可会能要把被让给对向与和及或等个这那其此最更还也都很太再才不没未无非要应该须必用做使来去上下中里时前后左右之为于以由"
)
#: 数字前常见的动词/介词短语：不当作“带标签的数字”的标签（“支持 3 项”按量词“项”分组）。
_LABEL_VERBS = frozenset(
    "支持 采用 使用 需要 预计 建议 推荐 选择 完成 处理 生成 产生 增加 减少 提升 降低 提高 避免 保证 确保 "
    "包括 包含 共有 涵盖 提供 达到 超过 不足 低于 高于 大于 小于 等于 平均 通常 一般 大约 最多 至少 最少 "
    "最高 最低 当前 目前 现在 已经 可以 能够 通过 按照 根据 基于 针对 面向 利用 实现 使得 导致 造成 带来 "
    "取得 获得 达成 推出 发布 开展 推进 落实 建设 打造 形成 建立 构建 提出 列出 列举 给出 说明 介绍 展示 "
    "呈现 回答 统计 计算 写出 输入 输出 扩大 缩小 改善 满足 符合 接近 突破 达到 超过 "
    "花费 消耗 占用 节省 剩余 覆盖 涉及 关于 对比 相比 相较 其中 以及 或者 并且 如果 因为 所以 但是 不过 "
    "例如 比如 通常 同时 随后 然后 接着 首先 其次 最后 总共 合计 共计 约合 所需 最少 最快 最慢 最早 最晚".split()
)
#: 数字前的时间/语境词：与动词一样不当作“带标签的数字”的标签（“今年取得 3 项” → 无标签）。
_LABEL_IGNORE = _LABEL_VERBS | frozenset({
    "今年", "去年", "明年", "本年", "当年", "当月", "当日", "今日", "本周", "上周", "上月", "下月",
    "全年", "每月", "每年", "每天",
})
#: 时间单位：只在“标签相同且两站取值集合不同”时才报分歧（“2024 年”与“2035 年”不算分歧）。
_TIME_UNITS = frozenset({"年", "月", "个月", "日", "天", "小时", "分钟", "周", "秒"})

#: 关键词 n-gram 的“词边界”字符：出现在两端说明这里很可能是词与词的接缝。
_KW_BOUNDARY = set(
    "的了是在和与及或也都就还又很更最将把被让给对为以于之其此该等吗呢吧啊呀哦嗯嘛啦"
    "个这那有我你他她它们而但并且因所如若则虽即由从到向往得着过没未无太再才只仅共各每某另第"
    "能会可要应须需不一二三四五六七八九十百千万亿两几多些哪谁啥"
)
#: 关键词首尾不允许出现的强虚词（比边界集更窄：可/能/会/有/不 等可出现在词首如“可靠性”）。
_KW_STRICT = set(
    "的了是在和与及或也都就还又很更最将把被让给对为以于之其此该等吗呢吧啊呀哦嗯嘛啦"
    "个这那有我你他她它们而但并且因所如若则虽即由从到向往得着过太再才只仅共各每某另第"
    "一二三四五六七八九十百千万亿两几多些哪谁啥已正仍尚均皆曾刚先同较"
)
#: 常见虚词/套话短语黑名单：整词命中直接丢弃（避免“总的来说”这类被当关键词）。
_KW_STOPWORDS = frozenset({
    "我们", "你们", "他们", "她们", "它们", "自己", "大家", "各位", "别人",
    "这个", "那个", "这些", "那些", "这样", "那样", "这里", "那里", "其中",
    "什么", "怎么", "怎样", "如何", "为什么", "哪里", "哪些", "哪个",
    "并且", "而且", "然而", "但是", "可是", "不过", "只是", "因为", "所以",
    "如果", "然后", "或者", "还是", "就是", "虽然", "尽管", "即使", "无论",
    "不管", "只要", "只有", "除非", "除了", "于是", "因而", "从而", "进而",
    "接着", "随后", "后来", "最终", "终于", "另外", "此外", "同时", "例如",
    "比如", "譬如", "包括", "还有", "再者", "况且", "何况", "反之", "否则",
    "不然", "总而言之", "综上所述", "总的来说", "与此同时", "值得注意的是",
    "换句话说", "也就是说", "由此可见", "不难看出", "可以看出", "如前所述",
    "相比之下", "相对而言", "具体来说", "简单来说", "一般来说", "通常情况下",
    "总体而言", "整体来看", "目前来看", "从目前", "从当前", "随着", "越来越",
    "进一步", "不仅仅", "并非", "并未", "未必", "未能", "无法", "不能", "不可",
    "不应", "不必", "不用", "不再", "不断", "不论", "不仅", "不但", "不只",
    "不光", "不止", "甚至", "尤其", "特别是", "尤其是", "诸如", "可以说",
    "而言", "来说", "之一", "首先", "其次", "最后", "总之", "综上", "以下",
    "以上", "如下", "上述", "下面", "前面", "后面", "之间", "之后", "之前",
    "左右", "大约", "大概", "希望", "其实", "确实", "当然", "显然", "或许",
    "也许", "正在", "曾经", "刚刚", "刚才", "马上", "立刻", "立即", "需要",
    "应该", "能够", "可以", "使用", "通过", "进行", "由于", "对于", "关于",
    "根据", "按照", "一个", "一种", "一些", "一样", "一直", "一定", "一般",
    "必须",
})
#: 常见动词/场景词的补充停用词：切分整段时直接断开（“采用深度学习方案” → “深度学习方案”）
_KW_EXTRA_STOPWORDS = frozenset(
    "采用 支持 针对 基于 利用 实现 完成 包含 涵盖 属于 作为 成为 具有 具备 存在 出现 发生 "
    "开始 继续 保持 开展 推进 推动 促进 加强 提高 提升 降低 减少 增加 提供 可以 能够 "
    "以及 等等 每天 每年 每月 每周 每日 很多 许多 不少 相关 有关 取得 获得 达成 推出 发布 "
    "列出 列举 给出 说明 介绍 展示 呈现 回答 统计 计算 写出 输入 输出".split()
)
_KW_STOPWORDS = _KW_STOPWORDS | _KW_EXTRA_STOPWORDS
_KW_STOPWORDS_LONG = frozenset(s for s in _KW_STOPWORDS if len(s) >= 3)

#: 关键词整段切分时的边界字：在 _KW_BOUNDARY 基础上去掉可作词首的 可/能/会/要/应/须/需/不，
#: 并补上常见副词/指代字（“已处理”“先理解”在这里断开）。
_KW_SPLIT = (_KW_BOUNDARY - set("可会能要应须需不")) | set("已正仍尚均皆曾刚先同")
#: 紧跟数字/数词后的量词：不作候选开头（“3 项成果” → “成果”），避免“项成果”这类碎片。
_KW_LEAD_STRIP = frozenset(
    "项个条次种款台人名位家天日周月秒倍成折字页篇份步轮站岁度层级类组批套张幅件辆元块角枚"
)
#: 数字/数词字符（判断量词是否紧跟数字）
_KW_NUMERAL = frozenset("0123456789一二三四五六七八九十两几半百千万亿")
#: 多字停用词（按长度降序，供整段切分时整词跳过长词）
_KW_STOPWORDS_ORDER = tuple(sorted((s for s in _KW_STOPWORDS if len(s) >= 2), key=len, reverse=True))
#: 数字序号语境：数字紧跟“排名/第/序号”等词（“排名 1”“第 2 名”“序号 3”）
_RANK_PREFIX_RE = re.compile(r"(?:排名|第|序号|序|编号|No\.?|#)\s*[:：]?\s*$", re.I)


def _norm_number(raw: str) -> str:
    """把数字串归一化成可比较的十进制字符串（"3" 与 "3.0"、"03" 等价）。"""
    try:
        d = Decimal(raw).normalize()
        if d == 0:
            return "0"
        s = format(d, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s or "0"
    except (InvalidOperation, ValueError):
        return raw.lstrip("0") or "0"


def _plain_for_analysis(text) -> str:
    """分析用文本：去掉 URL 与代码围栏（避免代码/链接里的数字和词污染统计）。"""
    return _URL_RE.sub(" ", _strip_fences(_text(text)))


def _numbers_set(text) -> set:
    """文本里的归一化数字串集合（只看阿拉伯数字；去 URL/代码围栏）。"""
    plain = _plain_for_analysis(text)
    return {_norm_number(m.group(0)) for m in _NUM_RE.finditer(plain)}


def _snippet(text: str, start: int, end: int) -> str:
    """数字串前后各取约 10 字做片段，压成单行（≤60 字）。"""
    a = max(0, start - 10)
    b = min(len(text), end + 10)
    return _oneline(text[a:b])[:60]


def _label_before(plain: str, start: int, trim_chars=None) -> str:
    """数字串前面紧邻的中文标签（“价格 99 元” → “价格”）。

    取数字前 2–4 字的中文连续片段，去掉两端虚词；片段以动词/时间语境词
    （_LABEL_IGNORE）结尾时先剥掉（“今年取得” → “”），整段就是动词/语境词也返回 ""；
    拿不到返回 ""。
    """
    trim = _LABEL_TRIM if trim_chars is None else trim_chars
    i = start
    while i > 0 and (plain[i - 1].isspace() or plain[i - 1] in "，。；：、！？,.;:!?（）()【】[]“”\"'`*#>-—…~～"):
        i -= 1
    j = i
    while j > 0 and "\u4e00" <= plain[j - 1] <= "\u9fff":
        j -= 1
    run = plain[j:i]
    k = 0
    while k < len(run) and run[k] in trim:
        k += 1
    e = len(run)
    while e > k and run[e - 1] in trim:
        e -= 1
    label = run[k:e]
    while len(label) > 2:
        cut = next((v for v in _LABEL_IGNORE if len(v) < len(label) and label.endswith(v)), None)
        if not cut:
            break
        label = label[:-len(cut)]
    if label in _LABEL_IGNORE:
        return ""
    if 2 <= len(label) <= 4:
        return label
    return ""


#: 时间数字前若紧挨这些介词/助词（“项目于 2024 年”“从 2024 年”），前面的名词不算口径标签。
_TIME_LABEL_BLOCK = set("于在到从至自为是的由以对向将把被约达共每按往")


def _time_label_before(plain: str, start: int) -> str:
    """时间数字前的“口径标签”（“耗时 5 天” → “耗时”）；数字紧跟在介词/助词后时返回 ""。

    “项目于 2024 年启动”里 2024 前面是“于”，说明“项目”不是这个年份的口径；
    这类无口径的年份/日期不参与分歧判定（“2024 年”与“2035 年”不算分歧）。
    """
    i = start
    while i > 0 and (plain[i - 1].isspace() or plain[i - 1] in "，。；：、！？,.;:!?（）()【】[]“”\"'`*#>-—…~～"):
        i -= 1
    j = i
    while j > 0 and "\u4e00" <= plain[j - 1] <= "\u9fff":
        j -= 1
    raw = plain[j:i]
    if not raw or raw[-1] in _TIME_LABEL_BLOCK:
        return ""
    # “耗时 5 天”“用时 3 小时”里的“时”是标签的一部分，不做右端裁掉
    return _label_before(plain, start, trim_chars=_LABEL_TRIM - {"时"})


def _is_index_number(plain: str, m, norm: str) -> bool:
    """数字是否是“序号语境”：≤9 的整数出现在行首 / 表格首列（前后是 | 或换行）/ 排名·第·序号之后。

    这类数字通常只是排名或列表编号（表格里的 1/2/3、有序列表的 1. 2. 3.），不代表事实量，
    不计入共识/分歧（避免“排名 1/2/3”被当成跨站共识）。
    """
    if not norm.isdigit():
        return False
    try:
        value = int(norm)
    except ValueError:
        return False
    if value > 9:
        return False
    start = m.start()
    line_start = plain.rfind("\n", 0, start) + 1
    prefix = plain[line_start:start]
    if prefix.strip() in ("", "|"):
        return True
    if _RANK_PREFIX_RE.search(prefix):
        return True
    return False


def _trail_noun(plain: str, end: int) -> str:
    """数字+单位后紧跟的 1–2 个汉字（“3 项成果” → “成果”），用于无标签数字的分组消歧。"""
    m = re.match(r"[\u4e00-\u9fff]{1,2}", plain[end:end + 2])
    return m.group(0) if m else ""


def _end_reason_of(r: dict) -> str:
    """取一条结果的结束原因：显式 end_reason 优先，否则 ok → stable、其余取状态本身。"""
    er = _text(r.get("end_reason")).strip()
    if er:
        return er
    st = effective_status(r)
    return "stable" if st == "ok" else st


def _shared_numbers(own: set, r: dict, peers: list) -> tuple:
    """own 里也出现在其他站回答里的数字串：返回 (shared_set, ratio, 数量)。

    其他站与自身同站同文（identical answer）时跳过，避免把自己算进“共享”。
    """
    if not own or not peers:
        return set(), 0.0, 0
    own_key = _site_key(r, 0)
    own_ans = _answer(r)
    shared = set()
    for p in peers:
        if not isinstance(p, dict):
            continue
        if p is r:
            continue
        if _site_key(p, 0) == own_key and _answer(p) == own_ans:
            continue
        shared |= own & _numbers_set(_answer(p))
    return shared, len(shared) / len(own), len(shared)


def _question_grams(question) -> set:
    """题干的 2 字与 3 字中文片段集合：候选关键词只要含这些片段就视为题干原词，不计共识。

    用 2/3 字片段而不是整词：既能盖住“金牌数”“巴黎奥运会”这类完整题干词，也能盖住
    把题干词和后面字拼在一起的候选（“金牌数前”“国家及地区”“表格形式”），
    题干里的 2 字词（“北京”“表格”）同样会被剔除。
    """
    q = _plain_for_analysis(question)
    grams = set()
    for m in _CJK_RUN_RE.finditer(q):
        run = m.group(0)
        for i in range(0, len(run) - 1):
            grams.add(run[i:i + 2])
        for i in range(0, len(run) - 2):
            grams.add(run[i:i + 3])
    return grams


def _kw_valid(w: str) -> bool:
    """候选词是否像“词”：3–8 个汉字、首尾不是虚词/量词、不是停用词/套话短语。"""
    if not (3 <= len(w) <= 8):
        return False
    if any(not ("\u4e00" <= ch <= "\u9fff") for ch in w):
        return False
    if w[0] in _KW_STRICT or w[-1] in _KW_STRICT:
        return False
    if w in _KW_STOPWORDS:
        return False
    if any(s in w for s in _KW_STOPWORDS_LONG):
        return False
    return True


def _kw_segments(run: str, base: int, prev_char: str = "") -> list:
    """按虚词/停用词把中文连续片段切成“整段”。

    返回 [(段, 位置, 段前字符)]；段前字符是段在原文里紧挨着的前一个字符
    （用来判断“3 项成果”里段首的“项”是不是紧跟数字的量词）。
    """
    segs = []
    n = len(run)
    start = 0
    i = 0
    while i < n:
        matched = ""
        for s in _KW_STOPWORDS_ORDER:
            if run.startswith(s, i):
                matched = s
                break
        if not matched and run[i] in _KW_SPLIT:
            matched = run[i]
        if not matched:
            i += 1
            continue
        if i > start:
            segs.append((run[start:i], base + start, run[start - 1] if start > 0 else prev_char))
        i += len(matched)
        start = i
    if start < n:
        segs.append((run[start:], base + start, run[start - 1] if start > 0 else prev_char))
    return segs


def _keyword_candidates(plain: str) -> list:
    """抽取候选中文关键词：优先取「停用词/虚词切分后的整段」（3–8 字），n-gram 只作兜底。

    返回 [(候选词, 首次出现位置)]。规则（启发式）：
    * 先按 _KW_SPLIT 虚词与停用词把中文连续片段切成整段；
    * 整段 3–8 字且 _kw_valid 通过 → 直接作为候选，不再切 n-gram（避免“全球适”“项成果”这类半词）；
    * 整段超过 8 字 → 退回 3–5 字 n-gram，且两端必须落在词边界或段端点；
    * 紧跟数字/数词的量词开头先去掉（“3 项成果” → “成果”）；
    * 首尾是虚词/量词/标点的候选、含数字的候选一律丢弃；
    * 整词命中停用词、或包含 3 字以上套话短语的丢弃。
    """
    out = []
    seen = set()
    for m in _CJK_RUN_RE.finditer(plain):
        run = m.group(0)
        base = m.start()
        # 段前字符：跳过空白，取原文里紧挨着的前一个非空字符
        j = m.start() - 1
        while j >= 0 and plain[j] in " \t":
            j -= 1
        prev = plain[j] if j >= 0 else ""
        for seg, pos, before in _kw_segments(run, base, prev):
            if before in _KW_NUMERAL and seg and seg[0] in _KW_LEAD_STRIP:
                seg = seg[1:]
                pos += 1
            if not seg:
                continue
            if 3 <= len(seg) <= 8:
                cands = [(seg, pos)] if _kw_valid(seg) else []
            else:
                # 长整段兜底：只在段内两端都是词边界的位置取 3–5 字
                cands = []
                for n in (3, 4, 5):
                    for i in range(0, len(seg) - n + 1):
                        ok_left = (i == 0) or (seg[i - 1] in _KW_BOUNDARY)
                        ok_right = (i + n == len(seg)) or (seg[i + n] in _KW_BOUNDARY)
                        if not (ok_left and ok_right):
                            continue
                        w = seg[i:i + n]
                        if _kw_valid(w):
                            cands.append((w, pos + i))
            for w, wpos in cands:
                if w in seen:
                    continue
                seen.add(w)
                out.append((w, wpos))
    return out


def _divergences_of(rows: list, names: list, question: str = "") -> tuple:
    """抽取“同一口径、不同数值”的分歧：返回 (divergences, 涉及的数字串集合)。

    * 分组键改为 (标签, 单位)，不再按“数值·{单位}”全局合并：
      - 非时间单位：标签非空按 (label, unit)；标签空按 (unit, 单位后的 1–2 字名词)，
        避免“3 项成果”与“5 项任务”混为一谈；
      - 时间单位（年/月/日/天/小时/分钟/周/秒）：忽略无标签的年份/日期，
        只在标签相同且各站取值集合不同时才报（“2024 年”与“2035 年”不算分歧）；
      - 无单位：按标签（“预算 99” vs “预算 199”）。
    * 排斥序号语境（≤9 的整数在行首/表格首列/排名·第·序号之后）与题干数字；
    * 判为分歧：同一组内出现 ≥2 个不同归一化数值，且至少两站的取值集合不同。
    """
    groups = {}
    qnums = _numbers_set(question) if question else set()
    for idx, r in enumerate(rows):
        plain = _plain_for_analysis(_answer(r))
        if not plain.strip():
            continue
        for m in _NUM_RE.finditer(plain):
            start, end = m.span()
            norm = _norm_number(m.group(0))
            if norm in qnums or _is_index_number(plain, m, norm):
                continue
            um = _UNIT_RE.match(plain, end)
            unit = um.group(1).lower() if um else ""
            if unit in _TIME_UNITS:
                label = _time_label_before(plain, start)
                if not label:
                    continue
                key = ("t", label, unit)
            elif unit:
                label = _label_before(plain, start)
                if label:
                    key = ("l", label, unit)
                else:
                    key = ("u", unit, _trail_noun(plain, um.end()))
            else:
                label = _label_before(plain, start)
                if not label:
                    continue
                key = ("l", label, "")
            g = groups.setdefault(key, {"occ": []})
            snip = _snippet(plain, start, end + (len(um.group(0)) if um else 0))
            g["occ"].append((idx, norm, snip))
    found = []
    diverging = set()
    for key, g in groups.items():
        occ = g["occ"]
        vals_by_site = {}
        for idx, norm, _snip in occ:
            vals_by_site.setdefault(idx, set()).add(norm)
        if len(vals_by_site) < 2:
            continue
        all_vals = {norm for _, norm, _ in occ}
        if len(all_vals) < 2:
            continue
        site_sets = list(vals_by_site.values())
        if all(a == b for i, a in enumerate(site_sets) for b in site_sets[i + 1:]):
            continue
        point = f"数值·{key[1]}" if key[0] == "u" else key[1]
        values = []
        seen_v = set()
        for idx, norm, snip in occ:
            if (idx, norm) in seen_v:
                continue
            seen_v.add((idx, norm))
            values.append({"site": names[idx], "text": snip})
            if len(values) >= 12:
                break
        found.append((point, values, len(all_vals), len(vals_by_site)))
        diverging |= all_vals
    found.sort(key=lambda x: (-x[2], -x[3], x[0]))
    return [{"point": p, "values": v} for p, v, _nv, _ns in found[:12]], diverging


def _keyword_consensus(rows: list, names: list, threshold: int,
                       question: str = "", limit: int = 24) -> list:
    """跨站关键词共识：同一候选词出现在 ≥threshold 站；贪心去子串、按出现站数排序。

    question 非空时剔除题干原词（候选含题干 2 字或 3 字片段的都算，见 _question_grams），
    避免把题目本身的关键词当成“跨站共识”。
    """
    if threshold <= 0:
        return []
    qgrams = _question_grams(question) if question else set()
    counts = {}
    order = {}
    for idx, r in enumerate(rows):
        plain = _plain_for_analysis(_answer(r))
        for w, pos in _keyword_candidates(plain):
            if qgrams and any(g in w for g in qgrams):
                continue
            if w not in counts:
                counts[w] = []
                order[w] = pos
            counts[w].append(idx)
    ranked = sorted(
        ((w, idxs) for w, idxs in counts.items() if len(idxs) >= threshold),
        key=lambda kv: (-len(kv[1]), -len(kv[0]), order[kv[0]]),
    )
    selected = []
    for w, idxs in ranked:
        if any(w in s or s in w for s, _ in selected):
            continue
        selected.append((w, idxs))
        if len(selected) >= limit:
            break
    return [
        {"point": w, "sites": [names[i] for i in idxs], "kind": "keyword"}
        for w, idxs in selected
    ]


def _number_consensus(rows: list, names: list, threshold: int,
                      exclude: set, question: str = "", limit: int = 10) -> list:
    """跨站数字串共识：同一归一化数字出现在 ≥threshold 站（排除分歧值、序号、题干数字）。"""
    if threshold <= 0:
        return []
    qnums = _numbers_set(question) if question else set()
    counts = {}
    order = {}
    for idx, r in enumerate(rows):
        plain = _plain_for_analysis(_answer(r))
        seen = set()
        for m in _NUM_RE.finditer(plain):
            norm = _norm_number(m.group(0))
            if norm in exclude or norm in seen or norm in qnums:
                continue
            if _is_index_number(plain, m, norm):
                continue
            seen.add(norm)
            if norm not in counts:
                counts[norm] = []
                order[norm] = m.start()
            counts[norm].append(idx)
    picked = [t for t in counts if len(counts[t]) >= threshold]
    picked.sort(key=lambda t: (-len(counts[t]), -len(t), order[t]))
    return [
        {"point": t, "sites": [names[i] for i in counts[t]], "kind": "number"}
        for t in picked[:limit]
    ]


def score_answer(r: dict, others=None) -> dict:
    """启发式回答质量评分（v2.1；纯规则，不调用任何模型、不做语义判断）。

    参数
    ----
    r : 一条结果 dict（result.json 的 results 元素，如 {"site","answer","chars",
        "end_reason","truncated","flags":{...}}；字段缺失自动按规则处理）。
    others : 可选，其他站的结果（results 列表 / 整个 data dict），只用于“共享数字串”一项。
        不传或为空时该项得 0 分（无从比较，不是扣分）。

    规则（基准分 50，按维度加减，最后 clamp 到 0–100）
    ------------------------------------------------
    * 字数：`chars < 80` → -20；`chars >= 400` → +10；80–399 不加减。
    * 结构：has_table +5、has_code +5、has_list +3。
    * 结束原因：end_reason 为 `ok` 或 `stable` → +20；其余（busy_left / timeout /
      rejected / blocked / incomplete 等）不加分。（end_reason 缺失时：状态 ok 记
      stable，其余记状态本身）
    * 截断：`truncated` 为真 → -30。
    * 共享数字串相似度：本回答归一化数字串中，也出现在任一其他站回答里的占比 ×15，
      四舍五入取整，范围 0–15（无数字串或没有其他站时为 0）。

    返回 {"score": int(0–100), "reasons": [str, ...], "dimensions": dict}；
    reasons[0] 固定以“启发式评分：”开头，说明这只是规则加权。
    """
    r = r if isinstance(r, dict) else {}
    if others is None:
        peers = []
    elif isinstance(others, dict):
        peers = _results_of(others)
    elif isinstance(others, (list, tuple)):
        peers = [o for o in others if isinstance(o, dict)]
    else:
        peers = []

    er = _end_reason_of(r)
    ans = _answer(r)
    chars = _chars(r)
    flags = _flags_for(r)
    reasons = ["启发式评分：按字数 / 结构 / 结束原因 / 截断 / 共享数字串规则加权，纯规则统计，非语义判断，不代表内容正确"]
    dims = {"base": SCORE_BASE, "heuristic": True}
    total = SCORE_BASE

    # 字数
    if chars < 80:
        length_pts = -20
        reasons.append(f"字数 {chars} 字：不足 80 字，-20")
    elif chars >= 400:
        length_pts = 10
        reasons.append(f"字数 {chars} 字：400 字以上，+10")
    else:
        length_pts = 0
        reasons.append(f"字数 {chars} 字：80–399 字，不加减")
    dims["length"] = {"points": length_pts, "chars": chars}
    total += length_pts

    # 结构
    s_pts = 0
    bits = []
    if flags["has_table"]:
        s_pts += 5
        bits.append("表格 +5")
    if flags["has_code"]:
        s_pts += 5
        bits.append("代码 +5")
    if flags["has_list"]:
        s_pts += 3
        bits.append("列表 +3")
    dims["structure"] = {
        "points": s_pts,
        "has_table": flags["has_table"],
        "has_code": flags["has_code"],
        "has_list": flags["has_list"],
    }
    reasons.append("结构：" + ("、".join(bits) if bits else "无表格/代码/列表，+0"))
    total += s_pts

    # 结束原因
    e_pts = 20 if er in ("ok", "stable") else 0
    dims["end_reason"] = {"points": e_pts, "end_reason": er}
    reasons.append(f"结束原因：{er or '—'}，{'+20' if e_pts else '+0'}")
    total += e_pts

    # 截断
    trunc = bool(r.get("truncated"))
    t_pts = -30 if trunc else 0
    dims["truncated"] = {"points": t_pts, "truncated": trunc}
    reasons.append("截断：是，-30" if trunc else "截断：否，+0")
    total += t_pts

    # 共享数字串（0–15）
    own = _numbers_set(ans)
    shared, ratio, n_shared = _shared_numbers(own, r, peers)
    if own and peers:
        n_pts = max(0, min(15, int(round(15 * ratio))))
        reasons.append(
            f"共享数字串：本回答 {len(own)} 个数字串中 {n_shared} 个也出现在其他站，"
            f"占比 {ratio:.0%}，+{n_pts}（0–15）"
        )
    else:
        n_pts = 0
        reasons.append("共享数字串：无其他站可比或本回答无数字串，+0（0–15）")
    dims["shared_numbers"] = {
        "points": n_pts,
        "ratio": round(ratio, 3),
        "own": len(own),
        "shared": n_shared,
    }
    total += n_pts

    raw_total = total
    score = max(SCORE_MIN, min(SCORE_MAX, raw_total))
    dims["total_raw"] = raw_total
    if raw_total != score:
        reasons.append(f"合计 {raw_total} 分，clamp 到 {score} 分（范围 0–100）")
    else:
        reasons.append(f"合计 {score} 分")
    return {"score": int(score), "reasons": reasons, "dimensions": dims}


def compute_insights(results, question="") -> dict:
    """自动速览统计（B5）+ v2.1 启发式综合对比。

    results 为 result.json 的 results 列表（也接受整个 data dict；converge 数据取
    phase1.results）。question 可选，传题干原文：题干里出现过的 2/3 字词片段与数字
    不算跨站共识（避免把“金牌数”这类题干原词当共识），题干给定的数字也不参与
    分歧判定（避免“2024 年”这类题干年份被当分歧）。返回：
      {"lengths": {site: chars},
       "structure": {site: {"table": bool, "code": bool, "list": bool}},
       "similarity": [[float, ...], ...],   # N×N，顺序同 results，对称，对角 1.0（空文本 0）
       "pairs": [(name1, name2, score), ...],  # i<j，按 results 顺序；空文本得 0
       "scores": [{"site", "score", "chars", "has_table", "has_code", "end_reason"}, ...],
       "consensus": [{"point": str, "sites": [str], "kind": "keyword" | "number"}, ...],
       "divergences": [{"point": str, "values": [{"site": str, "text": str}, ...]}, ...],
       "heuristic": True, "method": "heuristic", "threshold": int, "note": str}
    lengths / structure 的键是 site id；pairs 用显示名；scores 的 site 也是 site id。

    v2.1 新增的 scores / consensus / divergences 全部是**启发式**（纯正则+停用词+规则
    计数，不是 NLP 语义理解）：关键词优先取「停用词/虚词切分后的整段」（3–8 字），
    整段过长才退回 3–5 字词边界 n-gram 兜底（整词停用词、含 3 字以上套话短语、
    首尾虚词、紧跟数字的量词碎片、含数字的候选都丢弃；题干原词按 2/3 字片段剔除），
    数字串取阿拉伯数字（可带小数；序号语境的 ≤9 整数——行首/表格首列/排名·第·序号
    之后——与题干数字不计）；
    同一关键词或数字串在 >= max(2, ceil(0.6*总站数)) 个站出现记共识（5 站即 >=3/5）；
    分歧按 (标签, 单位) 分组：同一标签/同一单位下不同站给出不同数值才记分歧；
    时间单位（年/月/日/天/小时/分钟/周/秒）仅在标签相同且两站取值集合不同时才报，
    “2024 年”与“2035 年”不算分歧；无标签的非时间数字还要求单位后的 1–2 字名词
    相同（“3 项成果”与“5 项任务”不混为一谈）。
    统计结果不代表内容正确，未命中也不代表没有；请以各站原文为准。
    """
    rows = _results_of(results)
    qtext = _text(question)
    lengths = {}
    structure = {}
    grams = []
    names = []
    for i, r in enumerate(rows):
        key = _site_key(r, i)
        text = _answer(r)
        lengths[key] = _chars(r)
        structure[key] = compute_structure(text)
        grams.append(_bigrams(text))
        names.append(_name(r, i))
    n = len(rows)
    similarity = [[0.0] * n for _ in range(n)]
    pairs = []
    for i in range(n):
        for j in range(i, n):
            score = _jaccard(grams[i], grams[j])
            similarity[i][j] = score
            similarity[j][i] = score
            if j > i:
                pairs.append((names[i], names[j], score))

    # --- v2.1 启发式：评分 / 共识 / 分歧 ---
    scores = []
    for i, r in enumerate(rows):
        peers = [x for j, x in enumerate(rows) if j != i]
        sc = score_answer(r, others=peers)
        fl = _flags_for(r)
        scores.append({
            "site": _site_key(r, i),
            "score": sc["score"],
            "chars": _chars(r),
            "has_table": fl["has_table"],
            "has_code": fl["has_code"],
            "end_reason": _end_reason_of(r),
        })

    threshold = max(2, (3 * n + 4) // 5) if n >= 2 else 0
    consensus = []
    divergences = []
    if threshold:
        divergences, diverging_vals = _divergences_of(rows, names, question=qtext)
        consensus = _keyword_consensus(rows, names, threshold, question=qtext)
        consensus += _number_consensus(rows, names, threshold, diverging_vals, question=qtext)
    return {
        "lengths": lengths,
        "structure": structure,
        "similarity": similarity,
        "pairs": pairs,
        "scores": scores,
        "consensus": consensus,
        "divergences": divergences,
        "heuristic": True,
        "method": "heuristic",
        "threshold": threshold,
        "note": (
            "启发式为纯规则统计（正则+停用词+字数/结构/结束原因/截断/共享数字串规则；"
            "关键词优先取停用词切分后的 3–8 字整段、过长的整段才退回 n-gram 兜底，"
            "数字串取阿拉伯数字；题干原词与序号（≤9 的排名/列表编号）、题干数字不计），"
            "非 NLP 语义理解，不代表内容正确；共识阈值：跨站出现站数 >= max(2, ceil(0.6*总站数))"
            "（5 站即 >=3/5）；分歧按 (标签, 单位) 分组，时间单位仅在有相同标签时比较，"
            "无标签的非时间数字还要求单位后的名词一致。"
        ),
    }


# ---------------------------------------------------------------------------
# 标题降级
# ---------------------------------------------------------------------------

def demote_headings(text) -> str:
    """把代码围栏外的 Markdown 标题（^#{1,5} + 空白）统一降成四级 `#### `。

    * 已在 #### 的标题不变（替换结果相同）；###### 六级标题保持不动；
    * ``` 或 ~~~ 围栏（行首最多 3 个空格）内部代码原样保留；
    * 保留原始结尾换行。
    """
    text = _text(text)
    out = []
    fence = None
    for line in text.splitlines():
        if fence is None:
            if _fence_open(line):
                fence = _fence_char(line)
                out.append(line)
                continue
            m = _HEADING_RE.match(line)
            if m:
                line = "#### " + m.group(2)
            out.append(line)
        else:
            if _fence_close(line, fence):
                fence = None
            out.append(line)
    result = "\n".join(out)
    if text.endswith("\n"):
        result += "\n"
    return result


# ---------------------------------------------------------------------------
# 数据视图（兼容 v1 / v2）
# ---------------------------------------------------------------------------

def _sources(r: dict) -> list:
    """规范化来源列表（仅保留有 href 的条目，按 href 去重）。"""
    raw = r.get("sources")
    out = []
    if not isinstance(raw, (list, tuple)):
        return out
    seen = set()
    for s in raw:
        if isinstance(s, str):
            title, href = "", s
        elif isinstance(s, dict):
            href = _text(s.get("href") or s.get("url") or "")
            title = _text(s.get("title") or s.get("name") or "")
        else:
            continue
        href = href.strip()
        if not href or href in seen:
            continue
        seen.add(href)
        out.append({"title": title.strip() or href, "href": href})
    return out


def _flags_for(r: dict) -> dict:
    """结果的结构标记：优先用已有 flags（兼容 table/code/list 键名），否则由文本计算。"""
    computed = compute_structure(_answer(r))
    fl = r.get("flags")
    if isinstance(fl, dict):
        return {
            "has_table": bool(fl.get("has_table", fl.get("table", computed["table"]))),
            "has_code": bool(fl.get("has_code", fl.get("code", computed["code"]))),
            "has_list": bool(fl.get("has_list", fl.get("list", computed["list"]))),
        }
    return {
        "has_table": computed["table"],
        "has_code": computed["code"],
        "has_list": computed["list"],
    }


def _row_view(r: dict, index: int = 0) -> dict:
    """把一个 result 规范化为渲染用的行视图（旧数据缺字段给默认值）。"""
    st = effective_status(r)
    site = _site_key(r, index)
    name = _name(r, index)
    ans = _answer(r)
    err = _text(r.get("error"))
    elapsed = r.get("elapsed")
    if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)):
        elapsed = None
    attempts = r.get("attempts")
    if isinstance(attempts, bool) or not isinstance(attempts, (int, float)) or attempts < 1:
        attempts = 1
    attempts = int(attempts)
    end_reason = _text(r.get("end_reason")).strip() or ("stable" if st == "ok" else st)
    url = _text(r.get("conversation_url")).strip() or _text(r.get("url")).strip()
    return {
        "site": site,
        "name": name,
        "status": st,
        "status_label": status_label(st),
        "structure": compute_structure(ans),
        "flags": _flags_for(r),
        "answer": ans,
        "error": err,
        "elapsed": float(elapsed) if elapsed is not None else None,
        "chars": _chars(r),
        "attempts": attempts,
        "retries": max(0, attempts - 1),
        "truncated": bool(r.get("truncated")),
        "busy_at_end": bool(r.get("busy_at_end")),
        "end_reason": end_reason,
        "stages": r.get("stages") if isinstance(r.get("stages"), dict) else {},
        "url": url,
        "sources": _sources(r),
    }


_CRIT_STATUS_TEXT = {"ok": "完成", "failed": "失败", "skipped": "跳过"}


def _converge_info(d) -> dict | None:
    """解析 v2.1 converge（协同收敛）数据的定稿与评审信息；非 converge 返回 None。

    converge 的 result.json 形态：{"schema": "converge-1", "mode": "converge",
    "question", "created_at", "phase1": {"results": [...]}, "main_site", "judge",
    "skip_critique", "critiques": [{"site", "status", "answer", "error"}],
    "final": {"site", "status", "answer", "end_reason", "degraded"}}。
    各站初答在 phase1.results 里（由 _results_of 自动取），final 单独展示。
    """
    if not isinstance(d, dict):
        return None
    p1 = d.get("phase1")
    has_p1 = isinstance(p1, dict) and isinstance(p1.get("results"), list)
    is_conv = (
        _text(d.get("mode")).strip() == "converge"
        or _text(d.get("schema")).strip() == "converge-1"
        or has_p1
    )
    if not is_conv:
        return None
    rows = _results_of(d)
    name_by_site = {}
    for i, r in enumerate(rows):
        name_by_site[_site_key(r, i)] = _name(r, i)

    def _nm(site, fallback=""):
        s = _text(site).strip()
        return name_by_site.get(s) or s or fallback

    main_site = _text(d.get("main_site")).strip()
    judge = _text(d.get("judge")).strip()
    final = None
    raw_final = d.get("final")
    if isinstance(raw_final, dict) and raw_final:
        fstatus = _text(raw_final.get("status")).strip()
        if not fstatus:
            fstatus = "ok" if _text(raw_final.get("answer")).strip() else "failed"
        final = {
            "site": _text(raw_final.get("site")).strip(),
            "name": _nm(raw_final.get("site"), "主站"),
            "status": fstatus,
            "status_label": status_label(fstatus),
            "answer": _text(raw_final.get("answer")),
            "end_reason": _text(raw_final.get("end_reason")).strip(),
            "degraded": bool(raw_final.get("degraded")),
        }
    crit_rows = []
    raw_crit = d.get("critiques")
    if isinstance(raw_crit, list):
        for i, c in enumerate(raw_crit):
            if not isinstance(c, dict):
                continue
            cs = _text(c.get("site")).strip()
            cstatus = _text(c.get("status")).strip() or "failed"
            crit_rows.append({
                "site": cs,
                "name": name_by_site.get(cs) or cs or f"评审{i + 1}",
                "status": cstatus,
                "status_text": _CRIT_STATUS_TEXT.get(cstatus, cstatus),
                "answer": _text(c.get("answer")),
                "error": _text(c.get("error")),
            })
    return {
        "main_site": main_site,
        "main_site_name": _nm(main_site, "—"),
        "judge": judge,
        "judge_name": _nm(judge, "—"),
        "skip_critique": bool(d.get("skip_critique")),
        "final": final,
        "critiques": crit_rows,
    }


def _view(data) -> dict:
    """构建渲染用的整体视图（兼容 v1 旧数据与 v2 新数据）。"""
    if isinstance(data, dict):
        d = data
    elif isinstance(data, (list, tuple)):
        d = {"results": list(data)}
    else:
        d = {}
    raw_rows = _results_of(d)
    rows = []
    used = set()
    for i, r in enumerate(raw_rows):
        row = _row_view(r, i)
        base = "site-" + (re.sub(r"[^0-9A-Za-z_-]+", "-", row["site"]).strip("-") or str(i + 1))
        anchor = base
        k = 2
        while anchor in used:
            anchor = f"{base}-{k}"
            k += 1
        used.add(anchor)
        row["anchor"] = anchor
        rows.append(row)
    meta = d.get("meta") if isinstance(d.get("meta"), dict) else {}
    ok, total = success_count(d)
    conv = _converge_info(d)
    time_s = _text(d.get("time")).strip() or _text(d.get("created_at")).strip() or "—"
    raw_q = _text(d.get("raw_question")).strip()
    question = _text(d.get("question")).strip() or raw_q or "（未记录问题）"
    te = d.get("total_elapsed")
    if isinstance(te, bool) or not isinstance(te, (int, float)):
        te = None
    else:
        te = float(te)
    hv = _text(d.get("hive_version")).strip()
    sv = d.get("schema_version")
    if isinstance(sv, bool) or not isinstance(sv, int):
        sv = SCHEMA_VERSION if hv else 1
    calibrated = meta.get("sites_calibrated_at")
    return {
        "raw": raw_rows,
        "rows": rows,
        "question": question,
        "raw_question": raw_q,
        "time": time_s,
        "tag": _text(d.get("tag")).strip(),
        "mode": _text(d.get("mode")).strip() or ("converge" if conv else "ask"),
        "parent": _text(d.get("parent")).strip(),
        "parent_question": _text(d.get("parent_question")).strip(),
        "template": _text(d.get("template")).strip(),
        "retried_at": _text(d.get("retried_at")).strip(),
        "total_elapsed": te,
        "hive_version": hv,
        "schema_version": sv,
        "ok": ok,
        "total": total,
        "with_sources": bool(meta.get("with_sources")),
        "edge": _text(meta.get("edge")).strip(),
        "auto_retry": meta.get("auto_retry"),
        "sites_calibrated_at": calibrated if isinstance(calibrated, dict) else {},
        "meta": meta,
        "converge": conv,
    }


def _status_counts(rows: list) -> dict:
    counts = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return counts


def _summary_parts(vw: dict, counts: dict) -> list:
    """统计摘要（成功/未完成/超时/截断/其它失败）。"""
    parts = [
        f"成功 {vw['ok']}/{vw['total']}",
        f"未完成 {counts.get('incomplete', 0)}",
        f"超时 {counts.get('timeout', 0)}",
        f"截断 {sum(1 for r in vw['rows'] if r['truncated'])}",
    ]
    for st in ("empty", "not_logged_in", "nav_error", "ready_timeout", "blocked", "error"):
        if counts.get(st):
            parts.append(f"{status_text(st)} {counts[st]}")
    return parts


# ---------------------------------------------------------------------------
# Markdown 渲染
# ---------------------------------------------------------------------------

def _md_link_text(text) -> str:
    return _oneline(text).replace("[", "\\[").replace("]", "\\]")


def _md_source_line(src: dict) -> str:
    href = _safe_href(src.get("href"))
    title = _md_link_text(src.get("title") or src.get("href") or "")
    if not title:
        title = _md_link_text(src.get("href") or "")
    if not href:
        return f"- {title}（非 http/https 链接，已按纯文本展示）"
    dest = f"<{href}>" if re.search(r"[\s()<>]", href) else href
    return f"- [{title}]({dest})"


def _compare_rows(rows: list, insights: dict) -> list:
    """把行视图与 insights["scores"] 合并成「综合对比」评分表的行（启发式）。"""
    scores = insights.get("scores") if isinstance(insights, dict) else None
    scores = scores if isinstance(scores, list) else []
    out = []
    for i, row in enumerate(rows):
        sc = scores[i] if i < len(scores) and isinstance(scores[i], dict) else {}
        out.append({
            "name": row["name"],
            "site": row["site"],
            "score": sc.get("score", 0),
            "chars": sc.get("chars", row["chars"]),
            "has_table": bool(sc.get("has_table", row["flags"]["has_table"])),
            "has_code": bool(sc.get("has_code", row["flags"]["has_code"])),
            "end_reason": sc.get("end_reason", row["end_reason"]),
        })
    return out


def _consensus_sites_text(item) -> str:
    """共识条目的站点列表文本（顿号连接）。"""
    sites = item.get("sites") if isinstance(item, dict) else None
    return "、".join(_oneline(s) for s in (sites or []))


def _divergence_values_text(item) -> str:
    """分歧条目的取值文本：站名「片段」；…"""
    vals = item.get("values") if isinstance(item, dict) else None
    parts = []
    for v in vals or []:
        if isinstance(v, dict):
            parts.append(f"{_oneline(v.get('site'))}「{_oneline(v.get('text'))}」")
    return "；".join(parts)


def _real_question(data, vw: dict) -> str:
    """真实题干（data 里有 question/raw_question 才返回）；无题干的占位文本返回 ""。

    占位文本“（未记录问题）”不应参与“题干词剔除”，否则会把“问题”“记录”这类词误当题干原词。
    """
    if isinstance(data, dict) and (
        _text(data.get("question")).strip() or _text(data.get("raw_question")).strip()
    ):
        return vw["question"]
    return ""


def render_md(data) -> str:
    """渲染 Markdown 报告（result.md）。兼容 v1 旧数据（缺字段用默认值）。

    v2.1：新增「综合对比」节（启发式评分表 / 共识要点 / 分歧提示）；converge 数据
    在开头单独展示最终答案与评审意见，各站初答取 phase1.results。
    """
    vw = _view(data)
    rows = vw["rows"]
    raw = vw["raw"]
    insights = compute_insights(raw, question=_real_question(data, vw))
    keys = [_site_key(r, i) for i, r in enumerate(raw)]
    names = [row["name"] for row in rows]
    counts = _status_counts(rows)

    L = []
    L.append("# 云巢智协提问结果")
    L.append("")

    # --- 元信息 ---
    L.append(f"- 时间：{_oneline(vw['time'])}")
    if vw["mode"] != "ask" or vw["parent"]:
        mode_txt = MODE_LABEL.get(vw["mode"], vw["mode"])
        if vw["parent"]:
            mode_txt += f"（父轮次：{_oneline(vw['parent'])}）"
        L.append(f"- 模式：{mode_txt}")
        if vw["parent_question"]:
            L.append(f"- 上一轮问题：{_oneline(vw['parent_question'])}")
    if vw["tag"]:
        L.append(f"- 标签：{_oneline(vw['tag'])}")
    if vw["template"]:
        L.append(f"- 模板：{_oneline(vw['template'])}")
    if vw["raw_question"] and vw["raw_question"] != vw["question"]:
        L.append(f"- 原题：{_oneline(vw['raw_question'])}")
    L.append(f"- 问题：{_oneline(vw['question'])}")
    L.append(f"- 成功：{vw['ok']}/{vw['total']}")
    if vw["total_elapsed"] is not None:
        L.append(f"- 总用时：{_fmt_sec(vw['total_elapsed'])} 秒")
    else:
        L.append("- 总用时：—")
    if vw["retried_at"]:
        L.append(f"- 补跑时间：{_oneline(vw['retried_at'])}")
    if vw["hive_version"]:
        L.append(f"- 版本：云巢智协 {_oneline(vw['hive_version'])}（result schema v{vw['schema_version']}）")
    L.append("")

    # --- v2.1 converge：最终答案 + 评审意见（单独展示；各站初答取 phase1.results） ---
    cv = vw["converge"]
    if cv:
        L.append("## 最终答案（协同收敛）")
        L.append("")
        bits = []
        if cv["main_site_name"]:
            bits.append(f"主站：{_oneline(cv['main_site_name'])}")
        if cv["judge"]:
            bits.append(f"评审指定站：{_oneline(cv['judge_name'])}")
        if cv["skip_critique"]:
            bits.append("跳过评审（--skip-critique）")
        if bits:
            L.append("- " + "；".join(bits))
            L.append("")
        final = cv["final"]
        if final:
            fb = []
            if final["name"]:
                fb.append(f"定稿站：{_oneline(final['name'])}")
            fb.append(f"状态：{final['status_label']}")
            if final["degraded"]:
                fb.append("degraded（降级：沿用主站初答）")
            if final["end_reason"] and final["end_reason"] != "stable":
                fb.append(f"end_reason={_oneline(final['end_reason'])}")
            L.append("> " + "；".join(fb))
            L.append("")
            if final["answer"].strip():
                L.append(demote_headings(final["answer"]).rstrip("\n"))
            else:
                L.append("（未获取到最终答案正文）")
            L.append("")
        else:
            L.append("> 未记录 final 字段（旧数据或生成中断）。")
            L.append("")
        L.append("## 评审意见")
        L.append("")
        if cv["critiques"]:
            for c in cv["critiques"]:
                L.append(f"### {_oneline(c['name'])}（{c['status_text']}）")
                L.append("")
                if c["answer"].strip():
                    L.append(demote_headings(c["answer"]).rstrip("\n"))
                    L.append("")
                elif c["error"]:
                    L.append(f"> 错误：{_oneline(c['error'])}")
                    L.append("")
                else:
                    L.append("（无评审内容）")
                    L.append("")
        else:
            L.append("（已跳过评审）" if cv["skip_critique"] else "（无评审记录）")
            L.append("")

    # --- 状态表 ---
    L.append("| 站点 | 状态 | 用时(秒) | 回答字数 | 截断 | 重试 | 来源数 |")
    L.append("|---|---|---|---|---|---|---|")
    for row in rows:
        L.append(
            "| {} | {} | {} | {} | {} | {} | {} |".format(
                _md_cell(row["name"]),
                _md_cell(row["status_label"]),
                _fmt_sec(row["elapsed"]),
                row["chars"],
                "是" if row["truncated"] else "否",
                row["retries"],
                len(row["sources"]),
            )
        )
    L.append("")

    # --- 自动速览 ---
    L.append("## 自动速览")
    L.append("")
    L.append(
        "> 以下统计由脚本自动计算：字数为去空白后的字符数；结构特征检测 Markdown 表格、代码围栏、"
        "列表标记；相似度为两两“字符 bigram 集合”的 Jaccard 系数（去空白、英文小写，0–1，越大越像）。"
        "**相似度高只表示用词相近，不等于语义一致**；语义共识/分歧、评分与结论由会话里的 agent 补充；"
        "下方「综合对比」的评分/共识/分歧为启发式规则统计，仅供对照，不代表回答正确。"
    )
    L.append("")
    L.append("- 统计：" + "；".join(_summary_parts(vw, counts)) + "。")
    L.append("")
    L.append("| 站点 | 字数 | 表格 | 代码 | 列表 |")
    L.append("|---|---|---|---|---|")
    for i, row in enumerate(rows):
        st = insights["structure"].get(keys[i], row["structure"])
        length = insights["lengths"].get(keys[i], row["chars"])
        L.append(
            "| {} | {} | {} | {} | {} |".format(
                _md_cell(row["name"]),
                length,
                "✅" if st["table"] else "—",
                "✅" if st["code"] else "—",
                "✅" if st["list"] else "—",
            )
        )
    L.append("")
    if names:
        L.append("**相似度矩阵（字符 bigram Jaccard）**")
        L.append("")
        L.append("| | " + " | ".join(_md_cell(n) for n in names) + " |")
        L.append("|---|" + "---|" * len(names))
        for i, nm in enumerate(names):
            cells = " | ".join(f"{insights['similarity'][i][j]:.3f}" for j in range(len(names)))
            L.append(f"| {_md_cell(nm)} | {cells} |")
        L.append("")
    if insights["pairs"]:
        L.append("**两两 Jaccard 相似度（从高到低）**")
        L.append("")
        for a, b, score in sorted(insights["pairs"], key=lambda x: (-x[2], x[0], x[1])):
            L.append(f"- {_oneline(a)} ↔ {_oneline(b)}：{score:.3f}")
        L.append("")
    elif names:
        L.append("- （只有一个站点，暂无两两比较）")
        L.append("")

    # --- 综合对比（v2.1 启发式评分 / 共识 / 分歧；全部标注「启发式」） ---
    if L and L[-1] != "":
        L.append("")
    comp_rows = _compare_rows(rows, insights)
    cons = insights.get("consensus") or []
    divs = insights.get("divergences") or []
    threshold = insights.get("threshold", 0)
    answered_n = sum(1 for row in rows if row["answer"].strip())
    L.append("## 综合对比")
    L.append("")
    L.append(
        "> **启发式**自动评分与要点抽取：评分按「字数 / 结构（表格·代码·列表）/ 结束原因 / 截断 / "
        "与其他站共享数字串」规则加权；共识与分歧由正则抽取中文关键词（停用词切分后的整段，过长的才"
        "退回词边界 n-gram；题干原词与序号不计）与阿拉伯数字串做跨站统计，分歧按（标签, 单位）分组、"
        "时间单位只在标签相同时比较。**只是规则统计，不是 NLP 语义理解，也不代表回答正确**；"
        "未命中不代表没有，结论请以各站原文为准。"
    )
    L.append("")
    L.append("### 评分表（启发式）")
    L.append("")
    L.append("| 站 | 分数 | 字数 | 表格 | 代码 | 结束原因 |")
    L.append("|---|---|---|---|---|---|")
    for item in comp_rows:
        L.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                _md_cell(item["name"]),
                item["score"],
                item["chars"],
                "✅" if item["has_table"] else "—",
                "✅" if item["has_code"] else "—",
                _md_cell(item["end_reason"] or "—"),
            )
        )
    L.append("")
    L.append(
        "> 评分口径：基准 50；字数 <80 字 -20、≥400 字 +10；表格 +5、代码 +5、列表 +3；"
        "end_reason 为 ok/stable +20；截断 -30；与其他站共享数字串按占比 0–15；总分 clamp 到 0–100。"
    )
    L.append("")
    L.append("### 共识要点（启发式）")
    L.append("")
    if cons:
        shown = 0
        for item in cons:
            if shown >= 12:
                break
            kind_txt = "关键词" if item.get("kind") == "keyword" else "数字串"
            L.append(
                f"- {kind_txt}「{_oneline(item.get('point'))}」："
                f"{len(item.get('sites') or [])} 站（{_consensus_sites_text(item)}）"
            )
            shown += 1
        if len(cons) > shown:
            L.append(f"- （共 {len(cons)} 条，此处仅列前 {shown} 条）")
        L.append("")
    else:
        if threshold:
            L.append(
                f"- （未检测到跨站共识要点：同一关键词/数字串需在至少 {threshold}/{len(rows)} 站"
                f"同时出现；当前 {answered_n} 站有正文）"
            )
        else:
            L.append("- （站点不足 2 个，无法统计共识）")
        L.append("")
    L.append("### 分歧提示（启发式）")
    L.append("")
    if divs:
        for item in divs:
            L.append(f"- {_oneline(item.get('point'))}：{_divergence_values_text(item)}")
    else:
        L.append("- （未检测到同单位/同标签数字冲突；不同表述未必都能识别，请对照各站原文核对）")
    L.append("")

    # --- 各站回答（固定 ## 站点名） ---
    L.append("---")
    L.append("")
    if cv:
        L.append("> 以下为第一阶段（phase1）各站初答，供对照最终答案。")
        L.append("")
    for row in rows:
        L.append(f"## {_oneline(row['name'])}")
        L.append("")
        st = row["status"]
        ans = row["answer"]
        if st != "ok":
            bits = []
            if row["end_reason"] and row["end_reason"] != "stable":
                bits.append(f"end_reason={row['end_reason']}")
            if row["truncated"]:
                bits.append("正文可能被截断")
            if row["busy_at_end"]:
                bits.append("保存时仍在生成")
            note = f"> {row['status_label']}"
            if bits:
                note += "（" + "，".join(bits) + "）"
            if row["error"]:
                note += f"：{_oneline(row['error'])}"
            L.append(note)
            L.append("")
        elif row["truncated"] or row["end_reason"] in ("busy_left",):
            L.append(f"> ⚠️ 注意：该站回答可能被截断（end_reason={row['end_reason']}）。")
            L.append("")
        if ans.strip():
            L.append(demote_headings(ans).rstrip("\n"))
            L.append("")
        else:
            if st == "ok":
                L.append("（该站状态为完成，但回答正文为空）")
            else:
                L.append("（未获取到回答正文）")
            L.append("")
        if row["url"]:
            href = _safe_href(row["url"])
            if href:
                L.append(f"- 原对话：<{href}>")
            else:
                L.append(f"- 原对话（非 http/https，按纯文本展示）：{_oneline(row['url'])}")
        if row["sources"]:
            L.append("")
            L.append("### 来源")
            L.append("")
            for src in row["sources"]:
                L.append(_md_source_line(src))
        if row["url"] or row["sources"]:
            L.append("")
        # 节尾状态注记：保证非 ok / 截断提示（含“截断”字样）始终出现在该站全部内容之后
        if st != "ok" or row["truncated"]:
            tail = f"> 该站状态：{row['status_label']}"
            if row["truncated"]:
                tail += "；正文可能被截断（截断标注为是）"
            if row["end_reason"] and row["end_reason"] != "stable":
                tail += f"；end_reason={row['end_reason']}"
            L.append(tail)
            L.append("")

    # --- 底部说明 ---
    L.append("---")
    L.append("")
    L.append(
        "> **说明**：本报告由 `report.py` 自动生成（纯本地、离线、不调用第五个 AI）。自动速览与综合对比只做"
        "统计与**启发式**规则抽取（字数、结构特征、字符 bigram 相似度、规则评分、关键词与数字串跨站频次）；"
        "**它们不做语义判断，评分/共识/分歧不代表回答正确**；语义共识/分歧与最终结论仍以会话里 agent "
        "阅读各站回答后的归纳为准。相似度高只表示用词与表达相近，不代表结论一致；"
        "部分站点回答可能含平台自身的寒暄或建议文字，请以各站原文为准。"
    )
    L.append("")
    return "\n".join(L).rstrip("\n") + "\n"


# ---------------------------------------------------------------------------
# HTML 渲染（自包含、安全转义、简单 Markdown -> HTML）
# ---------------------------------------------------------------------------

_DARK_VARS = """
--bg:#0f0e0c;
--bg-grad:radial-gradient(1100px 560px at 12% -8%, rgba(245,185,66,.11), transparent 62%), radial-gradient(900px 480px at 100% 0%, rgba(245,185,66,.055), transparent 58%);
--surface:#171512;
--surface-2:#1d1a16;
--surface-3:#25211b;
--border:#2b2620;
--border-strong:#3b342b;
--text:#efe9dc;
--text-2:#b9b1a1;
--text-3:#8a8274;
--amber:#f5b942;
--amber-strong:#ffd066;
--amber-dim:rgba(245,185,66,.13);
--amber-line:rgba(245,185,66,.38);
--ok:#8fd19e;
--bad:#ef7d6c;
--muted:#928b7d;
--code-bg:#0b0a09;
--code-text:#e9e2d3;
--shadow:0 18px 50px rgba(0,0,0,.42);
--r:16px;
"""

_LIGHT_VARS = """
--bg:#f6f1e6;
--bg-grad:radial-gradient(1100px 560px at 12% -8%, rgba(212,148,26,.16), transparent 62%), radial-gradient(900px 480px at 100% 0%, rgba(212,148,26,.07), transparent 58%);
--surface:#fffdf8;
--surface-2:#faf5ea;
--surface-3:#f1e9d8;
--border:#e4d9c3;
--border-strong:#d0c1a2;
--text:#29241c;
--text-2:#5c5446;
--text-3:#877f6f;
--amber:#b2740a;
--amber-strong:#9b6405;
--amber-dim:rgba(178,116,10,.12);
--amber-line:rgba(178,116,10,.42);
--ok:#23855a;
--bad:#bf4433;
--muted:#77705f;
--code-bg:#2a2620;
--code-text:#f2ecdf;
--shadow:0 14px 40px rgba(80,60,20,.12);
--r:16px;
"""

_VARS_CSS = (
    ":root{" + _DARK_VARS + "}"
    + ':root[data-theme="light"]{' + _LIGHT_VARS + "}"
    + '@media (prefers-color-scheme: light){:root:not([data-theme="dark"]){' + _LIGHT_VARS + "}}"
)

_SHARED_CSS = r"""
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background-color:var(--bg);background-image:var(--bg-grad);background-attachment:fixed;color:var(--text);font-family:var(--sans);font-size:15px;line-height:1.72;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:var(--amber);text-decoration:none;border-bottom:1px solid transparent;transition:border-color .15s,color .15s}
a:hover{border-bottom-color:var(--amber)}
img,svg{max-width:100%}
.wrap{max-width:1080px;margin:0 auto;padding:0 22px 64px}
@media(max-width:640px){.wrap{padding:0 14px 48px}}
.topbar{display:flex;align-items:center;justify-content:space-between;gap:10px 14px;padding:20px 0 12px;flex-wrap:wrap}
.brand{display:inline-flex;align-items:center;gap:9px;font-weight:700;font-size:17px;letter-spacing:.02em;color:var(--text)}
.hex{width:26px;height:26px;flex:none;color:var(--amber)}
.brand-sub{color:var(--text-2);font-weight:500;font-size:13px}
.top-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.ver{font-family:var(--mono);font-size:11px;color:var(--text-3);border:1px solid var(--border);border-radius:999px;padding:3px 10px;white-space:nowrap}
.btn{display:inline-flex;align-items:center;gap:5px;background:var(--surface-2);border:1px solid var(--border);color:var(--text-2);border-radius:999px;padding:5px 13px;font:inherit;font-size:12.5px;line-height:1.5;cursor:pointer;text-decoration:none;transition:border-color .15s,color .15s,background .15s;border-bottom-width:1px}
.btn:hover{border-color:var(--amber-line);color:var(--amber);background:var(--amber-dim)}
.hero{position:relative;overflow:hidden;background:linear-gradient(180deg,var(--surface-2),var(--surface));border:1px solid var(--border);border-radius:22px;padding:26px 28px 22px;box-shadow:var(--shadow)}
.hero::before{content:"";position:absolute;left:0;right:0;top:0;height:3px;background:linear-gradient(90deg,var(--amber),rgba(245,185,66,.05) 72%)}
.kicker{font-size:11.5px;color:var(--amber);letter-spacing:.16em;font-weight:700;text-transform:uppercase}
.hero h1{font-size:22px;line-height:1.55;margin:10px 0 16px;font-weight:700;overflow-wrap:anywhere;word-break:break-word}
@media(max-width:640px){.hero{padding:20px 16px 18px;border-radius:18px}.hero h1{font-size:18px}}
.meta-chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;line-height:1.5;color:var(--text-2);background:var(--surface-3);border:1px solid var(--border);border-radius:999px;padding:4px 11px}
.chip .k{color:var(--text-3);font-size:11.5px}
.chip b{color:var(--text);font-weight:600}
.chip.amber{border-color:var(--amber-line);background:var(--amber-dim)}
.chip.amber .k,.chip.amber b{color:var(--amber)}
.rawq{margin-top:12px;font-size:13px;color:var(--text-2);border-left:2px solid var(--border-strong);padding:3px 12px;line-height:1.75;overflow-wrap:anywhere}
.rawq .k{display:block;font-size:11px;color:var(--text-3);letter-spacing:.1em;margin-bottom:1px}
.footnote{margin-top:26px;border-top:1px dashed var(--border-strong);padding-top:16px;font-size:12.5px;color:var(--text-3);line-height:1.85}
.footnote p{margin:0 0 8px}
.footnote b{color:var(--text-2)}
.footnote code{font-family:var(--mono);font-size:.92em;background:var(--surface-3);border:1px solid var(--border);border-radius:4px;padding:0 4px;color:var(--amber)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--muted);flex:none}
.dot.ok{background:var(--ok);box-shadow:0 0 0 3px rgba(143,209,158,.15)}
.dot.warn{background:var(--amber);box-shadow:0 0 0 3px rgba(245,185,66,.15)}
.dot.bad{background:var(--bad);box-shadow:0 0 0 3px rgba(239,125,108,.15)}
.dot.muted{background:var(--muted)}
.badge{display:inline-flex;align-items:center;gap:5px;font-size:12px;line-height:1.5;border-radius:999px;padding:2px 10px;border:1px solid var(--border);background:var(--surface-3);color:var(--text-2);white-space:nowrap}
.badge.ok{color:var(--ok);border-color:rgba(143,209,158,.38);background:rgba(143,209,158,.1)}
.badge.warn{color:var(--amber);border-color:var(--amber-line);background:var(--amber-dim)}
.badge.bad{color:var(--bad);border-color:rgba(239,125,108,.38);background:rgba(239,125,108,.1)}
.badge.muted{color:var(--muted)}
.muted{color:var(--text-3)}
.dim{color:var(--text-3)}
"""

_REPORT_CSS = r"""
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}
@media(max-width:760px){.stats{grid-template-columns:repeat(2,1fr)}}
.stat{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:13px 16px 12px;min-width:0}
.stat .k{font-size:11.5px;color:var(--text-3);letter-spacing:.1em}
.stat .v{font-size:24px;font-weight:700;line-height:1.3;margin-top:2px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.stat .v small{font-size:12.5px;color:var(--text-3);font-weight:500;margin-left:2px}
.stat .v.amber{color:var(--amber)}
.stat .v.dimmed{color:var(--text-3)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:20px 22px 18px;margin:16px 0}
@media(max-width:640px){.card{padding:16px 14px 14px}}
.card h2{font-size:15.5px;font-weight:700;margin:0 0 12px;display:flex;align-items:center;gap:8px;letter-spacing:.01em}
.num{font-family:var(--mono);font-size:10.5px;color:var(--amber);background:var(--amber-dim);border:1px solid var(--amber-line);border-radius:6px;padding:1px 6px;font-weight:600;letter-spacing:.04em}
.table-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{padding:9px 12px;border-bottom:1px solid var(--border);text-align:left;vertical-align:middle}
th{color:var(--text-3);font-weight:600;font-size:11.5px;letter-spacing:.05em;white-space:nowrap}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover td{background:rgba(245,185,66,.045)}
th.num,td.num{text-align:right;font-family:var(--mono);font-size:12.5px;font-variant-numeric:tabular-nums;white-space:nowrap}
.status-table td:first-child{font-weight:600;white-space:nowrap}
.status-table td:first-child a{color:var(--text);border-bottom-color:var(--border)}
.status-table td:first-child a:hover{color:var(--amber);border-bottom-color:var(--amber)}
.insights-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);gap:20px;align-items:start}
@media(max-width:860px){.insights-grid{grid-template-columns:minmax(0,1fr);gap:16px}}
.insights h3{font-size:12.5px;color:var(--text-2);letter-spacing:.06em;font-weight:600;margin:0 0 8px}
.matrix td,.matrix th{text-align:center;font-family:var(--mono);font-size:12px;padding:7px 6px;white-space:nowrap}
.matrix th{font-family:var(--sans);font-size:12px}
.matrix td:first-child,.matrix th:first-child{text-align:left;font-family:var(--sans);font-size:12.5px;font-weight:600;color:var(--text);white-space:nowrap}
.matrix td.diag{color:var(--amber);font-weight:700;background:var(--amber-dim)}
.matrix td.hi{color:var(--amber);font-weight:700}
.pairs{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:7px}
.pair{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(36px,1fr) 46px;gap:8px;align-items:center;font-size:12.5px}
.pair .names{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--text-2)}
.pair .bar{height:7px;background:var(--surface-3);border-radius:99px;overflow:hidden;border:1px solid var(--border);min-width:36px}
.pair .bar i{display:block;height:100%;background:linear-gradient(90deg,var(--amber),var(--amber-strong));border-radius:99px}
.pair .score{font-family:var(--mono);font-size:12px;text-align:right;color:var(--text);font-variant-numeric:tabular-nums}
.note{font-size:12.5px;color:var(--text-3);line-height:1.8;margin:12px 0 0}
.site-nav{display:flex;flex-wrap:wrap;gap:8px;margin:22px 0 4px}
.site-nav a{display:inline-flex;align-items:center;gap:7px;background:var(--surface);border:1px solid var(--border);border-radius:999px;padding:6px 13px;font-size:12.5px;line-height:1.5;color:var(--text-2)}
.site-nav a:hover{border-color:var(--amber-line);color:var(--amber);background:var(--amber-dim)}
.answers-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin:20px 0 8px}
.answers-head h2{font-size:16px;font-weight:700;margin:0}
.answer{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);margin:12px 0;overflow:hidden;scroll-margin-top:14px}
.answer>summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:9px;flex-wrap:wrap;padding:14px 20px;user-select:none;transition:background .15s}
.answer>summary::-webkit-details-marker{display:none}
.answer>summary:hover{background:rgba(245,185,66,.04)}
.answer[open]>summary{border-bottom:1px solid var(--border)}
.answer .site-name{font-size:16px;font-weight:700}
.answer .sum-meta{color:var(--text-3);font-size:12.5px;font-family:var(--mono);font-variant-numeric:tabular-nums}
.answer .chev{margin-left:auto;color:var(--text-3);font-size:11px;transform:rotate(-90deg);transition:transform .18s}
.answer[open] .chev{transform:rotate(0)}
@media(max-width:640px){.answer>summary{padding:12px 14px;gap:7px}}
.answer-body{padding:18px 22px 6px;font-size:15px;line-height:1.86;color:var(--text);overflow-wrap:anywhere;word-break:break-word}
@media(max-width:640px){.answer-body{padding:14px 14px 4px;font-size:14.5px}}
.answer-body> :first-child{margin-top:0}
.answer-body> :last-child{margin-bottom:0}
.answer-body p{margin:0 0 .9em}
.answer-body h4{margin:1.15em 0 .45em;font-size:15.5px;color:var(--amber);font-weight:700;line-height:1.55}
.answer-body ul,.answer-body ol{margin:.15em 0 .95em;padding-left:1.55em}
.answer-body li{margin:.28em 0}
.answer-body li::marker{color:var(--amber)}
.answer-body strong{color:var(--text);font-weight:700}
.answer-body code{font-family:var(--mono);font-size:.87em;background:var(--surface-3);border:1px solid var(--border);border-radius:5px;padding:.06em .36em;color:var(--amber)}
.answer-body pre{background:var(--code-bg);color:var(--code-text);border:1px solid var(--border-strong);border-radius:12px;padding:14px 16px;overflow-x:auto;font-size:12.5px;line-height:1.7;margin:.7em 0 1em;-webkit-overflow-scrolling:touch}
.answer-body pre code{background:none;border:0;padding:0;color:inherit;font-size:inherit}
.answer-body table{width:auto;min-width:40%;max-width:100%;margin:.6em 0 1em;font-size:13px}
.answer-body table th,.answer-body table td{border:1px solid var(--border);padding:7px 11px;white-space:normal}
.answer-body table th{background:var(--surface-3);color:var(--text);font-size:12.5px}
.answer-body .table-wrap{margin:.6em 0 1em}
.answer-body .table-wrap table{margin:0}
.answer-body blockquote{margin:.6em 0 1em;padding:8px 14px;border-left:3px solid var(--amber);background:var(--amber-dim);border-radius:0 10px 10px 0;color:var(--text-2)}
.answer-body hr{border:0;border-top:1px solid var(--border);margin:1.1em 0}
.answer-body a{overflow-wrap:anywhere}
.answer-foot{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;padding:10px 22px 16px;font-size:12.5px;color:var(--text-2)}
@media(max-width:640px){.answer-foot{padding:9px 14px 14px}}
.link-btn{display:inline-flex;align-items:center;gap:5px;background:var(--surface-3);border:1px solid var(--border);border-radius:999px;padding:4px 12px;color:var(--text);font-size:12.5px;line-height:1.6}
.link-btn:hover{border-color:var(--amber-line);color:var(--amber);background:var(--amber-dim)}
.sources-wrap{flex-basis:100%;min-width:0;margin-top:4px}
.sources-title{font-size:11.5px;color:var(--text-3);letter-spacing:.12em;font-weight:600;margin-bottom:5px}
.sources{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px;font-size:13px}
.sources li{display:flex;gap:7px;align-items:flex-start;min-width:0}
.sources .src-idx{color:var(--amber);font-family:var(--mono);font-size:10.5px;padding-top:3px;flex:none}
.sources a{overflow-wrap:anywhere}
.notice{border-radius:12px;padding:10px 14px;font-size:13.5px;line-height:1.7;margin:0 0 14px;border:1px solid var(--border);background:var(--surface-2);color:var(--text-2)}
.notice.warn{border-color:var(--amber-line);background:var(--amber-dim);color:var(--text)}
.notice.bad{border-color:rgba(239,125,108,.42);background:rgba(239,125,108,.09);color:var(--text)}
.yes{color:var(--amber);font-weight:700}
.compare-stats{margin-top:10px}
.compare-list{margin:8px 0 0;padding-left:20px;font-size:13.5px;line-height:1.85}
.compare-list li{margin:2px 0;color:var(--text-2);overflow-wrap:anywhere}
.compare-list li b{color:var(--text)}
"""

_BOARD_CSS = r"""
.board-hero .hero-sub{margin:0;color:var(--text-2);font-size:13.5px}
.board-grid{display:flex;flex-direction:column;gap:14px;margin-top:16px}
.run-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:18px 22px 16px;box-shadow:var(--shadow);transition:border-color .15s}
.run-card:hover{border-color:var(--amber-line)}
@media(max-width:640px){.run-card{padding:15px 14px 13px}}
.run-top{display:flex;align-items:center;gap:6px 10px;flex-wrap:wrap;font-size:12px;color:var(--text-3);margin-bottom:6px}
.run-time{font-family:var(--mono);font-size:12px;color:var(--text-2);font-variant-numeric:tabular-nums}
.run-mode{border:1px solid var(--border);border-radius:999px;padding:1px 9px;background:var(--surface-3);font-size:11.5px}
.run-tag{color:var(--amber);background:var(--amber-dim);border:1px solid var(--amber-line);border-radius:999px;padding:1px 9px;font-size:11.5px}
.run-dir{margin-left:auto;font-family:var(--mono);font-size:11px;color:var(--text-3)}
.run-q{display:block;color:var(--text);border-bottom:0}
.run-q:hover{color:var(--amber);border-bottom:0}
.run-q h2{font-size:16px;line-height:1.6;font-weight:600;margin:0 0 10px;overflow-wrap:anywhere}
.run-meta{display:flex;align-items:center;gap:6px 14px;flex-wrap:wrap;font-size:12.5px;color:var(--text-2);margin-bottom:10px}
.run-ok{display:inline-flex;align-items:center;gap:5px;font-weight:700;border-radius:999px;padding:2px 10px;font-size:12px;border:1px solid var(--border);background:var(--surface-3)}
.run-ok.ok{color:var(--ok);border-color:rgba(143,209,158,.38);background:rgba(143,209,158,.1)}
.run-ok.warn{color:var(--amber);border-color:var(--amber-line);background:var(--amber-dim)}
.run-ok.bad{color:var(--bad);border-color:rgba(239,125,108,.38);background:rgba(239,125,108,.1)}
.run-sites{display:flex;flex-wrap:wrap;gap:6px 8px;margin-bottom:12px}
.site-pill{display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--text-2);background:var(--surface-2);border:1px solid var(--border);border-radius:999px;padding:3px 10px}
.run-actions{display:flex;flex-wrap:wrap;gap:8px}
.empty{background:var(--surface);border:1px dashed var(--border-strong);border-radius:22px;padding:46px 24px;text-align:center;margin:16px 0}
.empty-hex{width:52px;height:52px;margin:0 auto 12px;color:var(--amber);opacity:.85}
.empty h2{font-size:18px;margin:0 0 8px}
.empty p{color:var(--text-2);font-size:13.5px;margin:4px 0}
.empty .empty-sub{color:var(--text-3);font-size:12.5px}
.empty code{font-family:var(--mono);background:var(--surface-3);border:1px solid var(--border);border-radius:5px;padding:1px 6px;color:var(--amber);font-size:12px}
"""

_THEME_JS = r"""
(function(){
  try{
    var root=document.documentElement;
    var tb=document.getElementById('theme-toggle');
    var isLight=function(){var c=root.getAttribute('data-theme');if(c==='light')return true;if(c==='dark')return false;return !!(window.matchMedia&&window.matchMedia('(prefers-color-scheme: light)').matches);};
    var sync=function(){if(tb){tb.textContent=isLight()?'深色':'浅色';}};
    try{var saved=localStorage.getItem('cloudnest-theme');if(saved==='light'||saved==='dark'){root.setAttribute('data-theme',saved);}}catch(e){}
    sync();
    if(tb){tb.addEventListener('click',function(){
      var next=isLight()?'dark':'light';
      root.setAttribute('data-theme',next);
      try{localStorage.setItem('cloudnest-theme',next);}catch(e){}
      sync();
    });}
    var all=document.getElementById('expand-all');
    if(all){
      var getDs=function(){return Array.prototype.slice.call(document.querySelectorAll('details.answer'));};
      all.addEventListener('click',function(){
        var ds=getDs();
        var anyClosed=ds.some(function(d){return !d.open;});
        ds.forEach(function(d){d.open=anyClosed;});
        all.textContent=anyClosed?'折叠全部回答':'展开全部回答';
      });
    }
  }catch(e){}
})();
"""

_HEX_SVG = (
    '<svg class="hex" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<path d="M12 2.1 20.6 7v10L12 21.9 3.4 17V7L12 2.1Z" stroke="currentColor" '
    'stroke-width="1.7" fill="rgba(245,185,66,.14)"/>'
    '<path d="M12 7.1 16.6 9.8v4.4L12 16.9l-4.6-2.7V9.8L12 7.1Z" fill="currentColor"/>'
    "</svg>"
)


def _esc(value) -> str:
    """HTML 文本/属性转义。"""
    return _html.escape(_text(value), quote=True)


def _inline_md(raw) -> str:
    """安全的行内 Markdown：先整体转义，再仅插入已知标签（`code`、链接、**粗体**）。"""
    s = _html.escape(_text(raw).replace("\x00", ""), quote=True)
    tokens = []

    def stash(fragment: str) -> str:
        tokens.append(fragment)
        return "\x00" + str(len(tokens) - 1) + "\x00"

    # 行内代码（先保护，内部不再做粗体/链接处理）
    s = re.sub(r"`([^`\n]+)`", lambda m: stash("<code>" + m.group(1) + "</code>"), s)

    def _link(m):
        label, url = m.group(1), m.group(2)
        raw_url = _html.unescape(url).strip()
        if not _SAFE_URL_RE.match(raw_url):
            return m.group(0)
        href = _html.escape(raw_url, quote=True)
        return stash('<a href="' + href + '" target="_blank" rel="noopener noreferrer">'
                     + label + "</a>")

    s = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", _link, s)
    s = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", s)
    for _ in range(6):
        new = re.sub(r"\x00(\d+)\x00", lambda m: tokens[int(m.group(1))], s)
        if new == s:
            break
        s = new
    return s


def _split_table_cells(line: str) -> list:
    """拆 Markdown 表格行为单元格；兼容“| | 表头 |”这种首格为空的外层残留。"""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    cells = [c.strip() for c in s.split("|")]
    if len(cells) > 1 and cells[0] == "":
        cells = cells[1:]
    if len(cells) > 1 and cells[-1] == "":
        cells = cells[:-1]
    return cells


def _is_sep_row(cells: list) -> bool:
    return bool(cells) and all(_TABLE_SEP_CELL_RE.match(c) for c in cells)


def _looks_like_table_row(line: str) -> bool:
    if "|" not in line:
        return False
    return len(_split_table_cells(line)) >= 2


def _table_html(rows: list) -> str:
    """把二维单元格列表渲染为安全的 <table>（首行作表头）。"""
    if not rows:
        return ""
    ncol = max(len(r) for r in rows)

    def cells(row, tag):
        padded = row + [""] * (ncol - len(row))
        return "".join(f"<{tag}>{_inline_md(c)}</{tag}>" for c in padded)

    head = "<tr>" + cells(rows[0], "th") + "</tr>"
    body = "".join("<tr>" + cells(r, "td") + "</tr>" for r in rows[1:])
    inner = "<thead>" + head + "</thead>" + (("<tbody>" + body + "</tbody>") if body else "")
    return '<div class="table-wrap"><table>' + inner + "</table></div>"


def _render_answer_html(text) -> str:
    """把回答文本安全地渲染为 HTML（支持标题/段落/列表/表格/代码块/引用/粗体/行内代码/链接）。

    原始文本全部先转义再插入标签；不执行脚本、不注入原始 HTML。
    """
    text = demote_headings(text)
    lines = text.splitlines()
    n = len(lines)
    out = []
    para = []
    list_buf = None  # [tag, [items...]]

    def flush_para():
        nonlocal para
        if para:
            out.append("<p>" + "<br>".join(_inline_md(x) for x in para) + "</p>")
            para = []

    def flush_list():
        nonlocal list_buf
        if list_buf:
            tag, items = list_buf
            out.append(f"<{tag}>" + "".join(f"<li>{_inline_md(it)}</li>" for it in items)
                       + f"</{tag}>")
            list_buf = None

    i = 0
    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 代码围栏
        if _fence_open(line):
            flush_para()
            flush_list()
            ch = _fence_char(line)
            i += 1
            code_lines = []
            while i < n:
                if _fence_close(lines[i], ch):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            code = _html.escape("\n".join(code_lines), quote=False)
            out.append("<pre><code>" + code + "</code></pre>")
            continue

        if not stripped:
            flush_para()
            flush_list()
            i += 1
            continue

        # 表格块：连续含 | 的行（至少 2 行且首行至少两格）
        if _looks_like_table_row(line):
            j = i
            block = []
            while j < n and _looks_like_table_row(lines[j]):
                block.append(lines[j])
                j += 1
            if len(block) >= 2:
                flush_para()
                flush_list()
                rows = []
                for b in block:
                    cells = _split_table_cells(b)
                    if _is_sep_row(cells):
                        continue
                    rows.append(cells)
                if rows:
                    out.append(_table_html(rows))
                i = j
                continue

        # 标题（demote 后基本是 ####；1–6 级统一按 h4 展示）
        mh = re.match(r"^(#{1,6})[ \t]+(.*)$", line)
        if mh:
            flush_para()
            flush_list()
            out.append("<h4>" + _inline_md(mh.group(2)) + "</h4>")
            i += 1
            continue

        # 引用块
        mq = _BLOCKQUOTE_RE.match(line)
        if mq:
            flush_para()
            flush_list()
            q_lines = []
            while i < n:
                m2 = _BLOCKQUOTE_RE.match(lines[i])
                if not m2:
                    break
                q_lines.append(m2.group(1))
                i += 1
            out.append("<blockquote>" + "<br>".join(_inline_md(q) for q in q_lines) + "</blockquote>")
            continue

        # 分隔线
        if _HR_RE.match(line):
            flush_para()
            flush_list()
            out.append("<hr>")
            i += 1
            continue

        # 列表
        m_ul = _UL_RE.match(line)
        m_ol = _OL_RE.match(line) if not m_ul else None
        if m_ul or m_ol:
            flush_para()
            tag = "ul" if m_ul else "ol"
            if list_buf is None or list_buf[0] != tag:
                flush_list()
                list_buf = [tag, []]
            list_buf[1].append((m_ul or m_ol).group(1))
            i += 1
            continue

        # 普通段落行（保留换行：段落内用 <br>）
        para.append(line)
        i += 1

    flush_para()
    flush_list()
    return "\n".join(out)


def render_html(data) -> str:
    """渲染自包含 HTML 报告（result.html）：内联 CSS/JS，无外链依赖。"""
    vw = _view(data)
    rows = vw["rows"]
    raw = vw["raw"]
    insights = compute_insights(raw, question=_real_question(data, vw))
    keys = [_site_key(r, i) for i, r in enumerate(raw)]
    names = [row["name"] for row in rows]
    counts = _status_counts(rows)
    trunc_n = sum(1 for r in rows if r["truncated"])
    total_chars = sum(r["chars"] for r in rows)
    te = vw["total_elapsed"]
    E = _esc
    comp_rows = _compare_rows(rows, insights)
    cons = insights.get("consensus") or []
    divs = insights.get("divergences") or []
    threshold = insights.get("threshold", 0)
    answered_n = sum(1 for row in rows if row["answer"].strip())

    P = []
    P.append("<!doctype html>")
    P.append('<html lang="zh-CN">')
    P.append("<head>")
    P.append('<meta charset="utf-8">')
    P.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    P.append('<meta name="color-scheme" content="dark light">')
    P.append(f"<title>云巢智协 · {E(vw['time'])} 圆桌结果</title>")
    P.append("<style>" + _VARS_CSS + _SHARED_CSS + _REPORT_CSS + "</style>")
    P.append("</head>")
    P.append("<body>")
    P.append('<div class="wrap">')

    # 顶栏
    ver_txt = (f"云巢智协 {vw['hive_version']} · schema v{vw['schema_version']}"
               if vw["hive_version"] else "旧版数据 · 兼容渲染")
    P.append('<header class="topbar">')
    P.append(f'<div class="brand">{_HEX_SVG} 云巢智协 <span class="brand-sub">· 云AI江湖</span></div>')
    P.append('<div class="top-actions">')
    P.append(f'<span class="ver">{E(ver_txt)}</span>')
    P.append('<a class="btn" href="../board.html">历史看板</a>')
    P.append('<button class="btn" id="theme-toggle" type="button" title="切换深色/浅色">深浅色</button>')
    P.append("</div>")
    P.append("</header>")

    # Hero：问题 + 元信息
    chips = []
    chips.append(f'<span class="chip"><span class="k">时间</span><b>{E(vw["time"])}</b></span>')
    if vw["mode"] != "ask" or vw["parent"]:
        mode_txt = MODE_LABEL.get(vw["mode"], vw["mode"])
        chips.append(f'<span class="chip"><span class="k">模式</span><b>{E(mode_txt)}</b></span>')
        if vw["parent"]:
            chips.append(f'<span class="chip"><span class="k">父轮次</span><b>{E(vw["parent"])}</b></span>')
    chips.append(f'<span class="chip"><span class="k">总用时</span><b>{E(_fmt_sec(te))} 秒</b></span>')
    chips.append(f'<span class="chip amber"><span class="k">成功</span><b>{vw["ok"]}/{vw["total"]}</b></span>')
    if vw["tag"]:
        chips.append(f'<span class="chip"><span class="k">标签</span><b>{E(vw["tag"])}</b></span>')
    if vw["template"]:
        chips.append(f'<span class="chip"><span class="k">模板</span><b>{E(vw["template"])}</b></span>')
    if vw["retried_at"]:
        chips.append(f'<span class="chip"><span class="k">补跑</span><b>{E(vw["retried_at"])}</b></span>')
    if trunc_n:
        chips.append(f'<span class="chip"><span class="k">截断</span><b>{trunc_n} 站</b></span>')
    rawq_html = ""
    if vw["raw_question"] and vw["raw_question"] != vw["question"]:
        rawq_html = f'<div class="rawq"><span class="k">原题</span>{E(vw["raw_question"])}</div>'
    parent_html = ""
    if vw["parent_question"]:
        parent_html = f'<div class="rawq"><span class="k">上一轮问题</span>{E(vw["parent_question"])}</div>'
    P.append('<section class="hero">')
    P.append('<div class="kicker">本轮问题</div>')
    P.append(f"<h1>{E(vw['question'])}</h1>")
    P.append('<div class="meta-chips">' + "".join(chips) + "</div>")
    P.append(rawq_html + parent_html)
    P.append("</section>")

    # v2.1 converge：最终答案卡片（首屏；各站初答来自 phase1.results，单独展示）
    cv = vw["converge"]
    if cv:
        P.append('<section class="card" id="final-answer">')
        P.append('<h2><span class="num">★</span>最终答案（协同收敛）</h2>')
        fin_bits = []
        if cv["main_site_name"]:
            fin_bits.append(("主站", cv["main_site_name"]))
        if cv["judge"]:
            fin_bits.append(("评审指定站", cv["judge_name"]))
        if cv["skip_critique"]:
            fin_bits.append(("评审", "跳过（--skip-critique）"))
        if fin_bits:
            P.append('<div class="meta-chips" style="margin:0 0 10px">' + "".join(
                f'<span class="chip"><span class="k">{E(k)}</span><b>{E(v)}</b></span>'
                for k, v in fin_bits) + "</div>")
        final = cv["final"]
        if final:
            fb = []
            if final["name"]:
                fb.append(f"定稿站：{final['name']}")
            fb.append(f"状态：{final['status_label']}")
            if final["degraded"]:
                fb.append("degraded（降级：沿用主站初答）")
            if final["end_reason"] and final["end_reason"] != "stable":
                fb.append(f"end_reason={final['end_reason']}")
            kind = "bad" if final["status"] not in ("ok", "stable") else ("warn" if final["degraded"] else "")
            P.append(f'<div class="notice {kind}">{E("；".join(fb))}</div>')
            if final["answer"].strip():
                P.append('<div class="md">' + _render_answer_html(final["answer"]) + "</div>")
            else:
                P.append('<div class="notice warn">未获取到最终答案正文。</div>')
        else:
            P.append('<div class="notice warn">未记录 final 字段（旧数据或生成中断）。</div>')
        P.append("</section>")

    # 统计卡
    ok_cls = "amber" if (vw["total"] > 0 and vw["ok"] == vw["total"]) else ""
    P.append('<section class="stats">')
    P.append(f'<div class="stat"><div class="k">成功站点</div><div class="v {ok_cls}">{vw["ok"]}<small>/ {vw["total"]}</small></div></div>')
    P.append(f'<div class="stat"><div class="k">整轮用时</div><div class="v">{E(_fmt_sec(te))}<small>秒</small></div></div>')
    P.append(f'<div class="stat"><div class="k">回答总字数</div><div class="v">{total_chars}<small>字</small></div></div>')
    P.append(f'<div class="stat"><div class="k">截断站点</div><div class="v {"dimmed" if trunc_n == 0 else ""}">{trunc_n}<small>站</small></div></div>')
    P.append("</section>")

    # v2.1 首屏汇总卡片（启发式综合）
    if comp_rows:
        avg = sum(int(c["score"]) for c in comp_rows) / len(comp_rows)
        top = max(comp_rows, key=lambda c: (int(c["score"]), int(c["chars"]), -comp_rows.index(c)))
        top_score = str(top["score"])
        top_name = _shorten(top["name"], 14)
    else:
        avg = 0.0
        top_score = "—"
        top_name = "—"
    div_cls = "amber" if divs else "dimmed"
    P.append('<section class="stats compare-stats" aria-label="启发式综合汇总">')
    P.append(f'<div class="stat"><div class="k">平均分 · 启发式</div><div class="v">{avg:.1f}<small>分</small></div></div>')
    P.append(f'<div class="stat"><div class="k">最高分 · {E(top_name)}</div><div class="v amber">{E(top_score)}<small>分</small></div></div>')
    P.append(f'<div class="stat"><div class="k">共识要点 · 启发式</div><div class="v">{len(cons)}<small>条</small></div></div>')
    P.append(f'<div class="stat"><div class="k">分歧提示 · 启发式</div><div class="v {div_cls}">{len(divs)}<small>处</small></div></div>')
    P.append("</section>")

    # 状态表
    P.append('<section class="card">')
    P.append('<h2><span class="num">01</span>各站状态</h2>')
    if rows:
        P.append('<div class="table-wrap"><table class="status-table"><thead><tr>'
                 '<th>站点</th><th>状态</th><th class="num">用时(秒)</th><th class="num">回答字数</th>'
                 '<th>截断</th><th class="num">重试</th><th class="num">来源数</th></tr></thead><tbody>')
        for row in rows:
            cls = _STATUS_CLASS.get(row["status"], "muted")
            trunc_cell = "是" if row["truncated"] else '<span class="dim">否</span>'
            P.append(
                f'<tr><td><a href="#{row["anchor"]}">{E(row["name"])}</a></td>'
                f'<td><span class="badge {cls}">{E(row["status_label"])}</span></td>'
                f'<td class="num">{E(_fmt_sec(row["elapsed"]))}</td>'
                f'<td class="num">{row["chars"]}</td>'
                f'<td>{trunc_cell}</td>'
                f'<td class="num">{row["retries"]}</td>'
                f'<td class="num">{len(row["sources"])}</td></tr>'
            )
        P.append("</tbody></table></div>")
    else:
        P.append('<p class="note">本次结果里没有站点记录。</p>')
    P.append("</section>")

    # 自动速览
    P.append('<section class="card insights">')
    P.append('<h2><span class="num">02</span>自动速览</h2>')
    P.append('<p class="note" style="margin-top:0">统计：' + E("；".join(_summary_parts(vw, counts)) + "。") + "</p>")
    P.append('<div class="insights-grid">')
    # 左：结构
    P.append("<div>")
    P.append("<h3>字数与结构特征</h3>")
    if rows:
        P.append('<div class="table-wrap"><table><thead><tr><th>站点</th><th class="num">字数</th><th>表格</th><th>代码</th><th>列表</th></tr></thead><tbody>')
        for i, row in enumerate(rows):
            st = insights["structure"].get(keys[i], row["structure"])
            length = insights["lengths"].get(keys[i], row["chars"])
            mark = lambda flag: '<span class="yes">✓</span>' if flag else '<span class="dim">—</span>'
            P.append(f'<tr><td>{E(row["name"])}</td><td class="num">{length}</td>'
                     f'<td>{mark(st["table"])}</td><td>{mark(st["code"])}</td><td>{mark(st["list"])}</td></tr>')
        P.append("</tbody></table></div>")
    else:
        P.append('<p class="note">没有可统计的回答。</p>')
    P.append("</div>")
    # 右：相似度矩阵 + 两两
    P.append("<div>")
    P.append("<h3>相似度矩阵（字符 bigram Jaccard）</h3>")
    if names:
        P.append('<div class="table-wrap"><table class="matrix"><thead><tr><th></th>'
                 + "".join(f"<th>{E(nm)}</th>" for nm in names) + "</tr></thead><tbody>")
        for i, nm in enumerate(names):
            cells = []
            for j in range(len(names)):
                score = insights["similarity"][i][j]
                if i == j:
                    cells.append(f'<td class="diag">{score:.3f}</td>')
                else:
                    alpha = 0.04 + 0.26 * max(0.0, min(1.0, score))
                    cls = "hi" if score >= 0.5 else ""
                    cells.append(f'<td class="{cls}" style="background:rgba(245,185,66,{alpha:.3f})">{score:.3f}</td>')
            P.append(f"<tr><td>{E(nm)}</td>" + "".join(cells) + "</tr>")
        P.append("</tbody></table></div>")
    else:
        P.append('<p class="note">没有可比较的回答。</p>')
    if insights["pairs"]:
        P.append('<h3 style="margin-top:16px">两两 Jaccard 相似度（从高到低）</h3>')
        P.append('<ul class="pairs">')
        for a, b, score in sorted(insights["pairs"], key=lambda x: (-x[2], x[0], x[1])):
            pct = max(0.0, min(100.0, score * 100.0))
            P.append(f'<li class="pair"><span class="names" title="{E(a)} ↔ {E(b)}">{E(a)} ↔ {E(b)}</span>'
                     f'<span class="bar"><i style="width:{pct:.1f}%"></i></span>'
                     f'<span class="score">{score:.3f}</span></li>')
        P.append("</ul>")
    elif names:
        P.append('<p class="note">只有一个站点，暂无两两比较。</p>')
    P.append("</div>")
    P.append("</div>")  # insights-grid
    P.append('<p class="note">相似度为去空白、英文小写后的字符 bigram 集合 Jaccard（0–1）：'
             '越高只说明用词与表达越接近，<b>不代表语义结论一致</b>。语义共识/分歧、评分与结论由会话里的 agent 补充；'
             '下方「综合对比」的评分/共识/分歧为<b>启发式</b>规则统计，仅供对照，不代表回答正确。</p>')
    P.append("</section>")

    # 综合对比（v2.1 启发式评分 / 共识 / 分歧；全部标注「启发式」）
    P.append('<section class="card compare" id="compare">')
    P.append('<h2><span class="num">03</span>综合对比'
             '<span class="badge warn" style="margin-left:8px;font-size:11px">启发式</span></h2>')
    P.append('<p class="note" style="margin-top:0"><b>启发式</b>自动评分与要点抽取：评分按「字数 / 结构（表格·代码·列表）/ '
             '结束原因 / 截断 / 与其他站共享数字串」规则加权；共识与分歧由正则抽取中文关键词（停用词切分后的整段，'
             '过长的才退回词边界 n-gram；题干原词与序号不计）与阿拉伯数字串做跨站统计，分歧按（标签, 单位）分组、'
             '时间单位只在标签相同时比较。<b>只是规则统计，不是 NLP 语义理解，也不代表回答正确</b>；未命中不代表没有，'
             '结论请以各站原文为准。</p>')
    P.append('<h3>评分表（启发式）</h3>')
    if comp_rows:
        P.append('<div class="table-wrap"><table><thead><tr><th>站</th><th class="num">分数</th><th class="num">字数</th>'
                 '<th>表格</th><th>代码</th><th>结束原因</th></tr></thead><tbody>')
        for item in comp_rows:
            cell = lambda flag: '<span class="yes">✓</span>' if flag else '<span class="dim">—</span>'
            P.append(f'<tr><td>{E(item["name"])}</td><td class="num"><b>{item["score"]}</b></td>'
                     f'<td class="num">{item["chars"]}</td><td>{cell(item["has_table"])}</td>'
                     f'<td>{cell(item["has_code"])}</td><td>{E(item["end_reason"] or "—")}</td></tr>')
        P.append("</tbody></table></div>")
    else:
        P.append('<p class="note">没有可评分的回答。</p>')
    P.append('<p class="note">评分口径：基准 50；字数 &lt;80 字 -20、≥400 字 +10；表格 +5、代码 +5、列表 +3；'
             'end_reason 为 ok/stable +20；截断 -30；与其他站共享数字串按占比 0–15；总分 clamp 到 0–100。</p>')
    P.append('<h3 style="margin-top:16px">共识要点（启发式）</h3>')
    if cons:
        P.append('<ul class="compare-list">')
        for item in cons[:12]:
            kind_txt = "关键词" if item.get("kind") == "keyword" else "数字串"
            P.append(f'<li><b>{kind_txt}「{E(_oneline(item.get("point")))}」</b>：'
                     f'{len(item.get("sites") or [])} 站（{E(_consensus_sites_text(item))}）</li>')
        P.append("</ul>")
        if len(cons) > 12:
            P.append(f'<p class="note">共 {len(cons)} 条，此处仅列前 12 条。</p>')
    else:
        if threshold:
            P.append(f'<p class="note">未检测到跨站共识要点：同一关键词/数字串需在至少 {threshold}/{len(rows)} 站同时出现；'
                     f'当前 {answered_n} 站有正文。</p>')
        else:
            P.append('<p class="note">站点不足 2 个，无法统计共识。</p>')
    P.append('<h3 style="margin-top:16px">分歧提示（启发式）</h3>')
    if divs:
        P.append('<ul class="compare-list">')
        for item in divs:
            P.append(f'<li><b>{E(_oneline(item.get("point")))}</b>：{E(_divergence_values_text(item))}</li>')
        P.append("</ul>")
    else:
        P.append('<p class="note">未检测到同单位/同标签数字冲突；不同表述未必都能识别，请对照各站原文核对。</p>')
    P.append("</section>")

    # 评审意见（v2.1 converge）：各站对主站初答的评审原文
    if cv and cv["critiques"]:
        P.append('<section class="card" id="critiques">')
        P.append('<h2><span class="num">04</span>评审意见</h2>')
        P.append('<p class="note" style="margin-top:0">各站对主站初答的评审原文；失败/跳过会标注状态与原因。</p>')
        for c in cv["critiques"]:
            ccls = "ok" if c["status"] == "ok" else ("muted" if c["status"] == "skipped" else "bad")
            P.append(f'<details class="answer" open><summary><span class="site-name">{E(c["name"])}</span>'
                     f'<span class="badge {ccls}">{E(c["status_text"])}</span><span class="chev">▾</span></summary>'
                     f'<div class="answer-body">')
            if c["answer"].strip():
                P.append('<div class="md">' + _render_answer_html(c["answer"]) + "</div>")
            elif c["error"]:
                P.append(f'<div class="notice bad">错误：{E(c["error"])}</div>')
            else:
                P.append('<div class="notice">无评审内容。</div>')
            P.append("</div></details>")
        P.append("</section>")

    # 站点导航 + 回答
    if rows:
        nav = []
        for row in rows:
            cls = _STATUS_CLASS.get(row["status"], "muted")
            nav.append(f'<a href="#{row["anchor"]}"><span class="dot {cls}"></span>'
                       f'{E(row["name"])} · {E(status_text(row["status"]))}</a>')
        P.append('<nav class="site-nav" aria-label="站点导航">' + "".join(nav) + "</nav>")
    P.append('<div class="answers-head"><h2>' + ("各站初答（phase1）" if cv else "各站回答") + '</h2>'
             + ('<button class="btn" id="expand-all" type="button">折叠全部回答</button>' if rows else "")
             + "</div>")

    for row in rows:
        st = row["status"]
        cls = _STATUS_CLASS.get(st, "muted")
        label = row["status_label"]
        body = []
        if st != "ok":
            bits = []
            if row["end_reason"] and row["end_reason"] != "stable":
                bits.append(f"end_reason: {row['end_reason']}")
            if row["truncated"]:
                bits.append("正文可能被截断")
            if row["busy_at_end"]:
                bits.append("保存时仍在生成")
            detail = "（" + "，".join(bits) + "）" if bits else ""
            msg = f"{label}{detail}"
            if row["error"]:
                msg += f"：{row['error']}"
            kind = "bad" if st in ("error", "nav_error", "blocked", "ready_timeout", "not_logged_in") else "warn"
            body.append(f'<div class="notice {kind}">{E(msg)}</div>')
        elif row["truncated"] or row["end_reason"] in ("busy_left",):
            body.append(f'<div class="notice warn">⚠️ 注意：该站回答可能被截断（end_reason: {E(row["end_reason"])}）。</div>')

        if row["answer"].strip():
            body.append('<div class="md">' + _render_answer_html(row["answer"]) + "</div>")
        else:
            if st == "ok":
                body.append('<div class="notice warn">该站状态为完成，但回答正文为空。</div>')
            else:
                body.append('<div class="notice">未获取到回答正文，详见上方状态与错误信息。</div>')

        foot = []
        href = _safe_href(row["url"])
        if href:
            foot.append(f'<a class="link-btn" href="{E(href)}" target="_blank" rel="noopener noreferrer">↗ 原对话</a>')
        elif row["url"]:
            foot.append(f'<span class="sum-meta">原对话（非 http/https）：{E(row["url"])}</span>')
        foot.append(f'<span class="sum-meta">用时 {E(_fmt_sec(row["elapsed"]))} 秒 · {row["chars"]} 字 · 尝试 {row["attempts"]} 次</span>')
        if row["sources"]:
            items = []
            for k, src in enumerate(row["sources"], 1):
                sh = _safe_href(src["href"])
                title = E(src["title"])
                if sh:
                    items.append(f'<li><span class="src-idx">{k:02d}</span>'
                                 f'<a href="{E(sh)}" target="_blank" rel="noopener noreferrer">{title}</a></li>')
                else:
                    items.append(f'<li><span class="src-idx">{k:02d}</span><span>{title}（非 http/https 链接）</span></li>')
            foot.append('<div class="sources-wrap"><div class="sources-title">来源</div><ul class="sources">'
                        + "".join(items) + "</ul></div>")

        P.append(f'<details class="answer" id="{row["anchor"]}" open>')
        P.append(f'<summary><span class="dot {cls}"></span><span class="site-name">{E(row["name"])}</span>'
                 f'<span class="badge {cls}">{E(label)}</span>'
                 f'<span class="sum-meta">{E(_fmt_sec(row["elapsed"]))} 秒 · {row["chars"]} 字</span>'
                 f'<span class="chev">▾</span></summary>')
        P.append('<div class="answer-body">' + "".join(body) + "</div>")
        P.append('<div class="answer-foot">' + "".join(foot) + "</div>")
        P.append("</details>")

    # 底部说明
    P.append('<footer class="footnote">')
    P.append('<p><b>说明</b>：本页由 <code>report.py</code> 自动生成（自包含 HTML，无外链脚本/字体/CDN）。'
             '自动速览与综合对比做字数、结构特征、字符 bigram 相似度等统计，以及<b>启发式</b>规则评分、'
             '关键词与数字串跨站共识/分歧（纯规则统计，<b>不做语义理解，评分/共识/分歧不代表回答正确</b>）；'
             '语义共识/分歧与最终结论由会话里的 agent 阅读各站回答后补充，脚本不调用第五个 AI。</p>')
    P.append('<p>相似度高只表示用词与表达相近，不代表结论一致；请以各站原文为准。'
             '部分站点回答可能含平台自身的寒暄或建议文字，已尽量清理，仍建议人工核对。</p>')
    P.append("</footer>")
    P.append("</div>")  # wrap
    P.append("<script>" + _THEME_JS + "</script>")
    P.append("</body>")
    P.append("</html>")
    return "\n".join(P) + "\n"


# ---------------------------------------------------------------------------
# 写入 / 历史 / 看板 / 导出
# ---------------------------------------------------------------------------

def _clean_result(r):
    """剔除结果对象里 `_` 开头的临时键，返回新 dict（非 dict 原样返回）。"""
    if not isinstance(r, dict):
        return r
    rr = {}
    for k, v in r.items():
        if isinstance(k, str) and k.startswith("_"):
            continue
        rr[k] = v
    return rr


def _enrich_result(r):
    """给单条结果补齐 chars 与 flags（缺失时按 answer 计算），不修改原对象。"""
    rr = _clean_result(r)
    if not isinstance(rr, dict):
        return rr
    ans = rr.get("answer")
    computed = compute_structure(ans)
    if "chars" not in rr or rr.get("chars") is None:
        rr["chars"] = count_chars(ans)
    fl = rr.get("flags")
    if isinstance(fl, dict):
        rr["flags"] = {
            "has_table": bool(fl.get("has_table", fl.get("table", computed["table"]))),
            "has_code": bool(fl.get("has_code", fl.get("code", computed["code"]))),
            "has_list": bool(fl.get("has_list", fl.get("list", computed["list"]))),
        }
    else:
        rr["flags"] = {
            "has_table": computed["table"],
            "has_code": computed["code"],
            "has_list": computed["list"],
        }
    return rr


def _prepare_payload(data) -> dict:
    """构造写入 result.json 的 payload：原样保留 data（剔除 _ 临时键），补齐 chars/flags。"""
    if isinstance(data, (list, tuple)):
        data = {"results": list(data)}
    if not isinstance(data, dict):
        return {"results": []}
    payload = {}
    for k, v in data.items():
        if isinstance(k, str) and k.startswith("_"):
            continue
        payload[k] = v
    rs = payload.get("results")
    if isinstance(rs, list):
        payload["results"] = [_enrich_result(r) for r in rs]
    # v2.1 converge：phase1.results（各站初答）同样补齐 chars/flags，其余结构原样保留
    p1 = payload.get("phase1")
    if isinstance(p1, dict) and isinstance(p1.get("results"), list):
        p1_copy = dict(p1)
        p1_copy["results"] = [_enrich_result(r) for r in p1["results"]]
        payload["phase1"] = p1_copy
    return payload


def write_run(out_dir, data) -> dict:
    """写一轮结果：<out_dir>/result.json、result.md、result.html；幂等，可重复调用。

    返回 {"json": path, "md": path, "html": path}（str 路径）。
    result.json 以调用方传入的 data 原样写入（ensure_ascii=False, indent=2），仅剔除 `_`
    开头的临时键并补齐缺失的 result.chars / result.flags；v2.1 converge 数据同样补齐
    phase1.results 里各站初答的 chars / flags，其余字段不动。
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    payload = _prepare_payload(data)
    json_path = out / "result.json"
    md_path = out / "result.md"
    html_path = out / "result.html"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_md(payload), encoding="utf-8")
    html_path.write_text(render_html(payload), encoding="utf-8")
    # 返回完整（绝对）路径字符串，便于调用方直接打印/打开
    return {
        "json": str(json_path.resolve()),
        "md": str(md_path.resolve()),
        "html": str(html_path.resolve()),
    }


def _read_result_json(path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"缺少 result.json：{p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise ValueError(f"result.json 解析失败（{p}）：{exc}") from exc
    if isinstance(data, list):
        data = {"results": data}
    if not isinstance(data, dict):
        raise ValueError(f"result.json 内容不是对象：{p}")
    return data


def scan_history(out_root) -> list:
    """扫描 <out_root>/*/result.json，返回按时间倒序的历史行列表（容错旧数据/异常目录）。

    每行字段：
      {"dir": 目录路径字符串, "name": 目录名, "time": "YYYY-MM-DD HH:MM:SS",
       "question": str, "tag": str, "ok": int, "total": int, "mode": str,
       "total_elapsed": float|None, "statuses": {site: status},
       "names": {site: 显示名}, "has_html": bool, "has_md": bool,
       "retried_at": str, "parent": str}
    * 跳过 . / _ 开头目录、没有 result.json 或 JSON 解析失败的目录、非目录项。
    * 没有 time 字段时用目录名（YYYYMMDD-HHMMSS）或 result.json 的 mtime 兜底。
    """
    root = Path(out_root)
    rows = []
    if not root.is_dir():
        return rows
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return rows
    for d in entries:
        try:
            if not d.is_dir():
                continue
        except OSError:
            continue
        name = d.name
        if name.startswith(".") or name.startswith("_"):
            continue
        rj = d / "result.json"
        if not rj.is_file():
            continue
        try:
            data = json.loads(rj.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if isinstance(data, list):
            data = {"results": data}
        if not isinstance(data, dict):
            continue
        raw_rows = _results_of(data)
        if not raw_rows and not isinstance(data.get("results"), list):
            continue
        ok, total = success_count(data)
        time_s = _text(data.get("time")).strip()
        if not time_s:
            # v2.1：新版 result.json 用 created_at（ISO 时间）替代 time；兼容读入
            created = _text(data.get("created_at")).strip()
            if created:
                try:
                    dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
                    if dt.tzinfo is not None:
                        dt = dt.astimezone()
                    time_s = dt.strftime("%Y-%m-%d %H:%M:%S")
                except (ValueError, OverflowError, OSError):
                    time_s = ""
        mtime = None
        try:
            mtime = rj.stat().st_mtime
        except OSError:
            mtime = None
        if not time_s:
            mm = re.match(r"^(\d{8})-(\d{6})", name)
            if mm:
                g = mm.group(1)
                t = mm.group(2)
                time_s = f"{g[:4]}-{g[4:6]}-{g[6:]} {t[:2]}:{t[2:4]}:{t[4:]}"
            elif mtime is not None:
                try:
                    time_s = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
                except (OverflowError, OSError, ValueError):
                    time_s = ""
        statuses = {}
        names = {}
        for i, r in enumerate(raw_rows):
            k = _site_key(r, i)
            statuses[k] = effective_status(r)
            names[k] = _name(r, i)
        te = data.get("total_elapsed")
        if isinstance(te, bool) or not isinstance(te, (int, float)):
            te = None
        else:
            te = float(te)
        question = _text(data.get("question")).strip() or _text(data.get("raw_question")).strip()
        rows.append({
            "dir": str(d),
            "name": name,
            "time": time_s,
            "question": question,
            "tag": _text(data.get("tag")).strip(),
            "ok": ok,
            "total": total,
            "mode": _text(data.get("mode")).strip() or ("converge" if isinstance(data.get("phase1"), dict) else "ask"),
            "total_elapsed": te,
            "statuses": statuses,
            "names": names,
            "has_html": (d / "result.html").is_file(),
            "has_md": (d / "result.md").is_file(),
            "retried_at": _text(data.get("retried_at")).strip(),
            "parent": _text(data.get("parent")).strip(),
            "mtime": mtime,
        })
    rows.sort(key=lambda x: (x.get("time") or "", x.get("name") or ""), reverse=True)
    return rows


def render_history(rows) -> str:
    """把 scan_history 的行列表渲染为 Markdown 表；空列表返回“（暂无历史记录）”。"""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    if not rows:
        return "（暂无历史记录）\n"
    L = ["| 时间 | 问题 | 成功/总数 | 耗时(秒) | 标签 | 模式 | 目录 |",
         "|---|---|---|---|---|---|---|"]
    for r in rows:
        q = _md_cell(_shorten(r.get("question") or r.get("raw_question") or "", 46)) or "—"
        te = r.get("total_elapsed")
        tag = _md_cell(r.get("tag") or "") or "—"
        mode_raw = _text(r.get("mode")).strip() or "ask"
        mode = MODE_LABEL.get(mode_raw, mode_raw)
        directory = _md_cell(r.get("name") or r.get("dir") or "") or "—"
        L.append(
            "| {} | {} | {}/{} | {} | {} | {} | {} |".format(
                _md_cell(r.get("time") or "—") or "—",
                q,
                int(r.get("ok") or 0),
                int(r.get("total") or 0),
                _fmt_sec(te),
                tag,
                _md_cell(mode),
                directory,
            )
        )
    return "\n".join(L) + "\n"


def render_board(out_root) -> Path:
    """生成历史看板 <out_root>/board.html（自包含 HTML），返回该 Path。

    卡片按时间倒序：时间、问题、成功/总数、耗时、标签、各站状态点、结果链接
    （<目录名>/result.html 相对路径；无 result.html 时给出 result.md 或纯卡片）。
    没有任何历史时显示空态提示；不会创建/修改任何轮次目录里的文件。
    """
    root = Path(out_root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    rows = scan_history(root)
    E = _esc
    total_ok = sum(r["ok"] for r in rows)
    total_sites = sum(r["total"] for r in rows)
    latest = rows[0]["time"] if rows else "—"

    P = []
    P.append("<!doctype html>")
    P.append('<html lang="zh-CN">')
    P.append("<head>")
    P.append('<meta charset="utf-8">')
    P.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    P.append('<meta name="color-scheme" content="dark light">')
    P.append("<title>云巢智协 · 历史看板</title>")
    P.append("<style>" + _VARS_CSS + _SHARED_CSS + _BOARD_CSS + "</style>")
    P.append("</head>")
    P.append("<body>")
    P.append('<div class="wrap">')

    P.append('<header class="topbar">')
    P.append(f'<div class="brand">{_HEX_SVG} 云巢智协 <span class="brand-sub">· 历史看板</span></div>')
    P.append('<div class="top-actions">')
    P.append(f'<span class="ver">共 {len(rows)} 轮</span>')
    P.append('<button class="btn" id="theme-toggle" type="button" title="切换深色/浅色">深浅色</button>')
    P.append("</div>")
    P.append("</header>")

    P.append('<section class="hero board-hero">')
    P.append('<div class="kicker">历史看板</div>')
    P.append("<h1>全部圆桌会谈记录</h1>")
    if rows:
        sub = f"共 {len(rows)} 轮 · 成功站次 {total_ok}/{total_sites} · 最近一轮 {latest} · 按时间倒序"
    else:
        sub = "还没有记录 · 完成一轮圆桌会谈后会自动出现在这里"
    P.append(f'<p class="hero-sub">{E(sub)}</p>')
    P.append("</section>")

    if not rows:
        P.append('<div class="empty">')
        P.append(f'<div class="empty-hex">{_HEX_SVG}</div>')
        P.append("<h2>还没有历史记录</h2>")
        P.append("<p>在云巢智协工作台点「开坛论剑」，或在终端运行 <code>python cloudnest.py run --question \"...\"</code>，"
                 "本轮结果会自动出现在这里。</p>")
        P.append('<p class="empty-sub">生成后刷新本页即可看到新记录（看板不会自动轮询）。</p>')
        P.append("</div>")
    else:
        P.append('<div class="board-grid">')
        for r in rows:
            name = r["name"]
            safe_name = quote(name, safe="")
            href = (safe_name + "/result.html") if r.get("has_html") else ""
            md_href = (safe_name + "/result.md") if r.get("has_md") else ""
            q = _shorten(r.get("question") or r.get("raw_question") or "", 140) or "（未记录问题）"
            if href:
                q_html = f'<a class="run-q" href="{E(href)}" title="查看本轮结果"><h2>{E(q)}</h2></a>'
            else:
                q_html = f'<div class="run-q"><h2>{E(q)}</h2></div>'
            ok_ = int(r.get("ok") or 0)
            tot = int(r.get("total") or 0)
            ok_cls = "ok" if (tot > 0 and ok_ == tot) else ("warn" if ok_ > 0 else "bad")
            mode_raw = _text(r.get("mode")).strip() or "ask"
            mode = MODE_LABEL.get(mode_raw, mode_raw)
            tag_html = f'<span class="run-tag">#{E(r["tag"])}</span>' if r.get("tag") else ""
            statuses = r.get("statuses") or {}
            names = r.get("names") or {}
            pills = []
            for site, st in statuses.items():
                cls = _STATUS_CLASS.get(st, "muted")
                nm = names.get(site, site)
                pills.append(f'<span class="site-pill" title="{E(nm)}：{E(status_text(st))}">'
                             f'<span class="dot {cls}"></span>{E(nm)}</span>')
            actions = []
            if href:
                actions.append(f'<a class="btn" href="{E(href)}">查看结果</a>')
            if md_href:
                actions.append(f'<a class="btn" href="{E(md_href)}">Markdown</a>')
            te_txt = _fmt_sec(r.get("total_elapsed"))
            retry_html = ""
            if r.get("retried_at"):
                retry_html = f'<span>补跑 {E(r["retried_at"])}</span>'
            P.append('<article class="run-card">')
            P.append('<div class="run-top">'
                     f'<span class="run-time">{E(r.get("time") or "—")}</span>'
                     f'<span class="run-mode">{E(mode)}</span>{tag_html}'
                     f'<span class="run-dir">{E(name)}</span></div>')
            P.append(q_html)
            P.append('<div class="run-meta">'
                     f'<span class="run-ok {ok_cls}">成功 {ok_}/{tot}</span>'
                     f'<span>总用时 {E(te_txt)} 秒</span>'
                     f'{retry_html}</div>')
            if pills:
                P.append('<div class="run-sites">' + "".join(pills) + "</div>")
            if actions:
                P.append('<div class="run-actions">' + "".join(actions) + "</div>")
            P.append("</article>")
        P.append("</div>")

    P.append('<footer class="footnote">')
    P.append('<p><b>说明</b>：看板由 <code>report.py</code> 扫描 <code>out/*/result.json</code> 生成，'
             '按时间倒序排列，只读历史、不改动任何结果文件。结果页里的评分/共识/分歧为启发式规则统计，'
             '语义共识/分歧与结论仍需打开对应结果由会话里的 agent 补充。</p>')
    P.append("</footer>")
    P.append("</div>")  # wrap
    P.append("<script>" + _THEME_JS + "</script>")
    P.append("</body>")
    P.append("</html>")

    out_path = root / "board.html"
    out_path.write_text("\n".join(P) + "\n", encoding="utf-8")
    return out_path


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_SCREENSHOT_SUBDIRS = ("debug", "sources", "screenshots", "shots")


def _image_files(run: Path) -> list:
    """收集 run 目录下已有的截图/图片：顶层图片 + 常见截图子目录内图片。"""
    out = []
    try:
        top = sorted(run.iterdir())
    except OSError:
        return out
    for p in top:
        try:
            if p.is_file() and p.suffix.lower() in _IMAGE_EXTS:
                out.append((p, p.name))
        except OSError:
            continue
    for sub in _SCREENSHOT_SUBDIRS:
        d = run / sub
        if not d.is_dir():
            continue
        try:
            files = sorted(d.rglob("*"))
        except OSError:
            continue
        for p in files:
            try:
                if p.is_file() and p.suffix.lower() in _IMAGE_EXTS:
                    out.append((p, str(p.relative_to(run)).replace("\\", "/")))
            except OSError:
                continue
    return out


def export_run(run_dir, fmt="html") -> Path:
    """导出某一轮结果；返回导出文件 Path（约定见模块 docstring）。

    * fmt="html"：确保 <run_dir>/result.html 存在（缺失则从 result.json 重建），返回该 Path。
    * fmt="md"：确保 <run_dir>/result.md 存在（缺失则从 result.json 重建），返回该 Path。
    * fmt="zip"：确保 result.json / result.md / result.html 都在，打包到
      <run_dir>/export/<run 目录名>.zip（含 result.json、result.md、result.html 以及
      run_dir 下已有的截图：顶层图片、debug/、sources/、screenshots/、shots/ 内的图片），
      返回该 zip 的 Path。
    * 其它 fmt 抛 ValueError；目录/result.json 缺失抛 FileNotFoundError 或 ValueError（中文提示）。
    """
    run = Path(run_dir)
    if not run.name:
        run = run.resolve()
    if not run.is_dir():
        raise FileNotFoundError(f"轮次目录不存在：{run}")
    fmt_norm = _text(fmt).strip().lower() or "html"
    if fmt_norm not in ("html", "md", "zip"):
        raise ValueError(f"不支持的导出格式：{fmt!r}（可选 html、md、zip）")

    json_path = run / "result.json"
    md_path = run / "result.md"
    html_path = run / "result.html"

    def ensure_html() -> Path:
        if html_path.is_file():
            return html_path
        data = _read_result_json(json_path)
        html_path.write_text(render_html(data), encoding="utf-8")
        return html_path

    def ensure_md() -> Path:
        if md_path.is_file():
            return md_path
        data = _read_result_json(json_path)
        md_path.write_text(render_md(data), encoding="utf-8")
        return md_path

    if fmt_norm == "html":
        return ensure_html()
    if fmt_norm == "md":
        return ensure_md()

    # zip
    if not json_path.is_file():
        raise FileNotFoundError(f"缺少 result.json，无法打包：{json_path}")
    _read_result_json(json_path)  # 校验可读
    ensure_md()
    ensure_html()
    export_dir = run / "export"
    export_dir.mkdir(parents=True, exist_ok=True)
    zip_path = export_dir / f"{run.name}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(json_path, "result.json")
        zf.write(md_path, "result.md")
        zf.write(html_path, "result.html")
        for p, arcname in _image_files(run):
            try:
                zf.write(p, arcname)
            except OSError:
                continue
    return zip_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="云巢智协报告工具：重建 result.md/result.html、生成历史看板、导出、历史列表。"
    )
    ap.add_argument("run_dir", nargs="?", help="轮次目录（含 result.json）：重建该目录的 result.md 与 result.html")
    ap.add_argument("--board", action="store_true", help="生成 <out>/board.html 历史看板")
    ap.add_argument("--history", action="store_true", help="打印历史列表（Markdown 表）")
    ap.add_argument("--grep", default="", help="配合 --history：按问题/标签/目录关键词过滤（不区分大小写）")
    ap.add_argument("--tag", default="", help="配合 --history：按标签精确过滤")
    ap.add_argument("--limit", type=int, default=0, help="配合 --history：最多显示条数（0=不限）")
    ap.add_argument("--export", choices=["html", "md", "zip"], default=None,
                    help="配合 run_dir：导出该轮结果（html|md|zip）")
    ap.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT), help="out 目录（默认：脚本同级的 out/）")
    args = ap.parse_args(argv)

    out_root = Path(args.out_root)
    did = False

    if args.board:
        try:
            p = render_board(out_root)
        except OSError as exc:
            print(f"生成看板失败：{exc}", file=sys.stderr)
            return 1
        print(f"看板已生成：{p}")
        did = True

    if args.history:
        rows = scan_history(out_root)
        if args.grep:
            g = args.grep.lower()
            rows = [r for r in rows if g in (r.get("question", "") + " " + r.get("tag", "") + " " + r.get("name", "")).lower()]
        if args.tag:
            rows = [r for r in rows if r.get("tag") == args.tag]
        if args.limit and args.limit > 0:
            rows = rows[: args.limit]
        sys.stdout.write(render_history(rows))
        did = True

    if args.run_dir:
        run = Path(args.run_dir)
        if args.export:
            try:
                p = export_run(run, args.export)
            except (FileNotFoundError, ValueError, OSError) as exc:
                print(f"导出失败：{exc}", file=sys.stderr)
                return 1
            print(f"已导出（{args.export}）：{p}")
            did = True
        else:
            try:
                data = _read_result_json(run / "result.json")
            except (FileNotFoundError, ValueError) as exc:
                print(f"重建失败：{exc}", file=sys.stderr)
                return 1
            payload = _prepare_payload(data)
            md_path = run / "result.md"
            html_path = run / "result.html"
            try:
                md_path.write_text(render_md(payload), encoding="utf-8")
                html_path.write_text(render_html(payload), encoding="utf-8")
            except OSError as exc:
                print(f"重建失败：{exc}", file=sys.stderr)
                return 1
            print(f"已重建：{md_path}")
            print(f"已重建：{html_path}")
            print("（未改动 result.json）")
            did = True

    if not did:
        ap.print_help()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
