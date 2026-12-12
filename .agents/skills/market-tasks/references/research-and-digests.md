# 每日慧博研报速读

本契约用于 Codex 自动化「每日慧博研报速读（Computer Use）」。工作目录为 `/Users/alyx/tradeSystem`，日期取上海当地自然日。输出用简体中文，归属到具体研报或机构，区分事实、预测与待核问题。禁止买卖建议和价格目标。

## 启动与选篇

1. 完整读取仓库 `AGENTS.md`、[市场任务说明](../SKILL.md)和本契约。先取 `day=$(TZ=Asia/Shanghai date +%F)`，运行 `python3 scripts/workflows/huibo_helper.py should-run --date "$day"`。`should_run=false` 时只回报日期及原因并结束。`pre_trade_day` 是交易日前一日，保留报告日期及各来源实际日期。
2. 用 Computer Use 操作慧博终端 `com.shhy.macHB`，进入「热点研报追踪」。仅从本次 app state 取得 `sys.hibor.com.cn/redian/HotReport` 当前地址，确认 `abc`、`def`、`vidd`、`keyy`、`xyz` 均有值。缺失时报「无法读取慧博终端当前 URL」并停止。重新登录后重新取址并更新本轮导出的 `HUIBO_HOT_REPORT_URL`。终端 UI 承担导航、身份确认和下载；旧 launchd、脚本读取可访问性、旧 URL、缓存列表和直连 PDF 均不能替代。敏感参数、登录信息与 webhook 不进入聊天或公开回执。
3. 从仓库根运行下列命令。`current_url` 只从上一步传入当前进程；先清除可能优先于 URL 的旧列表覆盖。`run` 是过程目录，`pdf` 是唯一下载成果目录。初次预筛和正式重采使用同一个五日窗口及十篇上限。如果五日窗口或分页是否完整无法证实，按实际取得的候选数报告覆盖。

```sh
run="$PWD/data/runs/research-digest/$day"
pdf="$PWD/data/reports/huibo/downloaded/$day"
mkdir -p "$run" "$pdf"
unset HUIBO_HOT_REPORT_JSON
export HUIBO_HOT_REPORT_URL="$current_url" HUIBO_REFRESH_URL_FROM_APP=0 HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD=0
export HUIBO_REPORT_PDF_DIR="$pdf" HUIBO_RAW_DIR="$pdf"
python3 scripts/workflows/huibo_helper.py collect --date "$day" --window-days 5 --mode desktop_terminal --out "$run/candidates.json" --texts-out "$run/texts.json"
python3 scripts/workflows/huibo_helper.py prescreen --candidates "$run/candidates.json" --texts "$run/texts.json" --reader-cap 10 --out "$run/prescreened.json"
```

## 逐篇下载和独立复核

1. 按预筛全表逐篇取 `candidate.report_id`、`candidate.title`、`candidate.read_url`。缺 ID 时重新预筛。每篇回到列表，或用本篇地址在终端定位；榜单未显示时用终端研报搜索查完整标题。先核对当前详情或预览的完整标题，再点该篇下载。核对机构、对象、期号或日期等易混位置；上一篇的预览和列表可见行数都不能作为本篇证据。
2. 每次点击前后记录本地文件快照。能指定路径就直接保存为 `$pdf/<report_id>.pdf`。只能落到 `~/Downloads` 时，先按文件名、修改时间与大小找出本次变化，查看文件是否仍在写入。延迟落盘时在同一候选下短时复查，待文件稳定、可读再计算 SHA-256，随即归档并核对两处字节相同。若多份变动无法对应，重新定位取证。逐篇保留 UI 标题、前后快照、mtime、大小及源文件和归档哈希；同一文件夹的未变化旧文件无需逐轮散列。
3. 当前标题仍为上一篇或与其他候选重复哈希，记 `duplicate_current_report`，回榜重新定位。遇 `mb404`、请求错误、真实下载失败或复查后仍无对应文件，必须经 Computer Use 真实退出、重启并使用记住的密码重新登录，重新取址、回榜、重试同一篇至少一次，之后才能记 `terminal_pdf_missing` 或 `terminal_download_no_new_file`。保存 `report_id`、完整标题、原因和尝试证据。
4. 交给未参与下载的**独立子 agent**。验证者读预筛原表、UI 证据、全部前后快照和唯一归档，逐篇核验身份、PDF 可读性、文件名、mtime、大小与唯一 SHA-256，并写 `$run/download_validation.json`。将逐篇记录按预筛原顺序写入 `rows`。每项写 `report_id`、`title`、`archived_pdf`、`sha256`、`status`、`reason`，通过项记 `verified`，缺失项列具体原因。回执记录 `date`、`prescreened_count`，给出 `download_validation_pass`、`verified_downloaded_count`、`missing_pdf_count`、缺失清单和阻断原因。主动检查榜外候选、错篇/近似标题、重复下载、未回榜或搜索、无重登证据、提前收尾/提前发布，以及误计中转文件。
5. 审计通过须覆盖全部预筛候选，归档 PDF 为零时禁止启动正式阅读或发布。初审失败，只补缺失或错配项，每轮追加快照、哈希和原因，然后由独立角色复验全表；最多三轮 `validation_retry=1..3`。仍可重试就继续；三轮仍失败，列出缺失项及三轮证据后停止。部分发布仅限用户在**当次**明确说「允许部分发布」，须列完整缺失清单，仅使用逐篇核验通过的 PDF，按部分覆盖回执。

## 正式阅读与发布

通过独立下载审计后，留存预筛顺序、逐篇 ID、完整标题和归档 SHA。工作流会重新采集和预筛。把独立回执通过 `--download-validation` 交给正式工作流。程序核对日期归档，复核重采后的完整名单和顺序，并在派读第一篇前逐一核对本轮全部待传副本与归档的 SHA，将结果保存为 `$run/workflow_input_audit.json`。工作副本和临时目录不计入下载数。出现漂移时拦住阅读或发布，按新清单处理差异并重新独立复核。已授权将这些经审计的 PDF 原文交给 Antigravity。

```sh
node scripts/workflows/research-digest-workflow.mjs daily --date "$day" --download-validation "$run/download_validation.json" --reader-cap 10 --reader-concurrency 10 --reader-max-attempts 2 --preflight --publish --include-base-digest
```

上面的命令要求全量通过。只有用户当次明确允许部分发布，才可额外传 `--allow-partial-downloads`，保留整份含缺失行的独立回执。程序排除未验证行，回执分列全表下载审计和获准阅读子集的校验结果。

正式任务执行新一轮 collect、prescreen、download、read、finalize、publish，禁止 `--resume` 和直连下载。同日目录已有正式任务时，`workflow_already_running` 表示该轮仍在执行，读取其回执，避免重复发送。日期归档 PDF 独立保留，缓存清理只处理工作副本及过期摘要。用 `invocation_id` 对齐本轮 `state.json`、`published.json`、`events.jsonl` 和 `data/reports/research-digest/$day.md`；以同轮发布事件与回执报告 Reader 成功篇数、排序使用模型/降级及钉钉投递结果。下载为零或 Reader 成功为零时报告失败及事件原因；未执行项写「未执行／未计算」，部分成功注明分母。单独补图不重新发布。

## 根据最终正文配图

1. 正式报告生成后，先读最终 Markdown。按主题列出每张图要表达的一句话、支持它的正文段落、机构或案例、数字及单位、分母、年份、事实或预测、待核问题。并列主题用分区排版；箭头须有正文支持的因果或时间顺序。只有具有可比数字和明确分母时才绘制比例图。慧博榜单热度、产能、产量、订单、交付、融资和收入分别标注。
2. 读取 `/Users/alyx/.codex/skills/.system/imagegen/SKILL.md`，仅用内置 `image_gen`。信息简单可一张，内容丰富用总览和按需拆分的专题图，通常总览加二至四张专题，必要时继续拆。专题写清核心逻辑、量化证据和时间口径、公司或场景、来源、证据边界与待核问题。所有数字与产业结论以上述最终正文为限；排名降级及来源缺口按实际披露。禁止占位图、代码绘图或自行切换 CLI/API。
3. 逐张检查中文、日期、数字与单位、分母、来源、归属及图形含义。只定向修正有误图片，保留旧稿。总览使用 `data/reports/research-digest/YYYY-MM-DD-core.png`，专题依次为 `YYYY-MM-DD-deep-01.png` 等；已有文件加版本后缀。保存整套提示词、修订及最终图路径、正文与图片 SHA。配图不改写已发布 Markdown 或其哈希，不额外推送。跳过或正式报告失败不画成功摘要，工具失败记录实际状态。

最终简报列出日期、是否跳过、`candidate_count`、`prescreened_count`、`downloaded_count`（仅经独立验证的专目录文件）、`missing_pdf_count`、`reader_success_count`、`ranker_status`、`pushed`、本地报告路径、图片张数和状态。附全套最终本地图片路径并逐张展示。失败时列阻断项与证据。

业绩预告与交易认知摘要使用[市场任务说明](../SKILL.md)中各自的章节。
