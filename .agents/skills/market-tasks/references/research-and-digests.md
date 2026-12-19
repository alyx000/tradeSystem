# 每日慧博研报速读

本契约用于 Codex 自动化「每日慧博研报速读（Computer Use）」。工作目录为原自动化指定的项目运行根目录，日期取上海当地自然日。输出用简体中文，归属到具体研报或机构，区分事实、预测与待核问题。禁止买卖建议和价格目标。

## 启动与选篇

1. 完整读取仓库 `AGENTS.md`、[市场任务说明](../SKILL.md)和本契约。先取 `day=$(TZ=Asia/Shanghai date +%F)`，运行 `scripts/project-python -B scripts/workflows/huibo_helper.py should-run --date "$day"`。`should_run=false` 时只回报日期及原因并结束。`pre_trade_day` 是交易日前一日，保留报告日期及各来源实际日期。
   仅在原自动化指定的运行目录执行。`should-run` 放行后、访问终端及下载前，静态核对本机 `scripts/workflows/research-digest-workflow.mjs` 是否处理 `opts.driveFolderId` 并把云盘参数交给 `scripts/workflows/huibo_input_audit.mjs`，审计模块应核对 `google_drive` 回执并记录 `drive_staging_removed`。其他工作树的旧版本可能只支持本地目录。能力缺失时报告版本缺口，禁止换目录、替换脚本、改走本地长期归档或跳过审计。
2. 用 Computer Use 操作慧博终端 `com.shhy.macHB`，进入「热点研报追踪」。仅从本次 app state 取得 `sys.hibor.com.cn/redian/HotReport` 当前地址，确认 `abc`、`def`、`vidd`、`keyy`、`xyz` 均有值。缺失时报「无法读取慧博终端当前 URL」并停止。重新登录后重新取址并更新本轮导出的 `HUIBO_HOT_REPORT_URL`。终端 UI 承担导航、身份确认和下载；旧 launchd、脚本读取可访问性、旧 URL、缓存列表和直连 PDF 均不能替代。敏感参数、登录信息与 webhook 不进入聊天或公开回执。
3. 从仓库根运行下列命令。`current_url` 只从上一步传入当前进程；先清除可能优先于 URL 的旧列表覆盖。`run` 是过程目录，`pdf` 是本次独占的临时工作目录。Google Drive 的私人「慧博研报」文件夹是唯一长期 PDF 归档，`drive_folder` 取当次任务指定的文件夹 ID。初次预筛和正式重采使用同一个五日窗口及十篇上限。如果五日窗口或分页是否完整无法证实，按实际取得的候选数报告覆盖。

```sh
run="$PWD/data/runs/research-digest/$day"
stage=$(scripts/project-python -B -c 'import tempfile; print(tempfile.mkdtemp(prefix="huibo-drive-"))')
pdf="$stage/downloaded/$day"
test -n "$stage" && test -n "$drive_folder" || exit 1
mkdir -p "$run" "$pdf"
unset HUIBO_HOT_REPORT_JSON
export HUIBO_HOT_REPORT_URL="$current_url" HUIBO_REFRESH_URL_FROM_APP=0 HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD=0
export HUIBO_REPORT_PDF_DIR="$pdf" HUIBO_RAW_DIR="$pdf"
scripts/project-python -B scripts/workflows/huibo_helper.py collect --date "$day" --window-days 5 --mode desktop_terminal --out "$run/candidates.json" --texts-out "$run/texts.json"
scripts/project-python -B scripts/workflows/huibo_helper.py prescreen --candidates "$run/candidates.json" --texts "$run/texts.json" --reader-cap 10 --out "$run/prescreened.json"
```

## 下载前跨日查重和云盘归档

1. 使用 Google Drive 技能和连接器。按任务中指定的文件夹 ID 回读元数据，确认是本人未共享目录。整个批次从查重到上传核验单实例执行，遇同一任务并发先等已有批次结束再重新查重。按本地历史云端回执和文件夹实际内容双向核对，文件夹用 `list_folder_page` 遍历到没有下一页，不能只取首页。查不到权限、查询中断、重复文件或身份冲突都必须先查明，不能当作云盘无此文件。
2. 在任何慧博下载点击前按本批与跨日期的 `report_id`、完整标题（含机构、证券代码、研报日期或期号）去重。报告 ID 会受列表日期和重排影响，核对全题和原始期次，汇总、周报、修订稿等不同版本分开。禁止凭相似词命中。已入云的原件先核文件夹、文件 ID、原报告身份、文件大小、SHA-256 和私有状态。从 Drive 读取原始 PDF 到本轮 `$pdf/<report_id>.pdf`，复算 SHA-256 对齐云端。只从云盘取本轮需要的临时副本，不再向慧博请求这篇或重复上传。记录 `origin=drive`、首次归档依据、本轮回读凭证。ID 变化时附经复核的 `original_report_id`。取回失败仅重试取回。
3. 仅云端未命中项走下节的终端核题、下载与重登流程。稳定落盘后复查全批及历次云端 SHA-256 和全题，下载标记可能造成同文异哈希，核对页数与正文。先排除错篇，再复用同篇。新篇用 `upload_file` 以 PDF 原格式上传到指定文件夹，文件名精确匹配候选原题。标题结尾的 `-YYMMDD` 改为开头的 `20YYMMDD `，其余原文完整保留，斜线、反斜线、回车、换行、制表符替换为下划线，最后附 ` [report_id].pdf`。上传前再查云端，超时或回执不明先回查，禁止盲目重传。回读 `get_file_metadata` 的 `id,name,parents,size,mimeType,sha256Checksum,shared,webViewLink`，确认父目录、完整标题、未共享、大小和 SHA-256 与上传前一致。记录 `origin=terminal`，留存脱敏云端凭据与标题、源文件哈希的对应。不得上传会话、业务数据或其他下载文件。
4. 云盘不可用时停止新增下载，报告受阻环节。仅经云端核实的原件进入有效数。禁用本地长期 PDF 归档。任何退出路径都逐项复核并清理本轮的下载中转、云端取回、审计和阅读副本，只清理本轮创建且哈希仍匹配的文件。包括工作流启动前失败、审计重试、重采漂移和发布后。工作流在云盘模式自动清理已核验的暂存输入，另核对原始中转、残留和临时文件夹。唯一原件云端未核实，先重试归档，仍失败则隔离并报出待处理项，不误删。保留本地非 PDF 速读、配图和审计记录。不得新增 PDF 备份、拷贝到复验目录或删除其他文件。

## 新篇逐篇下载和全表独立复核

1. 按预筛全表逐篇取 `candidate.report_id`、`candidate.title`、`candidate.read_url`。缺 ID 时重新预筛。每篇回到列表，或用本篇地址在终端定位；榜单未显示时用终端研报搜索查完整标题。先核对当前详情或预览的完整标题，再点该篇下载。核对机构、对象、期号或日期等易混位置；上一篇的预览和列表可见行数都不能作为本篇证据。
2. 每次点击前后记录本地文件快照。能指定路径就直接保存为 `$pdf/<report_id>.pdf`。只能落到 `~/Downloads` 时，先按文件名、修改时间与大小找出本次变化，查看文件是否仍在写入。延迟落盘时在同一候选下短时复查，待文件稳定、可读再计算 SHA-256，随即暂存并核对两处字节相同，按上节归档到云盘。若多份变动无法对应，重新定位取证。逐篇保留 UI 标题、前后快照、mtime、大小及源文件和归档哈希；同一文件夹的未变化旧文件无需逐轮散列。
3. 当前标题仍为上一篇或与其他候选重复哈希，记 `duplicate_current_report`，回榜重新定位。遇 `mb404`、请求错误、真实下载失败或复查后仍无对应文件，必须经 Computer Use 真实退出、重启并使用记住的密码重新登录，重新取址、回榜、重试同一篇至少一次，之后才能记 `terminal_pdf_missing` 或 `terminal_download_no_new_file`。保存 `report_id`、完整标题、原因和尝试证据。
4. 交给未参与下载的**独立子 agent**。验证者读预筛原表，逐篇独立核查云盘原件和临时副本。新篇查 UI 证据和全部前后快照，复用项查原归档与本轮云端回读证据，逐篇核验身份、PDF 可读性、文件名、mtime、大小与唯一 SHA-256，并写 `$run/download_validation.json`。回执顶层写 `storage=google_drive`，将逐篇记录按预筛原顺序写入 `rows`。通过项附 `origin`（`terminal` 或 `drive`）和 `drive`（连接器回读的 `id`、`title`、`parent_ids`、`size`、`mime_type`、`sha256_checksum`、`shared`）。`archived_pdf` 为兼容字段，指向当次临时阅读文件。每项写 `report_id`、`title`、`archived_pdf`、`sha256`、`status`、`reason`，通过项记 `verified`，缺失项列具体原因。回执记录 `date`、`prescreened_count`，给出 `download_validation_pass`、`verified_downloaded_count`、`missing_pdf_count`、缺失清单和阻断原因。主动检查榜外候选、错篇/近似标题、重复下载、未回榜或搜索、无重登证据、提前收尾/提前发布，以及误计中转文件。
5. 审计通过须覆盖全部预筛候选，归档 PDF 为零时禁止启动正式阅读或发布。初审失败，只补缺失或错配项，每轮追加快照、哈希和原因，然后由独立角色复验全表；最多三轮 `validation_retry=1..3`。仍可重试就继续；三轮仍失败，列出缺失项及三轮证据后停止。部分发布仅限用户在**当次**明确说「允许部分发布」，须列完整缺失清单，仅使用逐篇核验通过的 PDF，按部分覆盖回执。

## 正式阅读与发布

通过独立下载审计后，留存预筛顺序、逐篇 ID、完整标题和归档 SHA。工作流会重新采集和预筛。把独立回执通过 `--download-validation` 交给正式工作流。程序核对云盘回执与临时文件，复核重采后的完整名单和顺序，并在派读第一篇前逐一核对本轮全部待传副本与归档的 SHA，将结果保存为 `$run/workflow_input_audit.json`。工作副本和临时目录不计入下载数。出现漂移时拦住阅读或发布，按新清单处理差异并重新独立复核。已授权将这些经审计的 PDF 原文交给 Antigravity。

```sh
node scripts/workflows/research-digest-workflow.mjs daily --date "$day" --drive-folder-id "$drive_folder" --download-validation "$run/download_validation.json" --reader-cap 10 --reader-concurrency 10 --reader-max-attempts 2 --preflight --publish --include-base-digest
```

上面的命令要求全量通过。只有用户当次明确允许部分发布，才可额外传 `--allow-partial-downloads`，保留整份含缺失行的独立回执。程序排除未验证行，回执分列全表下载审计和获准阅读子集的校验结果。

正式任务执行新一轮 collect、prescreen、download、read、finalize、publish，禁止 `--resume` 和直连下载。同日目录已有正式任务时，`workflow_already_running` 表示该轮仍在执行，读取其回执，避免重复发送。正式运行结束核对 `workflow_input_audit.json` 的 `drive_staging_removed`、Reader 临时副本清理回执和实际残留。用 `invocation_id` 对齐本轮 `state.json`、`published.json`、`events.jsonl` 和 `data/reports/research-digest/$day.md`；以同轮发布事件与回执报告 Reader 成功篇数、排序使用模型/降级及钉钉投递结果。下载为零或 Reader 成功为零时报告失败及事件原因；未执行项写「未执行／未计算」，部分成功注明分母。单独补图不重新发布。

## 根据最终正文配图

1. 正式报告生成后，先读最终 Markdown。按主题列出每张图要表达的一句话、支持它的正文段落、机构或案例、数字及单位、分母、年份、事实或预测、待核问题。并列主题用分区排版；箭头须有正文支持的因果或时间顺序。只有具有可比数字和明确分母时才绘制比例图。慧博榜单热度、产能、产量、订单、交付、融资和收入分别标注。
2. 读取 当前环境的 `imagegen` 技能说明，仅用内置 `image_gen`。信息简单可一张，内容丰富用总览和按需拆分的专题图，通常总览加二至四张专题，必要时继续拆。专题写清核心逻辑、量化证据和时间口径、公司或场景、来源、证据边界与待核问题。所有数字与产业结论以上述最终正文为限；排名降级及来源缺口按实际披露。禁止占位图、代码绘图或自行切换 CLI/API。
3. 逐张检查中文、日期、数字与单位、分母、来源、归属及图形含义。只定向修正有误图片，保留旧稿。总览使用 `data/reports/research-digest/YYYY-MM-DD-core.png`，专题依次为 `YYYY-MM-DD-deep-01.png` 等；已有文件加版本后缀。保存整套提示词、修订及最终图路径、正文与图片 SHA。配图不改写已发布 Markdown 或其哈希，不额外推送。跳过或正式报告失败不画成功摘要，工具失败记录实际状态。

最终简报列出日期、是否跳过、`candidate_count`、`prescreened_count`、`downloaded_count`（独立验证的云端有效 PDF，分别列出本轮新增和跨日复用）、云盘链接、本地 PDF 清理情况、`missing_pdf_count`、`reader_success_count`、`ranker_status`、`pushed`、本地报告路径、图片张数和状态。附全套最终本地图片路径并逐张展示。失败时列阻断项与证据。

---

# 其他摘要与研报查询

以下是独立任务。每日慧博研报速读到上面的最终简报结束，禁止顺带启动其他采集、阅读或发布。

## 研报速读（research-digest）

日常慧博生产只用本文件顶部的命令。普通研报查询可按下列口径核对巨潮、海外评级及行业覆盖。`trend --backfill` 会补采缺失日，不能用作只读查看。

```bash
scripts/project-python scripts/main.py research-digest trend --recent-n 10 --top 15 --json
```

- **A股段** ← 巨潮 cninfo `get_research_report_list`（provider registry，主源 akshare `stock_rank_forecast_cninfo`）：取评级 + **评级变化 / 前次评级 / 目标价区间**；按机构聚合去重，`_cn_score` 排序——**鞠磊框架（teacher_notes#91）「首次覆盖」权重最高**（首次覆盖 +3.0 > 调高/上调 +1.5 > 调低 -1.0），signal 标签含 `首次覆盖 / 评级上调 / 多家覆盖`。
- **美股段** ← yfinance `get_us_rating_changes`（registry，新增 capability）：**只取方向变动** `init/up/down/reinit`（剔除 maintain/reiterate），按精选股票池（`RESEARCH_DIGEST_US_TICKERS` 或内置龙头池）逐 ticker 拉 `upgrades_downgrades`，美东窗口过滤（默认近 5 日）。源时效稀疏，**窗口内无变动 → 显式标注「无符合条件」，不冒充**（429/全失败也降级成空段，日志可区分、MD 暂不区分，留 v2）。

- **Top3** ← `ranker.pick_top3`：A股 / 美股各软保证 ≥1，某侧空则全给另一侧（不编造）；美股侧 `init`（首次覆盖）优先。
- **LLM 叙事（受控）**：仅对**已拉到的真实条目**补 `theme/one_liner` 两软字段（Antigravity，独立 `build_antigravity_runner`，超时/缺失/解析失败自动降级纯结构化）。**A股默认不叙事**（`cn_narrate=False`），美股默认叙事；事实为主键，LLM 不得新增/改 ticker/code/firm（三级 fallback 防幻觉）。
- **守红线**：红线只扫 LLM 生成的 `theme/one_liner`（含中英目标价/买入等关键词 + `neutralize_rating` 把"买入/Buy"中性化为"偏多档"）；**用户/源侧事实层（评级原文、目标价区间）不扫**——红线约束 AI 生成、不约束取数。
- **行业覆盖趋势（trend）** ← 数据底座 = `raw_interface_payloads.research_report_list`（随 `cmd_post` post_extended 每日落库，`enabled_by_default=True` + `preserve_nonempty_on_empty=True`[非空 payload 不被瞬时空窗抹掉；真空日首写 `empty` 与迟到回填 `empty`→非空 均不受影响]；历史缺口 `--backfill N` 手动回补：幂等完成态=**非空 success**（`empty` 日每轮重采——cninfo 迟到回填是常态，empty 不是最终态，重采安全性由 preserve 守卫保证）、按返回 `status` 计数[provider 失败不抛异常]、日历缺口显式告警）。口径：**占比（share of voice）而非绝对篇数**（cninfo 月末批量脉冲免疫）+ **有效日窗口**（cninfo 存在合法真空日，`status='empty'` 不进分母；空日判定读 `raw_interface_payloads.status/row_count`，有效日不足 2×recent-n 自动扩容重读一次并告警）。输出全 [事实] 计数，趋势解读由消费方标 [判断]，不构成买卖建议。**定位边界（2026-07-06 严格时序实测，单期样本）**：覆盖 Δpp 与后 1~2 日板块涨跌 Spearman≈0（+0.09/−0.10）、与同窗口行情也≈0（+0.01）——本指标是**卖方研究议程日历**（如中报季食品饮料覆盖脉冲），与短期板块轮动正交，**不得当短线方向先验**；「覆盖上行×行情未动=关注积累 / 覆盖上行×行情大涨=拥挤确认」属周~月尺度假设，待数据积累一个月后按 10/20 日 horizon 重测。

慧博 PDF 按本文顶部的 Google Drive 流程归档和查重。只清理已核实的本轮临时副本与过期摘要，云端原件长期保留。

- 依赖 env：`DINGTALK_WEBHOOK_TOKEN/SECRET`（`~/.config/tradeSystem.env`，推送）、可选 `ANTIGRAVITY_BIN`/`LLM_MODEL`/`LLM_TIMEOUT_SECONDS`（默认 180，launchd 下 LLM 启动慢；`LLM_MODEL` 不设时由 Antigravity CLI 使用默认/自动模型）、`RESEARCH_DIGEST_US_TICKERS`（美股池，不设走内置）、慧博可选 `HUIBO_MODE`/`HUIBO_HOT_REPORT_JSON`/`HUIBO_HOT_REPORT_URL`/`HUIBO_REPORT_TEXT_DIR`/`HUIBO_REPORT_PDF_DIR`（慧博终端下载目录）/`HUIBO_READER_CONCURRENCY`/`HUIBO_ALLOW_EXTERNAL_PDF_LLM`/`HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD`（默认关闭，仅兼容旧 URL 下载）/`HUIBO_API_BASE_URL`/`HUIBO_API_TOKEN`。A股 cninfo 免 key、yfinance 免 key；`--dry-run` 对齐现有语义，不调 Antigravity。

## 业绩预告/快报速报（earnings-digest）

全市场业绩预告（`forecast_vip`）+ 业绩快报（`express_vip`）每日采集存档 + 推送，**工作日 + 周日 22:00** 自动跑（launchd `com.alyx.tradesystem.earnings-digest`，周日档供周日复盘；周六不跑——周六公告由周日 3 日回看窗口覆盖；**不进 `main.py schedule` APScheduler**），也可手动：

**注意**，`earnings-digest daily --dry-run` 仍可能写入采集数据，只省略 Markdown 和推送。需要加长补采窗口时核对 `--lookback-days` 及授权。

要点：

- **采集层零筛选**：8 类预告 type + 修正公告 + 快报全量整行落 `raw_interface_payloads`（接口 `earnings_forecast` / `earnings_express`），筛选只发生在渲染层 Top 榜。
- **水位线增量**：只推 `ann_date` 晚于上次 success 采集日的新公告（周日推过的周末公告周一不重复；empty/failed 不推进水位线防镜像迟到公告丢失）。
- **次日缺口验证（着重段）**：「次日」=预告后的下一交易日；**开盘跳空 ≥2% 触发**（env `EARNINGS_DIGEST_GAP_THRESHOLD_PCT` 可调，保留「缺口」身份）；**市场投票方向取「次日收盘涨跌」符号**（收盘价才是市场对预告投出的真实一票，开盘脉冲常盘中回补/反转——高开低走的票按开盘会被误标超预期确认，按收盘正确翻为⚠️利好不及预期）输出 2×2 标签（✅超预期确认 / ⚠️利好不及预期 / 💡利空出尽 / ❌暴雷确认；收盘恰平昨收＝缺口完全回补→➖中性标签保留可见）；行渲染并列「跳空X% → 收盘Y%」；严格缺口 / 一字板按**开盘**口径标注；缺口段按 |收盘涨跌| 降序截断；交易日行情故障会渲染可见警示，不静默装空日。
- **五段渲染**：① 持仓/关注命中（不筛）② 缺口验证（截 30 条+尾注）③ 申万行业 Top5 ④ 分类计数 ⑤ 净利中值 ≥5000 万 Top 榜（env `EARNINGS_DIGEST_MIN_PROFIT_WAN` 可调；forecast/express 分开排名）。快报附「vs 此前预告区间」位置标签（90 天历史存档回看）。①⑤ 命中/Top 候选票附「vs 一致预期」列（口径三：券商全年预测中值×历史 H1 占比折算隐含中报预期，±10% 判超/符/低，标 `[判断·H1占比折算]`；亏损/无覆盖显示暂无；`--no-consensus` 关闭，每股 2 次外网调用）。
- **空窗口日不推送**（淡季静音）；MD 落 `data/reports/earnings-digest/YYYY-MM-DD.md`。
- 依赖 env：`TUSHARE_TOKEN` + 钉钉两变量；红线口径：预告数字属事实层取数（非 AI 生成），不做关键词过滤。

## 交易认知沉淀定时推送（cognition-digest）

按窗口对 `cognition-evolution` 沉淀下来的交易认知做**只读**汇总推送钉钉，三个独立周期各挂自己的 per-task launchd（**不进 `main.py schedule` APScheduler**）：

- **recent3d**（`com.alyx.tradesystem.cognition-digest-recent3d`）：每天 18:30，近 3 日窗口。
- **weekly**（`com.alyx.tradesystem.cognition-digest-weekly`）：每周日 20:00，近 7 日窗口。
- **monthly**（`com.alyx.tradesystem.cognition-digest-monthly`）：每月 1 号 09:00，近 30 日窗口。

手动入口（在 `scripts/` 目录运行）：

```bash
scripts/project-python scripts/main.py cognition-digest recent3d --dry-run
scripts/project-python scripts/main.py cognition-digest weekly --dry-run
scripts/project-python scripts/main.py cognition-digest monthly --dry-run
```

- **取数**：只读认知三表（`trading_cognitions` / `cognition_instances`），按日历日窗口（非交易日）算**热度**（窗口内实例数）+ **共识**（不同老师数，按 name 归并防重复计数）+ **新增**（`created_at` 落窗口），排序后取各窗口 Top-N。`total_instances` / `teacher_names` 只数非弃用认知的窗口实例。
- **Antigravity 建议（受控）**：对汇总结果补「体系 / 方向」两类建议，复用 `build_antigravity_runner` + `REDLINE_KEYWORDS` 红线护栏（structural L1 校验 + 非字符串 bullet 丢弃 + 关键词中性化）；`--no-llm` 或 Antigravity 不可用 / 命中红线 → 整段模板兜底。
- **只读边界**：用 SQLite `mode=ro` URI 连接，**不 migrate / 不 commit / 不改 schema / 不写 user_version**；与 `cognition-evolution` skill 的**手动写入闭环**严格区分（本命令永不写库）。
- **空窗口**：窗口内无活跃认知 → 跳过推送（对齐钉钉减负），`--dry-run` 仍打印。
- 依赖 env：`DINGTALK_WEBHOOK_TOKEN/SECRET`（推送）、可选 `ANTIGRAVITY_BIN`/`LLM_MODEL`/`LLM_TIMEOUT_SECONDS`（默认 180）。
