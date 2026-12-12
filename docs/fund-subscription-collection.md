# 公募新基金募集来源自动采集

## 入口和调度

从仓库根目录执行：

```sh
python3 scripts/tools/fund_subscription.py collect --input-by codex_automation
python3 scripts/tools/fund_subscription.py archive-evidence --url 'https://官方域名/公告路径' --title '公告标题' --input-by codex_automation
```

`collect` 抓取天天基金新成立基金列表，显式 `isbuy=0` 包含默认可购买过滤之外的场内基金。依赖本机 curl、Python 3.9+ 和现有 AKShare 的对象格式解析器。请求整次限时 90 秒，失败最多 2 次；不使用无限超时的 AKShare 网络函数。独立 CLI 不接盘后主任务，不推送钉钉，不读取凭据，不写 SQLite、关注池、认知或计划。

自动化“公募新基金募集自动采集”（ID `automation-8`）采用当前 Codex 任务的每日 21:15（Asia/Shanghai）跟进，执行采集并根据新增或修订记录检查成立公告；周一检查银河和中证报最新统计报告。依赖本机及 Codex 自动化可运行，任务登记成功不等于未来调度已经执行。

## 数据和状态

原始数据、CSV、快照和报告写入 `data/reports/fund-subscription/automatic/YYYY-MM-DD/HHMMSS-随机串/`。每次运行有独立档案，不覆盖研究样本目录。快照记录请求 URL、参数、抓取时间、请求者、重试过程、原始响应 SHA256。

- `collection_status=success` 仅代表来源列表抓取和校验成功；`coverage_status=partial` 始终显式保留。
- 校验来源声明记录数、分页、19 列结构、代码唯一、数字有效性和成立日。少于 1000 条、历史代码消失或已知募集份额/成立日期变缺失时拒绝推进成功基线，等待检查。
- `latest_success.json` 原子指向最近有效列表，读取时核对哈希。失败写本次 `source_failed` 和 `latest_attempt.json`，保留旧指针；旧快照不冒充当日成功。
- 首次抓取仅建立基线，后续以份额代码对比新增和字段修订。成立来涨幅等行情波动不参与变化检测。
- `issue_shares_yi` 单位为亿份，保留来源四舍五入值；缺失为 null，不补零。`net_subscription_cny` 和市场总额保持 null。
- A/C 原始记录保留，来源内部共用标识仅叫 `source_group_id_unverified`，不充当已验证主基金，不按相同金额合并。
- `source_latest_inception` 为来源所列最新成立日，不是源站更新时间。首次基线含历史数据，不等于过去各日已具备当时可见的快照。
- 采集成功退出 0；来源/覆盖失败退出 2。市场覆盖 partial 本身不等于网络任务失败。

## 公告与月报证据

`archive-evidence` 只接受 HTTPS 的上交所、深交所、证监会、中证报、银河基金研究和新浪财经域名及其子域名；下载原始 PDF/HTML，按 SHA256 去重，每次来源发现追加独立收据；复用前核对文件哈希，缺失或损坏时原子恢复。新浪资料标记转载；其他资料仅标记 publisher_host，不凭域名判定正文真实性。

归档状态为 `downloaded_unverified`：它不自动核实公告日期、统计期间、募集金额、认购户数或 A/C 关系，也不会将旧报告当最新数据。自动任务需要阅读正文，引用原文页码与统计范围。下载失败、找不到新报告、搜索覆盖不足分别报告，不能当作零发行。

银河与中证报报告口径可能不同；上半年/单月、成立/开始发行、主基金/份额类别不得直接相加或比较。当前没有连续官方月度结构化数据库，不能称为完整的公募认购金额自动统计。

## 验证与停用

专项测试：`python3 -m pytest -q scripts/tests/test_fund_subscription.py`。覆盖接口分页截断、错误数字、A/C 保留、首次基线、幂等、数据修订、历史代码消失、关键字段退化、失败保留、CSV 写盘失败、损坏基线、证据修复与 CLI 审计字段。

停用时暂停 Codex 中“公募新基金募集自动采集”自动化即可；历史档案继续保留，无数据库迁移或清理需求。

## 2026-09-07 接入验证记录

- 两次真实列表采集均成功：9060 条份额代码记录，420 条募集份额缺失、46 条成立日期缺失，最新成立日期 2026-09-07；第二次新增 0、修订 0。512140 已包含。
- 上交所 512140 公告和银河半年报新浪转载原文均通过新归档入口下载并保存哈希。它们是历史样本，归档状态仍为 downloaded_unverified。
- 专项测试 19 项；连同现有 CLI smoke 共 361 项通过。`make commands-check` 与 `git diff --check` 通过。
- `make check-scripts` 首次因沙箱不允许写系统 Python 缓存退出；将缓存移到临时目录后重跑，编译通过、2269 项测试通过，后续长时间停留在原有 `test_db_cli.py::TestInit::test_init`，主动中止。全仓检查状态为未完成，不宣称全绿。
- 当前会话内审查发现 3 条中等问题（关键字段退化、CSV 写入失败误报成功、损坏证据被直接复用），均已修复和补测，复核无上述问题残留。
- 外部 Codex companion 审查被自动审批拒绝：未获得向该外部审查服务发送私有代码的授权。已停止该路径；外部门未完成，不宣称双门通过。
- 自动化 `automation-8` 登记为 ACTIVE，并核对当前任务 ID 与每日 21:15 设置；未来调度尚未发生。首个计划时点为 2026-09-08 21:15（北京时间）。
