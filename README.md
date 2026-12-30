# 云巢智协 CloudNest v2.6.0 · 云AI江湖 · 本地多 AI 武林大会

**云巢智协（CloudNest）是「云AI江湖」的本地多 AI 圆桌程序**：在同一个输入框里写一个问题，同时发给 **豆包、腾讯元宝、通义千问、DeepSeek** 四个默认站（Kimi 可随时勾选加入）的网页版 AI，各开一个标签页并发提问、自动抓下回答，汇总成可对比的 Markdown / HTML 报告；全程复用你本人的网页登录态，用专用 Edge，**不装扩展、不调 API、不额外花钱**。一轮四站并发通常 **30–60 秒**。

> 开源仓库：<https://github.com/yunyouwuhan-cmyk/cloudnest> —— 打开后点右上角绿色 **Code → Download ZIP** 即可下载（本机若 github.com 打不开，换能访问 GitHub 的网络下载）。

当前版本 **v2.6.0**（2026-12-30）。v1 的“四站并发提问”保留；v2 新增：工作台、追问/补跑、批量与模板、来源收集、黄金题回归、历史/看板/导出/清理、逐站体检与失败现场、结果 v2 结构（含阶段耗时与结束原因）；v2.1 新增：**协同收敛（converge 三阶段圆桌）**、**自动裁决报告（共识/分歧/质量评分）**、**快问（--fast）**、**失败现场截图（<site>.fail.png）**、**体检自愈指引**、**验证码/风控秒级快速失败**；v2.2 新增：**converge 全程实时回显（逐站完成即打印，不再静默）**、**默认队伍调整（Kimi 退出默认，可随时勾选）**、**工作台站点管理（新增/移除/启停站点）**；v2.3 新增：**工作台界面换肤「现代国潮武侠插画风」**（白底墨字、朱砂红主色、玄青/鎏金/竹青辅色、手绘毛笔 SVG、零外链图片；江湖话术：门派 / 开坛论剑 / 华山论剑 / 江湖录 / 请教 / 再问 / 快剑 / 再战；功能、DOM id 与 API 不变）；v2.4 新增：**更名「云巢智协（CloudNest）」、定位「云AI江湖」**（界面/文档/命令/目录/快捷方式/技能统一换名），**修复华山论剑/提问进行中误报“这一轮没有生成结果”**（轮次 id 与目录名跨秒不一致，现自动对齐，刷新页面可恢复进行中轮次），**站点可增删后测试自适应**；v2.5 新增：**检查新版本（`python cloudnest.py update-check`；工作台顶栏版本胶囊 + 启动自动检查 + 底部「发现新版本」提示条 + 「复制升级指令」）**、**一键升级脚本 `升级.ps1`**（覆盖程序文件、保留 `profile/` 与 `out/`、装依赖→验版本→跑自测）；v2.5.1 新增：**非官方声明与使用须知**（README 专节、工作台页脚、分享文档），明确仅限个人学习研究、不绕过登录/验证码、与各平台无关联；v2.6 新增：**手机端第一阶段**——手机遥控器（`--host` 局域网监听 + 访问口令）、顶栏「手机连接」二维码弹窗、手机快问页 `/m`、一轮结束推送（Bark / ntfy / Webhook，可「测试推送」）、PWA 图标与离线壳；**修复多标签并发输入框误判超时（ready_timeout）**（`wait_ready` 改为显式可见性轮询，不再依赖后台标签渲染循环）。

> 红线先说：**只人工低频使用，一次一轮；遇验证码或登录失效立即停；profile 等同密码不外传；out 里的提问与回答是隐私。** 详见[数据与账号安全](#数据与账号安全)；**使用须知见[非官方声明与使用须知](#非官方声明与使用须知)**。

## 下载与安装（第一次用）

**环境要求**：Windows 10/11（系统自带 Edge 浏览器即可，无需另装浏览器）、Python 3.10+（推荐 3.12）、能正常访问各 AI 站点。

1. 在本仓库页面点 **Code → Download ZIP** 下载并解压到任意目录（例如 `D:\CloudNest`，路径尽量不含空格）。
2. 安装唯一依赖 Playwright（用来驱动你电脑上的 Edge）：
   ```bash
   python -m pip install -r requirements.txt
   ```
   > 不需要 `playwright install`：程序不下载浏览器，直接用 CDP 驱动系统自带的 Edge。
3. 启动工作台：双击 `启动云巢智协.bat`（自动找 Python；首次运行会自动补装缺少的依赖），或在项目目录执行 `python workbench.py`。
4. 首次登录：按窗口提示在专用 Edge 里逐个登录豆包 / 腾讯元宝 / 通义千问 / DeepSeek（扫码或手机号，一次即可，登录态保存在本机 `profile/`）。登录完就能在工作台一键“开坛论剑”。
5. **手机访问（可选，v2.6）**：双击 `启动云巢智协-手机访问.bat`（等价于 `python workbench.py --host 0.0.0.0`，监听局域网并随机生成访问口令；`--token 你的口令` 可固定）。工作台顶栏点「手机连接」会显示二维码、手机访问地址与口令；手机连同一个 WiFi 后扫码打开手机快问页 `/m`，一轮结束点报告链接看完整结果。需要推送就在项目目录把 `push_config.example.json` 复制为 `push_config.json` 并填 Bark / ntfy / Webhook 任一种（该文件不进仓库）。平时不用手机访问就照旧双击 `启动云巢智协.bat`（只监听本机）。
6. **以后升级（v2.5 起）**：
   - 工作台启动时会自动静默检查新版本：顶栏版本胶囊显示当前版本（如 `v2.6.0`），发现新版本时底部弹提示条“发现新版本 vX.Y.Z”，点「复制升级指令」发给 DSH，或照下面手动升级；不想看就点「知道了」。
   - 或命令行：`python cloudnest.py update-check`（退出码：0=已是最新，3=有新版本，2=检查失败）。
   - 升级步骤：下载新版 ZIP 并解压，在**新版解压目录**里运行（先关掉工作台黑窗；`-Dest` 换成你的安装目录）：
     ```powershell
     powershell -NoProfile -ExecutionPolicy Bypass -File 升级.ps1 -Dest "D:\CloudNest"
     ```
     脚本只覆盖程序文件，**不动 `profile/`、`out/`、`docs/`**，然后装依赖、打印版本、自动跑一遍离线自测。
   - **注意**：v2.4 及更早版本没有更新检查，需要先按上面手动升级到 v2.5 或更新版本，之后才能收到后续版本的提示。

> 公开说明：本仓库**不包含** `profile/`（登录态，等同密码）、`out/`（个人提问与回答）和内部开发文档 `docs/`，它们会在你本机首次运行时自动生成，请不要上传或外传。

## 快速开始

```bash
cd CloudNest  # 换成你解压后的目录

# 1) 首次：打开专用 Edge，逐个扫码/验证码登录（一次即可，登录态存 profile/）
python cloudnest.py login

# 2) 体检：CDP 在线、标签页、输入框可见、登录态、配置完整性
python cloudnest.py check
```

**方式 A：工作台（推荐）** —— 双击 `启动云巢智协.bat`（或 `python workbench.py`）。
会起本地服务（`http://127.0.0.1:8765/`）并用 Edge 应用窗口打开，左侧江湖录、中间江湖门派卡、大输入框、结果区，一键“开坛论剑”。

**方式 B：命令行**

```bash
python -u cloudnest.py run --question "地理科学的学科价值体现在哪些方面？"
```

结果在 `out/<时间>/`：`result.md`（人看）、`result.html`（浏览器看）、`result.json`（机器可读）、`result.log`（过程日志）。首次未登录时先跑 `python cloudnest.py login`（让用户在打开的专用 Edge 窗口里登录）。

## 工作台说明

- **启动**：双击 `启动云巢智协.bat`（自带找 Python、显示地址、出错时暂停等按键，参数会原样转给 `workbench.py`），或 `cd` 到项目目录后 `python workbench.py`。服务只监听 `127.0.0.1`，不对外暴露；默认端口 8765，被占用自动顺延（最多试到 8794）。启动后自动用 Edge 的 app 窗口打开页面（没有 Edge 时用默认浏览器）；`--port 9000` 可换端口，`--no-browser` 不自动开窗（调试用）；`--host 0.0.0.0` 监听局域网给手机用（默认只监听 127.0.0.1），非本机访问一律要口令（`--token 自定义口令`，缺省随机 6 位），页面/接口支持 `?k=口令`、请求头 `X-Auth-Token` 与登录后的 Cookie。工作台窗口只是本地页面，和提问用的专用 Edge 是两个独立实例。
- **界面**：现代国潮武侠插画风——白底不黄（纯白到极浅灰白 + 远山雾气），墨黑字 + 朱砂红主色，玄青/鎏金/竹青辅色；标题楷体/行楷，手绘毛笔 SVG 内联（毛笔、印章、远山、剑气、飞鹤、竹影、卷轴等，零外链图片、无 emoji）。品牌“云巢智协 · 云AI江湖 · 多AI武林大会”。
  - 左栏：江湖录——历史会谈可搜索、刷新，点开旧结果；顶部“+ 新一轮”。
  - 主区上方：“江湖门派”卡片（每站一张：站点名、状态点、阶段、用时、字数、登录态；生成中有呼吸/波动动画），配江湖插画场景。
  - 中部：大输入框 + “上阵门派”多选 chips（显示每站登录态）+ 模式（请教 / 再问 / 华山论剑）+ 快剑开关 + 模板选择 + 标签 + “带来源”开关 + “开坛论剑”主按钮（`Ctrl+Enter`）。
  - 下方：结果区——总览指标、门派标签页、速览/相似度/共识分歧、来源、原对话链接，以及导出 HTML、导出 zip、复制 Markdown、独立报告、重新提问；有失败门派时出现“再战失败门派”，失败站有 `<site>.fail.png` 现场截图。
- **站点管理**：顶栏齿轮按钮打开“站点管理”弹窗——每个站一行（名称/网址/开关/删除，未校准站有“未校准”徽标），开关即启用/停用默认上阵门派，底部表单可新增站点（id/名称/网址）。新增站先以“未校准”停用状态入库，在浏览器登录并校准（`cloudnest.py probe`/改 `sites.json` 选择器）后手动打开。增删停用都实时写回 `sites.json`（原子写）。
- **手机连接 / 手机快问（v2.6）**：顶栏点「手机连接」弹出二维码（内容即手机快问地址）、口令、手机/本机访问地址，可一键复制或「测试推送」；手机快问页 `/m` 复用同一套引擎：选上阵门派、快剑开关、提交后看实时进度，完成后给出报告链接（跳工作台对应轮次，口令随链接带走，手机可直接看结果）。一轮结束（提问/收敛/补跑）会推送到已配置的 Bark / ntfy / Webhook；内容含轮次名、问题、成功/失败站数、耗时、结果链接，不含答案正文。推送只是提醒，失败不影响本轮结果。
- **追问**：在结果区点开某一轮，模式切到“再问”再输入（`mode=followup`），沿用上一轮各站对话、只取新回答；失败站点给出原因。
- **补跑**：对某轮里非 `ok` 的站点重新提问——界面点“再战失败门派”，或命令行 `cloudnest.py retry <轮次目录>`；成功站的原文与耗时保留，重问结果合并写回原目录（不新建轮次）。各站都成功时按钮不出现/提示无需重试。
- **历史 / 导出**：点开历史查看旧结果；导出 HTML / zip（zip 打到该轮目录的 `export/<目录名>.zip`，含 result.json/md/html 与已有截图）、“复制 Markdown”把当前结果 Markdown 复制到剪贴板、“独立报告”在系统浏览器打开该轮 `result.html`。
- **停止**：工作台服务本身是那个黑色命令行窗口（不要关它，关掉页面就断了）；要停止服务，在窗口里 `Ctrl+C`，或直接关掉黑窗（若有一轮在跑，会同时结束子进程）。正在跑的一轮可在界面点“停止”：本轮被结束，**不生成 `result.json`**，界面显示“已手动停止”，不进入历史/看板；已完成站的 `<site>.json` 与 `progress.json` 仍留在 `out/<run>/` 可供查看，要重问就重新发起一轮。
- **进行中刷新 / 重开页面（v2.4）**：刚才那一轮还在跑时刷新或重新打开工作台，会自动接回这一轮并显示“辩论进行中 / 正在生成…”；跑完后自动切到结果，不再误报“这一轮没有生成结果”。若仍显示未完成，点“重新检查”即可重新拉取（轮次 id 与实际目录跨秒也能对上）。
- **常见问题**：
  - **端口被占用**：工作台会在 8765–8794 里自动选下一个可用端口，以窗口/命令行打印的地址为准；30 个都占满时才报错并提示用 `python workbench.py --port 9000`。
  - **黑窗别关**：黑窗就是工作台服务本体，最小化即可；它不会随浏览器窗口关闭而退出，也不需要常驻，用完关闭即可。
  - **先登录**：工作台里某站显示未登录时，先在项目目录跑 `python cloudnest.py login`，登录态存进 `profile/` 后工作台即可用。
  - **未显示状态/点了没反应**：看黑窗里的报错；先确认 `python cloudnest.py check` 通过。

## 命令全表

所有命令都在项目目录（解压后的 `CloudNest` 文件夹）下执行。`python cloudnest.py <命令> --help` 可看单命令参数。

| 命令 | 作用 | 示例 |
|---|---|---|
| `status` | 看专用 Edge 是否在线、各站登录态（已登录/未登录/页面没打开）；`--sites`、`--json` | `python cloudnest.py status` |
| `login` | 打开各站页面并等待人工登录（扫码），到齐后自动退出；`--sites`、`--timeout`（默认 600） | `python cloudnest.py login` |
| `check` | 逐站体检：CDP 在线、标签页、输入框可见、登录态、字段完整性；中文报告 + 失败建议；通过返回 0，否则 1；`--sites`、`--json` | `python cloudnest.py check` |
| `probe` | 探测站点 DOM（维护选择器用；打开该站页面读 DOM，不发消息） | `python cloudnest.py probe --site doubao` |
| `run` | 并发提问（核心命令）；支持批量、追问（`--followup`）、模板、标签、来源等；补跑用 `retry` | `python -u cloudnest.py run --question "……"` |
| `retry` | 只重问某轮里非 ok 的站，成功站保留，结果合并写回同目录 | `python cloudnest.py retry out/20261230-163000` |
| `followup` | 追问：对某轮继续提问，沿用各站对话 | `python -u cloudnest.py followup out/20261230-163000 --question "再展开第二点"` |
| `history` | 列出历史轮次，可按关键词/标签过滤、限制条数 | `python cloudnest.py history --grep 地理 --limit 10` |
| `export` | 导出某轮为单文件 HTML / Markdown / ZIP | `python cloudnest.py export out/20261230-163000 --format zip` |
| `board` | 生成历史看板 `out/board.html`（时间/问题/成功数/耗时/标签/链接） | `python cloudnest.py board` |
| `eval` | 跑黄金题回归（默认 `eval/黄金题.md`），输出到 `out/<时间>-eval/`，并写 `summary.md`/`summary.json` | `python cloudnest.py eval --limit 2` |
| `clean` | 清理超过 N 天的 `out/` 目录；默认只预览，`--yes` 才真删 | `python cloudnest.py clean --days 30 --dry-run` |
| `version` | 打印版本号（`云巢智协 CloudNest v2.6.0（schema 2）`）；`--version` 同效 | `python cloudnest.py version` |
| `update-check` | 检查 GitHub 上有没有新版本（对比仓库里的 `VERSION`）；`--json` 输出 JSON；退出码 0=已是最新 / 3=有新版本 / 2=检查失败 | `python cloudnest.py update-check` |

补充：

- 退出码（`run` 等）：**0** = 全部 ok；**2** = 部分 ok 或存在 `incomplete`；**1** = 没有 ok（含未登录、被锁、配置错误、无可用结果）。
- `run` 默认会写 `out/<run>/progress.json` 运行进度（`--progress` 兼容保留；工作台靠它轮询）。同一时刻只允许一个 run：锁文件 `BASE/.run.lock`，第二个 run 会明确提示并以退出码 1 退出；pid 不存活的旧锁自动清理。
- `out/` 目录撞名自动加 `-2`、`-3` 后缀，不覆盖旧结果。
- 每次提问前会导航回站点首页（新对话）或旧对话 URL（追问），不会污染上一轮。
- 失败现场：非 ok 站点会写 `out/<run>/debug/<site>.png` 截图与 `<site>.html`（裁剪后的页面 HTML），页面尾部文本写进 `error`；`--keep-raw` 额外保留 `<site>.raw.html`。

## run 参数表

| 参数 | 说明 |
|---|---|
| `--question TEXT` / `-q` | 提问文本；`run` 必填（批量/追问时另说）；`--question -` 从 stdin 读 |
| `--question-file FILE` | 从文件读长题（UTF-8；与 `--question -` 等价） |
| `--sites id1,id2` | 只问指定站点，逗号分隔并去重；默认四站 `doubao,yuanbao,tongyi,deepseek`（Kimi 用 `--sites kimi` 显式加入） |
| `--site ID` | 指定单个站点，可重复（等价 `--sites ID`） |
| `--fast` | 快问：只问豆包/通义/DeepSeek 三站（`sites.json` 里 `fast=true` 的站）；`converge` 同样支持 |
| `--timeout N` | 单站超时秒数，默认 180 |
| `--with-sources` | 收集各站回答里的外链，写 `sources` 并在 md/html 末尾列“来源”（默认关闭） |
| `--template NAME\|PATH` | 套用模板（`templates/<NAME>.md` 或直接给路径）；有 `{question}` 占位则替换，否则“模板全文 + 空行 + 问题” |
| `--tag TEXT` | 给这一轮打标签，写入 `result.json`，`history --tag` 可筛 |
| `--no-retry` | 关闭瞬态失败自动重试（默认只对 timeout/empty/error/nav_error/ready_timeout 自动重试 1 次） |
| `--progress` | 写 `progress.json` 进度（**始终写**；保留该参数兼容工作台） |
| `--out DIR` | 指定输出目录（默认 `out/<YYYYMMDD-HHMMSS>`） |
| `--keep-raw` | 保留每站原始页面 HTML `<site>.raw.html`（默认不存） |
| `--questions-file FILE` | 批量：文件里按行放问题（`#` 开头、`<!-- -->` 注释与空行跳过）；输出 `out/<时间>-batch/q01…` + `index.md`；批量不自动重试 |
| `--interval SEC` | 批量/评测的题间隔秒数，默认 6；`--interval 0` 关闭 |
| `--followup DIR` | 追问：上一轮目录；结果为 `mode=followup`，记录 `parent`/`parent_question` |

**追问（followup）**：`cloudnest.py followup <上一轮目录> --question "追问"` 或 `cloudnest.py run --followup <上一轮目录> --question "追问"`（等价）。读取上一轮 `result.json` 里每站的 `conversation_url`，优先复用当前标签页（URL 匹配），否则新开页跳到旧对话；以旧答案为基线（文本 + 节点数），发出追问后要求出现“新回答”再等稳定，否则记 `baseline_timeout`。

**补跑（retry）**：`cloudnest.py retry <轮次目录> [--sites …] [--site ID] [--timeout 180] [--no-retry] [--keep-raw]`（没有 `run --retry`；retry 不支持 `--with-sources`）。只重问非 `ok` 的站（含 `incomplete`/`not_logged_in`/`timeout`/`error`/…），成功站原文、耗时、`attempts` 原样保留；重问站 `attempts` 累加并写 `retried_at`，`total_elapsed` 累加；合并写回同一目录的 `result.json`/`result.md`/`result.html`；不需要再给问题（问题从旧结果取），可与 `--timeout` 同用。没有需要补跑的站时提示并退出 0。

**批量**：`run --questions-file FILE [--template NAME] [--interval 6] [--tag …]` 逐题串行；输出根目录默认 `out/<时间>-batch/`，每题一个 `q01/`、`q02/`… 子目录，并写 `index.md`（题号/问题/成功数/目录/耗时）。不并发、**不自动重试**；`--interval 0` 可关间隔。

**模板**：`templates/` 下放模板文件（随项目附带 `templates/多AI交叉验证.md`）。`--template 多AI交叉验证` 或 `--template templates/多AI交叉验证.md`；有 `{question}` 就替换，否则把模板全文放在问题前。`result.json` 里 `raw_question` 记原题、`question` 记实际发出的文本、`template` 记模板名。用法示例：

```bash
python -u cloudnest.py run --template 多AI交叉验证 --question "短视频对大学生注意力的影响"
```

## 协同收敛（converge，v2.1）

同一个问题先让各站**并发初答**，再由其余站**互评**主站答案，最后主站**修订出终稿**——0 成本的多 AI 圆桌，比普通 run 多花约 1–2 分钟。

```bash
python -u cloudnest.py converge --question "2024年联合国气候变化大会（COP29）最重要的三项成果是什么？"
python -u cloudnest.py converge --question "……" --fast --timeout 90   # 只问豆包/通义/DeepSeek 三站快问
python -u cloudnest.py converge --question "……" --judge kimi          # 指定主站
python -u cloudnest.py converge --question "……" --skip-critique       # 跳过互评（只用主站初答）
```

- 三阶段：phase1 并发初答（复用 run 引擎，自动重试）→ phase2 其余站按各自会话**互评**（追问轮不重发）→ phase3 主站按自己会话**出终稿**。主站选择：`--judge` 指定，否则启发式（有来源且字数居中的成功站）。
- 输出 `out/<时间>-converge/`：`result.json`（`mode=converge`、`phase1`/`critiques`/`final` 三段）、`result.md`（最终答案 → 各站初答摘要 → 评审意见 → 元信息）、`critiques.json`、`final.json`；追问轮单站输出与调试在 `_rounds/`，不覆盖初答文件。
- **全程实时回显**（v2.2）：命令行逐站打印进度——`[1/3 初答] ✅ 完成 豆包：17.4s，61 字`、`[2/3 评审] ✅ 完成 DeepSeek：14.1s，440 字`、`[3/3 终稿] 主站 X 出终稿…`，每行即时输出（flush），不再整段静默等待。
- 主站终稿失败时自动回退主站初答并标 `degraded=true`；评审失败/超时只记 `failed` 不重试。退出码与 run 一致：0 全成功、2 部分成功、1 全败。
- 工作台已接 `POST /api/converge`（模式选“协同收敛”），历史/看板/runs 按 `<时间>-converge` 识别。

**自动裁决报告**（纯本地启发式，不调用 AI 裁判）：`score_answer` 给每站答案打分（长度/结构/来源等维度）、`compute_insights` 抽共识与分歧——共识取**多站一致的真实信息点**（已剔除题干原词与表格序号语境），分歧按“数值+单位”配对高亮，渲染成“综合对比”节。结论仅供参考，**不是模型裁判**，重要题目仍以人工核对为准。

## 状态与 end_reason 对照

每站结果有两个独立字段：`status`（这站算不算成功）与 `end_reason`（为什么停）。

| `status` | 含义 | 记 ok？ |
|---|---|---|
| `ok` | 生成稳定停止、清理后仍有正文 | 是 |
| `incomplete` | 超时或仍有“停止生成”按钮，但已经抓到正文 | 否（`truncated=true`、`busy_at_end` 视情况） |
| `timeout` | 超时且没有正文 | 否 |
| `empty` | 找到了答案节点但清理后为空 | 否 |
| `not_logged_in` | 登录态判定为未登录（不自动重试） | 否 |
| `nav_error` | 导航到站点/对话失败 | 否 |
| `ready_timeout` | 输入框 40 秒未出现 | 否 |
| `blocked` | 页面出现人机验证/安全验证/访问频繁/验证码弹窗等，且无回答（不自动重试） | 否 |
| `error` | 其他异常（详情看 `error`） | 否 |

| `end_reason` | 含义 |
|---|---|
| `stable` | 正文稳定，正常结束 |
| `timeout` | 到 `--timeout` 仍没稳定 |
| `busy_left` | 结束时“停止生成”按钮仍在（多为超时） |
| `baseline_timeout` | 追问时等不到“新回答” |
| `nav_error` | 导航失败 |
| `ready_timeout` | 输入框未就绪 |
| `blocked` | 验证/限流拦住了 |
| `captcha` | 页面弹出验证码/风控弹窗（秒级快速失败，`status=blocked`） |
| `empty` | 清理后为空 |
| `error` | 异常 |

自动重试规则：只对瞬态原因（`timeout` / `empty` / `error` / `nav_error` / `ready_timeout`）重试 **1 次**；登录失效与 `blocked` 不自动重试（`--no-retry` 关闭全部重试）。`attempts` 记录实际尝试次数。

## result.json v2 字段

结果结构以 `result.json` 为唯一真相（`schema_version: 2`；`hive_version` 当前为 `2.6.0`）。

| 字段 | 说明 |
|---|---|
| `hive_version` / `schema_version` | `2.6.0` / `2` |
| `time` | 本轮开始时间；`retried_at` 为补跑时间（未补跑为 `null`） |
| `total_elapsed` | 整轮墙钟耗时（秒） |
| `question` / `raw_question` | 实际提问文本 / 用户原题（模板展开前） |
| `tag` | 标签；`template` 为模板名（未用为空） |
| `mode` | `ask` / `followup` / `batch` / `eval` / `converge`（批量每题 `mode=batch` 并带 `tag`；补跑走 `retried_at` 标记，`mode` 保持原值；`converge` 见“协同收敛”节） |
| `parent` / `parent_question` | 追问/补跑对应上一轮目录与上一轮问题 |
| `sites` | 本轮参与的站点 id 列表 |
| `meta` | `edge`（Edge 版本）、`auto_retry`（默认 1）、`sites_calibrated_at`（各站校准日期）、`with_sources` |
| `results[]` | 每站一条，字段如下 |

`results[]` 每站字段：

| 字段 | 说明 |
|---|---|
| `site` / `name` | 站点 id / 中文名 |
| `status` / `end_reason` | 见上表 |
| `answer` | 清理后的正文（表格为 Markdown 管道表，代码为围栏块） |
| `error` | 失败原因（含页面尾部文本，便于定位） |
| `elapsed` / `chars` | 用时（秒）/ 正文字数 |
| `truncated` / `busy_at_end` | 超时或结束时仍有 busy：正文可能不全 / 结束时 busy 仍在 |
| `attempts` | 尝试次数（含自动重试与补跑） |
| `stages` | 分阶段耗时：`nav` / `ready` / `send` / `generate` / `extract` |
| `url` / `conversation_url` | 站点当前页 / 本轮对话链接（追问靠它回到旧对话） |
| `sources` | `--with-sources` 时收集的外链 `{title, href}`（每站最多 10 条、去重、排除本站域名）；默认空 |
| `flags` | `has_table` / `has_code` / `has_list` 等结构标记（由报告侧计算，与 cloudnest 写入保持一致） |

`progress.json`（`out/<run>/progress.json`，工作台轮询用）：`run_id`、`state`（`running`/`done`）、`question`、`started_at`、`sites`、`results[]`（`site`/`name`/`phase`/`status`/`elapsed`/`chars`/`end_reason`/`error`/`stages`）、`total_elapsed`。`phase` 取值：`queued` / `navigating` / `ready` / `sending` / `generating` / `extracting` / `done`。

## 结果文件与报告

每轮默认产出（都在 `out/<run>/`）：

- `result.json`：永远写，机器可读（字段见上）。
- `result.md`：元信息（时间、问题、标签、模式、耗时、退出统计）→ 状态表（站点/状态/用时/字数/截断/重试/来源数）→ **自动速览** → 各站回答（站点节固定 `##`，回答内 `#` 标题统一降为 `####`，代码围栏内不改；附原对话链接、来源列表）。
- `result.html`：自包含单文件（内联 CSS/JS、无外链依赖），标题、状态表、速览、各站回答可折叠/分栏看、来源可点。
- `progress.json`、`result.log`；失败站另有 `debug/<site>.png`、`debug/<site>.html`；`--keep-raw` 时 `<site>.raw.html`。

**自动速览**（脚本计算，不调用第五个 AI）：每站字数；结构特征（表格/代码/列表）；两两字符 bigram Jaccard 相似度矩阵（附相似度最高/最低的组合）；成功、截断、超时统计。**它只量“像不像”，不判断“对不对”。**

**共识/分歧/质量评分（v2.1 起脚本内置启发式）**：`compute_insights` 抽多站一致的真实信息点（剔除题干原词与序号语境）、按“数值+单位”配对找分歧，`score_answer` 给各站打分，渲染进 result.md/html 的“综合对比”节。它是统计启发式，**不是 AI 裁判**；重要题目仍由会话 agent（正在对话的这个 AI）读完各站回答补充判断——“哪些点各家一致、哪里有分歧、谁给了来源、哪家可能错”，并标注这是 agent 的归纳。

**导出与历史**：`cloudnest.py export <轮次目录> --format html|md|zip`——`html`/`md` 就是该目录的 `result.html`/`result.md`（缺了会从 result.json 重建，不另建目录）；`zip` 打到 `<轮次目录>/export/<目录名>.zip`，含 result.json、result.md、result.html 与该目录已有的截图（顶层图片及 `debug/`、`sources/`、`screenshots/`、`shots/` 内的图片）。`history` 与 `board` 只列 `out/` 顶层带 `result.json` 的轮次；批量与 eval 的根目录没有 result.json，看各自的 `index.md` / `summary.md`。

## 模板、批量与黄金题

- **模板**：`templates/` 下 `多AI交叉验证.md`（让各站按同一框架作答，便于逐项对照）。`run --template 多AI交叉验证`。模板里写 `{question}` 会被替换，不写则把模板全文加在问题前面。
- **批量**：`python -u cloudnest.py run --questions-file 题目.txt --interval 8 --tag 调研`。每行一题，`#` 开头与空行跳过；逐题串行，题间默认停 6 秒（`--interval 0` 关）；输出每题一个子目录 + `index.md`。
- **黄金题回归**：题目在 `eval/黄金题.md`（每行一题，`#` 与空行跳过）。跑：

  ```bash
  python -u cloudnest.py eval --limit 2          # 先跑前 2 题冒烟
  python -u cloudnest.py eval --sites doubao,yuanbao,kimi,tongyi --interval 6
  python -u cloudnest.py eval --questions eval/黄金题.md --timeout 180
  ```

  题目文件每行一题，`#` 开头、`<!-- -->` 注释行与空行跳过。输出到 `out/<时间>-eval/qNN/`（每题一轮，`tag=eval`、`mode=eval`），并在根目录写 `summary.json` 与 `summary.md`：题数、逐题成功数、各站成功率、整轮全成功题数、至少一站成功题数、耗时 p50/p95、平均字数、截断数、状态分布。失败题不中断。`--limit N` 只跑前 N 题；退出码 0 = 全部题整轮成功，2 = 有题未全成功。
- **离线单测**（不碰网络/浏览器）：

  ```bash
  python -m unittest discover -s tests -v
  ```

  覆盖清理规则（含表格/代码保真、尾部截断 55% 阈值）、结果渲染、历史/看板/导出、状态码与退出码等；另有 `tests/fixtures/` 样例结果。

## 站点选择器与维护

当前站点（`sites.json`，改版时只改这里；`calibrated_at` 记最后校准日期）：

| 站点 | id | 入口 | 输入框 | 答案节点 / 作用域 | 清理（必要时） | `calibrated_at` | 默认参与 |
|---|---|---|---|---|---|---|---|
| 豆包 | `doubao` | `doubao.com/chat/` | `div.tiptap.ProseMirror[contenteditable='true']` | `[data-testid='receive_message']` | 删 `.message-node-elapsed`；去前缀“已完成搜索，找到 N 篇资料”；尾部命中“相关视频/相关搜索/相关推荐”整行或“腾讯云/华为云社区…”行（匹配位置 ≥ 全文 55%）时截断 | 2026-12-30 | 是 |
| 腾讯元宝 | `yuanbao` | `yuanbao.tencent.com/chat/` | `div.ql-editor[contenteditable='true']` | `scope=.agent-chat__list__item--ai`；`answer=.agent-chat__bubble__content` | 删 `.hyc-follow-up-form`；尾部“需要为你画…吗？”（≥ 55%）截断 | 2026-12-30 | 是 |
| Kimi | `kimi` | `www.kimi.com/` | `div.chat-input-editor[contenteditable='true']` | `scope=.chat-content-item-assistant`；`answer=.markdown` | 尾部“💡…升级…”行（≥ 55%）截断 | 2026-12-30 | 否（`--sites kimi` 显式加入） |
| 通义千问 | `tongyi` | `www.qianwen.com/` | `div[role='textbox'][aria-multiline='true']` | `answer=.qk-markdown` | 删引用角标 `span[class*='options-item']`、多模态卡 `[class*='qk-md-has-multi-modal']`、带按钮的追问段、无 `tbody` 的重复表 | 2026-12-30 | 是 |
| DeepSeek | `deepseek` | `chat.deepseek.com/` | `textarea[name='user query'], textarea.ds-scroll-area, textarea#chat-input, div[contenteditable='true'][role='textbox']` | `scope=.ds-message`；`answer=.ds-assistant-message-main-content` | 删 `.ds-think-content`（思考过程）；暂无 clean 规则 | 已校准（2026-12-30） | 是 |

> 表格里的 DeepSeek 选择器已实测校准（2026-12-30）；改版时按维护流程重新 `probe` 并更新 `calibrated_at` / `calibrated`。

**维护流程**（某站一直超时或答案为空时）：

1. `python cloudnest.py probe --site <id>`：打开该站页面但只读 DOM，打印输入框候选、回答容器候选、按当前配置抓到的字数/节点数/尾部文本（**不会发消息**）；想验证发送与生成，直接对该站跑一次 `run --sites <id> --question "1+1=？"`。
2. 改 `sites.json` 对应站点字段：`input` 输入框；`scope` 回答消息容器（取最后一个可见的，隔离提问与旧消息）；`answer` 回答正文节点（多个节点按顺序拼接）；`drop_sel` 提取前删掉的杂项；`clean_prefix` 开头要去的固定前缀；`clean_cut` 尾部要在正文后 55% 才切的截断词；`busy` 生成中标志元素（留空用通用“停止”按钮 + 文本稳定兜底）；`stable` 正文多少秒不变算结束（默认 4.0，别调太小）；`send` 为 `enter` 或 `click` + `send_sel`。
3. `python cloudnest.py check` 体检（配置校验 + 登录态 + 输入框）。
4. `python -u cloudnest.py run --question "……" --sites <id>` 回归，确认 `status=ok`、正文无杂项。
5. 把校准日期写进该站 `calibrated_at`（并同步 `calibrated` 标记），在本文件“实测记录”里记一条。

**清理规则说明**：抓取时在离屏克隆上把 `table` 转成 Markdown 管道表（跳过空表/无 `tbody` 表，表头只留一次）、把 `pre` 包成 ``` 代码围栏，再读文本——所以通义的表格、代码块不会丢格式，也不会带“编辑 1 {”这类行号。`clean_prefix` / `clean_cut` 写在 `sites.json`，换站点不用改代码。

## DeepSeek（第 5 站）

- 入口 `https://chat.deepseek.com/`，id `deepseek`，默认随圆桌一起问；不想问它时 `--sites` 显式列站即可。
- 首次使用需 `python cloudnest.py login --sites deepseek` 扫码登录（同样存进专用 `profile/`）。
- 当前状态：**已校准**（2026-12-30）。选择器 `scope=.ds-message`、`answer=.ds-assistant-message-main-content`，`drop_sel` 删 `.ds-think-content` 思考过程；实测 11.7 秒答“云巢智协测试”四字。`check` / `probe` 同样可用；偶发“服务器繁忙”由自动重试兜底。
- 风控：连续高频提问会弹验证码（`.ds-shumei-captcha-modal`），脚本秒级 `blocked/captcha` 并提示人工点掉；豆包同理（`#captcha_container`）。

## 数据与账号安全

- **`profile/` 等同密码**：里面是专用 Edge 的配置和已登录 Cookie，拿到它等于拿到你的豆包/元宝/Kimi/通义/DeepSeek 账号。
  - 别删（删了要重新登录全部站点）；只想重置登录态时再删。
  - **绝不进 git、网盘、备份，也不拷给别人**；分享/备份项目时排除 `profile/` 与 `out/`。
- **`out/` 是隐私**：提问与回答原文，可能含个人、学业、社团等敏感内容。默认不外传；敏感题不截图、不发人。用 `python cloudnest.py clean --days 30` 清理旧结果（默认只列清单，加 `--yes` 才删）。
- **专用 Edge 与日常浏览器隔离**：独立 `--user-data-dir=<项目目录>\profile`、调试端口 9222、关闭同步与自动登录；不要拿它当日常浏览器、不要装扩展、不要登录其他账号。脚本不改页面 DOM（只在离屏副本里清理），不调用任何 AI API。
- **红线（不可越过）**：
  1. **只人工低频使用、默认一次一轮**；不写循环/定时任务自动刷，不做无人值守的自动点击。批量与 `eval` 是显式命令，只在本人明确要求时低频、串行跑（批量不并发、不重试）。
  2. **遇验证码、安全验证、访问频繁、登录失效立即停**（脚本现在秒级自动停并提示），由本人在专用 Edge 窗口里手动处理；不绕过、不换号、不伪造请求。
  3. 不开启隐身/无痕模式绕过登录或风控，不装扩展、不调 API、不破解页面。
  4. `profile/` 不进备份/git/网盘、不外传；`out/` 里敏感题不外传。
  5. 脚本只做启发式统计（共识/分歧/评分），**不是 AI 裁判**；报告里的判断由会话 agent 归纳并标注，不冒充各 AI 原话。
  6. 不做静默后台常驻：工作台/脚本由你手动启动，用完关闭。
- **手机访问（v2.6）**：默认只监听 `127.0.0.1`；用「手机访问」bat/`--host 0.0.0.0` 时，所有页面与接口（除 `/api/ping`）都要口令（`?k=`、`X-Auth-Token` 或 Cookie），口令随机 6 位、可用 `--token` 固定；只在可信 WiFi 下开启，公共 WiFi 用完关黑窗、换口令。`push_config.json` 含推送密钥：别上传/别外传（已在 `.gitignore` 与发布排除清单里）。
- 登录状态失效、被页面风控拦住（`blocked`）时脚本会停下并提示；按提示在专用 Edge 里人工处理后重试，不要反复撞。

## 目录结构

```
CloudNest\
├── cloudnest.py               核心 CLI：status / login / check / probe / run / converge / retry / followup / history / export / board / eval / clean / update-check / version
├── VERSION                    当前版本号（一行，如 2.6.0；`update-check` 拿它和 GitHub 上的同名文件对比）
├── 升级.ps1                   一键升级脚本（把新版程序文件覆盖到安装目录，保留 profile/ 与 out/，装依赖→验版本→自测）
├── sites.json                 站点配置（选择器、clean_prefix/clean_cut、captcha_sel 验证码检测、calibrated_at）
├── browser_launch.py          拉起专用 Edge（调试端口 9222，profile 在项目目录/profile）
├── report.py                  报告渲染/速览/共识分歧评分/历史/看板/导出（纯标准库，不 import cloudnest）
├── workbench.py               工作台后端（stdlib http.server，默认 127.0.0.1:8765；/api/converge、手机端 /m 与 /api/connect、口令认证、推送、站点管理）
├── ui/index.html              工作台前端（单页，内联样式/脚本；含「手机连接」弹窗）
├── ui/m.html                  手机快问页（/m：选门派→提交→进度→报告链接）
├── ui/manifest.webmanifest    PWA 清单（手机“添加到主屏幕”用）
├── ui/sw.js                   离线壳 Service Worker（只缓存静态壳，API 不缓存）
├── ui/icon-192.png / icon-512.png / apple-touch-icon.png   应用图标（非外链素材）
├── 启动云巢智协.bat            双击启动工作台（自动找 Python、首次自动装依赖；只监听本机）
├── 启动云巢智协-手机访问.bat    双击启动工作台并监听局域网（--host 0.0.0.0，供手机访问）
├── push_config.example.json   推送配置示例（复制为 push_config.json 填 Bark/ntfy/Webhook；后者不入库）
├── requirements.txt           第三方依赖：playwright + qrcode（手机连接二维码）
├── tests/                     离线单测（test_cloudnest.py / test_converge.py / test_report.py / test_workbench.py + fixtures/），共 318 个，不联网
├── publish_github.py          维护者用：发布到 GitHub（自动发现公开文件、校验敏感内容、按镜像树提交并校验 ZIP；运行程序不需要它）
├── eval/黄金题.md              黄金题回归题目（12 题，每行一题；`#` 行与 `<!-- -->` 注释行跳过）
├── templates/多AI交叉验证.md    提问模板
├── out/                       结果与历史（含 board.html、*-batch/、*-eval/；隐私，别外传；首次运行后生成）
├── profile/                   专用 Edge 登录态（等同密码；别删、别外传；首次运行后生成）
├── LICENSE                    MIT 许可
└── README.md                  本文件
```

## 已知限制

- 只支持**纯文本**提问；不发图片/文件，不指定模型或模式，答案取各站默认模式（可能带联网搜索/深度思考）。
- 共识/分歧/评分是脚本**启发式**（v2.1），只做统计层面的“像不像/有没有”，不判断对错；重要结论仍需人工或会话 agent 核对。
- 单轮五站约 30–60 秒；慢站会拖长到超时（默认 180 秒）或记 `incomplete`。
- 仅 Windows 11 + 本机 Edge + Python 3.12 + playwright 环境验证；专用 Edge 仅本机使用。
- 站点改版会失效：表现为超时/空回答，需按“站点选择器与维护”重新校准。
- 工作台默认只监听本机；手机访问需显式用 `启动云巢智协-手机访问.bat`/`--host 0.0.0.0`（局域网或 Tailscale），电脑要开机联网；断网/关黑窗手机即不可用。
- 手机端 v2.6 是「遥控器 + 快问」：登录、站点管理、站点校准等仍需在电脑上操作；手机快问一次一题，暂不提供站点管理/追问/批量。
- 推送需自备 Bark（iOS）/ ntfy / Webhook 之一；Webhook 会收到本轮标题、问题摘要、链接（不含答案正文）；推送失败不影响本轮结果。
- 跨公网直接用（端口映射/公网 IP）不在支持范围：建议 Tailscale 组网或只在可信局域网使用，并保持口令开启。
- 工作台点“停止”会结束整轮子进程：不生成 `result.json`，该轮不计入历史/看板；已完成站的 `<site>.json` 与 `progress.json` 留在 `out/<run>/`，但无法对半截轮次 `retry`（补跑需要已有 `result.json`）。
- 工作台一次只跑一轮（同一时刻一个 run；再点会提示等这一轮结束）；批量与 `eval` 在命令行跑，工作台一次问一题。
- DeepSeek 默认启用、已校准；Kimi 默认不参与（`--sites kimi` 可加入，见上）。
- 高频连续提问会触发站点风控/验证码（豆包、DeepSeek 已实测），脚本快速失败并提示；人工点掉验证码后恢复。
- 不做自动定时、批量刷题式调用；`eval` 也是人工触发的串行回归。

## 常见问题（故障排查）

| 现象 | 排查 |
|---|---|
| `check` 报 CDP 连不上 / 9222 无响应 | 先 `python cloudnest.py status`；专用 Edge 没起来时运行 `login` 或 `run` 会自动拉起；仍不行则关掉专用 Edge 残留进程再试。不要用日常浏览器占 9222 端口。 |
| 某站 `not_logged_in` | `python cloudnest.py login`（或 `login --sites <id>`）在专用 Edge 里重新扫码；登录态存 `profile/`。 |
| 某站总是 `timeout` / `empty` | 页面可能改版：`probe --site <id>` 看新 DOM，改 `sites.json`，`check` 后单站回归。 |
| 某站 `blocked` | 页面出现人机验证/访问频繁文本提示：在专用 Edge 里人工完成验证，或稍等再试；**不要反复撞**。 |
| 某站 `captcha`（秒级失败） | 页面弹出验证码/风控弹窗（豆包 `#captcha_container`、DeepSeek `.ds-shumei-captcha-modal`）：打开专用 Edge 点掉验证码再跑；`check` 会标「验证码 ⚠」。高频使用更容易触发，降频即可；**不要反复撞**。 |
| 超时但已有半截答案 | 状态 `incomplete`、`truncated=true`；可加大 `--timeout`，或之后 `retry` 补跑该轮（只重问非 ok 站）。 |
| 追问没抓到新回答 | 看 `end_reason=baseline_timeout`；可检查该站对话是否还在、加大超时，或改用普通 `run` 重新提问。 |
| 端口 8765 被占用 | 工作台自动在 8765–8794 里顺延到可用端口，用打印出的地址；也可 `--port 9000` 或关掉旧工作台。 |
| 手机扫码打不开 / 一直转圈 | 确认手机与电脑在同一 WiFi（或都用 Tailscale）；Windows 防火墙弹窗要允许“专用网络”；地址里的端口以黑窗/弹窗显示为准；手机页需带口令（`?k=…`）。 |
| 手机页提示“需要访问口令” | 用弹窗里的手机地址扫码，或手输 `--token` 口令；口令每次启动随机，固定口令用 `--token 你的口令`。 |
| 收不到推送 | 检查 `push_config.json` 是否填了至少一种渠道（Bark key / ntfy topic / webhook_url）；在「手机连接」弹窗点「测试推送」看提示；Bark 需允许通知。 |
| 工作台黑窗 | 黑窗是服务本体，别关；用完 `Ctrl+C` 或关窗退出。黑窗关闭后页面不可用。 |
| 并行/重复启动 run 报错 | 已有 run 在跑（`.run.lock`）；等它结束。若上次异常退出留下陈旧锁，请确认没有 run 在运行后再删 `.run.lock`（pid 不存活的锁会自动清）。 |
| 工作台里结果不刷新 | 确认黑窗有日志、`out/<run>/progress.json` 在更新；刷新页面（v2.4 起会自动接回进行中的那一轮）或点“重新检查”；旧轮次 id 跨秒不一致（`<ts>-converge` vs `<ts+1>-converge`）也能对上。 |
| 报告里标题层级乱了 | 回答内 `#` 会被统一降为 `####` 以免与站点 `##` 混淆，属预期行为。 |
| 想找旧结果 | `python cloudnest.py history --grep 关键词` 或打开 `out/board.html`；工作台左栏也可点。 |
| 想清旧结果 | 先 `python cloudnest.py clean --days 30 --dry-run` 看清单，确认后加 `--yes`；只删 `out/` 下超期目录。 |
| 怎么知道有没有新版本 / 怎么升级 | 工作台顶栏版本胶囊点一下，或 `python cloudnest.py update-check`；有新版本时按“下载与安装”第 5 步跑 `升级.ps1`（保留 `profile/`、`out/`）。v2.4 及更早需先手动升级到 v2.5 或更新版本一次。 |

## 实测记录

**v1（2026-12-30 15:46–15:48，四站并发）**

- 15:46 题“地理科学的学科价值体现在哪些方面？”：**4/4 成功**，总用时 **32.1 秒**（豆包 21.6 s / 元宝 23.3 s / Kimi 32.1 s / 通义 21.1 s）。
- 15:48 同题复测：**4/4 成功**，总用时 **31.2 秒**；清理杂项后正文干净。
- 登录耗时：四站逐个扫码约 3–4 分钟。
- 环境：Windows 11、Python 3.12、playwright 1.66.1（`connect_over_cdp`）、Edge 159。

**v2（2026-12-30）**

- 16:12 批量 × 模板 × 标签：`run --questions-file … --template 多AI交叉验证 --tag crosscheck --keep-raw`，题“审阅一个 Python 命令行工具 cloudnest.py……最可能踩的 3 个坑是什么？”：**4/4 成功**，总用时 **31.4 秒**（豆包 27.0 s / 元宝 25.1 s / Kimi 31.4 s / 通义 19.6 s），字数 758 / 1041 / 861 / 513，无截断、无重试、`end_reason=stable`；输出 `out/20261230-161217-batch/q01/`（含 `result.json`/`result.md`/`result.html`、`<site>.raw.html`、`progress.json`），本次 `auto_retry=0`。
- 16:29 真实验收 run：`run --timeout 120 --tag 验收`，题“用表格列 2024 巴黎奥运金牌榜前三 + Python 斐波那契前 10 项”：**4/4 成功、53.7 秒**（豆包 22.9 s / 元宝 28.9 s / Kimi 53.7 s / 通义 20.7 s），全 `end_reason=stable`，无重试；豆包/元宝/Kimi 均完整保留 Markdown 表格与代码块（B05 验证通过）。输出 `out/20261230-162914/`。当轮通义只抓到 70 字澄清短句——是抓取 bug（生成中提前判稳定），已修（`busy=button[aria-label="停止回答"]`、`stable=12s`），复测见下。
- 16:30 真实验收 followup：`followup 20261230-162914 --timeout 90 --tag 验收`，题“把斐波那契改成函数形式，只给这一处修改”：**4/4 成功、22.2 秒**，4 站答案均≠旧答案且只含新增部分（B03/B06 验证通过：追问无重发、基线剥离正确）。输出 `out/20261230-163036/`。通义本轮 5 字“已读取文件”同为上述抓取 bug 的表现。
- 16:38 通义复测：`run --sites tongyi --timeout 150 --tag 通义复测`，同题：49.8 秒、266 字、`has_table=True`，完整 Markdown 表格抓全（代码部分通义放在文件工件里，故 `has_code=False`，属站点渲染）。输出 `out/20261230-163819/`。
- 工作台冒烟：`python workbench.py --no-browser --port 8768` 实测 `/api/sites`、`/api/templates`、`/api/status`、`/api/runs`、`/` 全部 200；健康检查用 `/api/status`（`/api/health` 未实现，返回 404 属预期）。
- 16:39 DeepSeek 校准：`run --sites deepseek` 题“请回复四个字：云巢智协测试。”→ 11.7 秒、4 字全对、`stable`；已置 `default=true`、`calibrated_at=2026-12-30`。输出 `out/20261230-163925/`。
- 16:41–16:43 真实冒烟：`run --timeout 1 --no-retry` 制造 5/5 超时（`out/20261230-164026/`）→ `retry … --timeout 60` **5/5 补跑成功并原地更新同一目录**（120/271/274/254/486 字）；`eval --limit 2` 2 题 × 5 站全成功（`out/20261230-164207-eval/`，summary.md 各站 2/2）。`history`/`board`/`export html|zip`/`clean --dry-run` 由 106 项单测覆盖全绿。

**v2.1（2026-12-30）**

- 17:56 快问 `run --fast`：豆包/通义/DeepSeek 三站 **3/3 成功、29.8 秒**（20.5 / 29.8 / 16.3）。输出 `out/20261230-175640/`。
- 18:03 协同收敛真实验收：`converge` 题“COP29 最重要的三项成果”：初答 4/5（豆包超时，站点慢+自动重试 339s）、主站=腾讯元宝、评审 Kimi/通义成功、终稿 1516 字未降级、总 498 秒、退出码 2（部分成功）。输出 `out/20261230-175712-converge/`（`result.md` 三段齐全，最终答案 1461 字：3000 亿+1.3 万亿融资目标、第六条碳市场细则、损失与损害基金实质化）。
- 18:05 失败现场截图：`run --timeout 1 --sites kimi` 0/1 失败并留下 `kimi.fail.png` ✓（`out/20261230-180531/`）。
- 18:08 工作台 `/api/converge` 冒烟：curl 起一轮 `--fast` 地图投影题 → `{ok:true, mode:converge}`，`/api/runs` 识别为 converge ✓（`out/20261230-180847-converge/`；当轮豆包/DeepSeek 被风控拦下，fail.png 留存、通义终稿 69 字）。
- 18:18 验证码快速失败（调研 top3 落地）：豆包与 DeepSeek 弹验证码时，`run --sites doubao,deepseek --timeout 15` **17.5 秒**即 `blocked/captcha` 并截图（此前会烧满 240s）；`check` 标「验证码 ⚠」并给人工指引（`out/20261230-181828/`）。
- 235 项离线单测全绿；P1-1（共识剔除题干词与序号）在 `out/20261230-162914` 真数据上验证：共识只剩真实信息点（40 / 20 两枚金牌数）。

**v2.2（2026-12-30）**

- 18:32 实测协同收敛（长问题）：流水线 453.8 秒全程**静默无输出**，用户判定“卡死”——实为输出缺失，不是死锁（初答 4/5、主站元宝、评审 2 成功、终稿 2768 字）。本轮定位后，v2.2 为 converge 加**逐站实时回显**，并按需求把 **Kimi 移出默认队伍**。
- 18:48 真实验收 `converge --fast`（默认队伍已不含 Kimi）：豆包/通义/DeepSeek 3 站初答、2 站评审、终稿 111 字，**68.1 秒**完成，`[1/3 初答]→[2/3 评审]→[3/3 终稿]` 逐行即时输出；退出码 0。输出 `out/20261230-184849-converge/`。
- 18:46 工作台站点管理 API 真实回环：`/api/sites`（四站默认 + 登录态）、add/toggle/remove 往返（临时站 add→toggle 生效→remove→404）全部符合契约；`/api/ping` 报 `2.2.0`。
- 267 项离线单测全绿（converge 实时输出 9 测 + 站点管理 23 测 + 非阻塞 converge 1 测 + 版本/默认队修正）。

**v2.3（2026-12-30）**

- 19:05 工作台界面换肤「现代国潮武侠插画风」完成：白底不黄 + 墨黑/朱砂红/玄青/鎏金/竹青，手绘毛笔 SVG 九枚、零外链图片/无 emoji；江湖话术（门派・开坛论剑・华山论剑・江湖录・请教・再问・快剑・再战）落地；73 个 DOM id 保留（仅 `.tb-hex→.tb-seal`、`.slide-collapse→.side-collapse`、删 `.honey`），功能与 API 不变。
- 验收：`node --check` 脚本 OK、`tests.test_workbench` 55/55、全量 **270/270**；起 `--no-browser --port 8775` 真实桌面（1440×900）加载页面 0 console 报错，`/`、`/api/sites`、`/api/runs`、`/api/templates` 全 200；空状态文案中过时的“Kimi、通义”默认清单改为“豆包、元宝、通义、DeepSeek（Kimi 可手动加入）”。
- 版本号升至 **2.3.0**（`cloudnest.py` / `workbench.py` 同步，`tests/test_cloudnest.py` 版本断言已改）；`/api/ping` 报 `2.3.0`。

**v2.4（2026-12-30）**

- 更名与定位：蜂巢 → **云巢智协（CloudNest）**，定位「云AI江湖」；CLI `cloudnest.py`、启动器 `启动云巢智协.bat` 统一换名；版本 **2.4.0**（JSON 旧字段 `hive_version` 保留兼容）。
- 修复 19:11 实测问题（华山论剑进行中，结果区误报「这一轮没能完成 / 这一轮没有生成结果」）：根因＝工作台按发起时刻生成轮次 id `<ts>-converge`，converge 子进程按开跑时刻自建目录，跨秒时 id≠目录 → 轮询 404 → 误报。修复：`converge --out` + 工作台传 `--out=<预期目录>`；`resolve_dir` / `/api/progress` / `/api/runs` 对历史 id 跨秒（±2s）与目录名容错；界面新增「华山论剑进行中 / 正在生成…」阶段、「停止」「重新检查」，刷新或重开页面自动接回进行中的轮次。
- 验收（真工作台 8769，数据在 `out/`）：①快问 3 站 32.2s 全成功，对局中途打开页面显示「进行中」、无错误面板，完成后出结果；②华山论剑（豆包/通义/DeepSeek，`--fast`）**1 分 27 秒** 3/3 成功，返回 id 与目录名一致（`20261230-192947-converge`），中途刷新页面自动接回、终稿/评审齐全（`_rounds/`、`critiques.json`、`final.json`、`result.json/md`）；③单测 **277/277**（converge 78、workbench 60、cloudnest 55、report 84）、`py_compile` 四文件 OK、UI 内联脚本 `node --check` OK；改名残留 grep 干净。

**v2.6（2026-12-30）**

- 手机端第一阶段：手机遥控器（`--host 0.0.0.0` 局域网监听 + 访问口令：`--token` 固定或启动时随机 6 位；`?k=`、`X-Auth-Token`、Cookie 三种认证）、顶栏「手机连接」弹窗（二维码 SVG、手机/局域网/本机地址、口令一键复制、推送状态与「测试推送」）、手机快问页 `/m`（选门派/快剑/实时进度/报告链接）、一轮完成推送（Bark / ntfy / Webhook；`push_config.json` 不进仓库）、PWA 清单 + 离线壳 SW + 图标；新增 `启动云巢智协-手机访问.bat`、`push_config.example.json`、`ui/m.html`、`ui/manifest.webmanifest`、`ui/sw.js`、`ui/icon-*.png`。
- 修复多标签并发 `ready_timeout`：`wait_ready` 原为 `locator.wait_for(state="visible")`（依赖页面渲染循环，后台标签被浏览器节流时明知输入框可见也一直等到超时；4 站并发实测 3/4 站 `ready_timeout`），改为显式 `evaluate` 轮询输入框是否可见；修复后 4 站并发 CLI 实测 **4/4 成功**（87.7s，`out/20261230-232705/`）。
- 真实 Edge 验收（23:30–23:34；真工作台 `--host 0.0.0.0 --token TEST12` + 专用 Edge 已登录 + 真实四站）：①「手机连接」弹窗显示口令/手机地址/二维码/推送状态，测试推送送达 1 条；②手机 390×844 快问页提交“为什么冬天白天比夏天短” → **4/4 完成**（用时 89.8s；豆包 102 字、元宝 95 字、通义 117 字、DeepSeek 88 字），按钮回到“请教群侠”，点报告链接打开完整结果（4 站齐全、本轮结果、复制 Markdown、导出 HTML）；③完成推送收到 1 条（标题「云巢智协 · 本轮完成」，含问题/成功数/链接，带自定义头 `X-Test`）；④错口令/无口令显示口令页，输对后进入；全程 0 条 console 报错；截图 `docs/v26-ui-*.png` 共 7 张。同流程连跑 2 次 4/4（`out/20261230-232957/`、`out/20261230-233239/`）；首轮 23:12 曾因上述 `ready_timeout` 0/4 失败，修复后通过。⑤无局域网 IP 时 `api_connect` 不生成二维码并给提示（单测覆盖）。
- 单测 **318/318**（cloudnest 68、converge 78、report 84、workbench 88）、`py_compile` 四文件 OK、`ui/index.html` 与 `ui/m.html` 内联脚本 `node --check` OK。

**v2.5（2026-12-30）**

- 版本检查：`python cloudnest.py update-check` 联网对比仓库 `VERSION`（先走 GitHub contents API，失败退 raw），退出码 0=已是最新 / 3=有新版本 / 2=检查失败，`--json` 供工作台调用；工作台 `/api/update-check` 带 10 分钟缓存（`?force=1` 强制刷新），顶栏版本胶囊显示 `v2.5.1` 并在启动时自动检查，发现新版时底部弹「发现新版本」提示条，可「复制升级指令」发给 DSH 或按 README 手动升级。
- 一键升级：`升级.ps1`（UTF-8 BOM；`-Dest` 指定安装目录、`-NoTest` 跳过自测）用 robocopy 覆盖程序文件并排除 `profile/`、`out/`、`docs/`、`__pycache__`、`*.log`、`.run.lock`，随后 `pip install -r requirements.txt`、`python cloudnest.py version`、离线自测。实测：临时目录模拟旧安装（`VERSION=2.4.0` + `profile/keep.txt` + `out/keep.txt`）→ 升级后 `cloudnest.py`/`VERSION` 均为 2.5.0，`profile/keep.txt`、`out/keep.txt` 原样保留，293 项自测通过（2 项依赖真实 `out/` 样本的用例自动跳过）。
- 单测 **293/293**（cloudnest 65、converge 78、report 84、workbench 66）、`py_compile` 四文件 OK、UI 内联脚本 `node --check` OK。

## 非官方声明与使用须知

**非官方声明**：云巢智协（CloudNest）是个人开源学习项目，与豆包、腾讯元宝、通义千问、DeepSeek、Kimi 等 AI 平台及其关联方**没有任何关联、合作、授权或赞助关系**；界面与文档中出现的平台名称仅用于说明兼容性，相关名称与商标归各自权利人所有。本工具**不提供、不代理、不转售**上述平台的任何服务，也不代表上述平台的官方立场。

**使用须知**（使用本工具即表示你已知悉并同意）：

- 仅限**个人学习、研究、非商业用途**；使用前请自行阅读并遵守各 AI 平台的用户协议与隐私政策，由你自行判断自动化访问是否符合其条款。
- **禁止**：批量或高频抓取、多账号或共享账号轮换、绕过登录/验证码/访问限制、把本工具或抓取结果用于收费服务、转售、代运营或其他商业用途。
- 本工具**不破解、不绕过任何登录、验证码或风控措施**；遇到验证码、登录失效或风控时程序会停止并提示你人工处理，请遵守提示。
- 各平台生成的内容，其权利归属与使用限制以各平台规则为准；你生成的提问、回答与报告默认只保存在本机，**请勿公开传播他人生成内容或未经许可的数据**。
- 因使用本工具产生的任何后果（包括但不限于账号限流、封禁、数据丢失、第三方索赔）由使用者自行承担；作者不承担任何直接或间接责任。
- 想做到**零条款风险**，请改用各平台**官方 API**（付费、合规、稳定），或手动在各平台网页操作。

本工具按“现状”提供，不附带任何明示或暗示的担保（详见 [LICENSE](LICENSE)）。

## 许可

MIT License，详见 [LICENSE](LICENSE)。可自由使用、修改、分发；请保留版权与许可声明。
