# 四项自动化的本地核对

以下程序只在本机读证据或调用原有只读预览，保留原任务时间、权限、归档及通知。所有日期均为上海运行日。结构化输出供原任务直接引用，证据缺失、失败或不可比时回到对应专项核实。退出码 0 只表示本次核对程序完成。

| 原任务 | 本机负责 | 仍由原任务负责 |
| --- | --- | --- |
| 工作日 20:40 盘后采集校验 | 两份信封按对象键对账、检查待同步、日期、非有限数、来源和低价股样本门槛 | 并发和时窗、空榜与专项边界、受限修复、最终报告 |
| 工作日 21:00 情绪核心 | 读取当日晚间两份报告，严格核实上一开放日、前 12 核心反馈及断板来源 | 原增量命令和五段解读，禁止补跑 |
| 每天 20:00 宽幅震荡 | SSE 日历、已封存回执、MA30 与同口径技术名单变化 | 当期采集、逐股复核、比较风险剔除后的名单、原发送入口和异常反馈 |
| 周日 15:30 缓存清理 | 检查固定脚本身份和摘要，分别调用原脚本的只读预览，输出计数、占用、跳过与计划摘要 | 原任务按原顺序复验和处理候选，原删除权限不扩大 |

## 调用

1. 盘后校验先执行 [AGENTS.md](../AGENTS.md) 要求的开放日与批次核验，原批次退出且无并发才运行 `scripts/project-python -B scripts/tools/ops_health.py --date YYYY-MM-DD`。随后用 `scripts/project-python -B scripts/tools/task_evidence.py post --date YYYY-MM-DD --input-by codex_automation --no-push`。只在原授权内复核需要展开的证据。默认接口至多一次统一修复，流程以[运行健康](operations-health.md)为准。程序无权触发修复。
2. 当日标准情绪增量完成后，运行 `scripts/project-python -B scripts/tools/task_evidence.py emotion --date YYYY-MM-DD --input-by codex_automation --no-push`。沿用原统计模块，不将前一份可用报告当作严格 T-1。
3. [宽幅](tgb-wide-range.md)按 `scripts/project-python -B scripts/tools/task_evidence.py wide --date YYYY-MM-DD --input-by automation-5 --no-push` 核对当日与下一自然日，封存后同命令回读。首次缺回执不证明任务未启动，遇到失败、规则切换或补采目录歧义按原合同处理。候选技术差分不代表送达条件成立。
4. 只在原清理任务中按顺序运行 `scripts/project-python -B scripts/tools/task_evidence.py cache --date YYYY-MM-DD --input-by codex_automation --no-push`，程序缓存步骤成功后才将 `cache` 换成 `archive`。摘要变化、预览异常或复验失败必须停止。原工作区独有的两个清理脚本不随本次发布。新工具不提供删除参数。

人工只读核验用 `--input-by USER`，缓存两项只核验脚本身份和固定摘要，不执行预览。程序不接触真实推送，不写业务表、任务状态、归档或回执。历史日只核对已存证据。

## 验证与回滚

隔离测试覆盖日期错位、不可比、有效空值与缺口、任务身份、脚本摘要和无删除路径。按原任务分别回读名称、时间、会话、权限、提醒策略与新指令。恢复时先恢复对应原任务说明，再回滚本地核对工具，不启动任务或补发。
