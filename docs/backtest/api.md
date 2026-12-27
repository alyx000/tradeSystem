# 回测接口与字段约定

**方案结论**　历史研究只允许本机固定入口。Agent 从仓库根用 `scripts/project-python -B scripts/main.py backtest`，人工页面复用相同命令和数据协议。[示例命令](README.md) · [架构](architecture.md)

## 调用

每次涉及报告读写时单独解析[本机报告目录](scorecard.md#固定看板)，配置无效不阻断其他 API 启动。该设置不开放给 HTTP 入参。实验和成绩归档后，CLI 回执可用 `view_errors` 单列派生查看页刷新失败，工作台新建实验成功时若列表未刷新，HTTP 201 回执另含 `view_errors`，只允许固定值 `experiments.html`。归档详情与原状态保持不变。

| Method | URI | 说明 |
| --- | --- | --- |
| GET | `/api/backtest/strategies` | 当前可选策略、版本、阶段和本机依赖。`signal_source` 表示信号来源，`standard_scorecard` 标记是否纳入标准日更 |
| GET | `/api/backtest/scorecards?limit=30` | 只读 `items` 与校验异常的 `invalid`，上限 100。按事实日倒序，同日优先标准范围，逐份核对四个内容文件 |
| GET | `/api/backtest/scorecards/{score_id}` | 读取同一份已验归档的 `scorecard.json`，不开放逐条来源、账本、请求者或文件路径参数 |
| GET | `/api/backtest/scorecards/{score_id}/report` | 显示成绩单。仅允许已安装展示脚本的内容摘要，脚本缺失或历史版本不同时用无脚本静态汇总 |
| GET | `/api/backtest/runs?limit=50` | 返回 `runs`、`unverified` 和 `verification=manifest_only`。上限 500，仅查清单 |
| POST | `/api/backtest/runs` | 从[信号历史库](signals.md)读取名单，创建独立实验，返回已回读的摘要及实际 `signal_source`。只接受至多 1 MiB 的 UTF-8 JSON。引擎超时 1,800 秒 |
| GET | `/api/backtest/runs/{run_id}` | 核验逐文件摘要，返回 `summary`、`versions`、`params`、`metrics`、`study`、`coverage`、`optimization`、`equity`、`trades` 等投影 |
| GET | `/api/backtest/runs/{run_id}/report` | 返回同一份已核验的离线 HTML |
| GET | `/api/backtest/compare?runs=A&runs=B` | 2 至 12 条互异记录，返回六个相同条件标记、每组版本、配置和摘要 |

与工作台提交的实验等价的最小请求，省略默认项。发起者必须填写真实身份。

```json
{
  "input_by": "USER",
  "job": {
    "operation": "run",
    "strategies": ["board-break"],
    "start": "2026-11-15",
    "end": "2026-12-11",
    "engine": "vectorbt",
    "params": {"cohort": "pk", "top_k": 3}
  }
}
```

本机工作台实测 HTTP 201 回执节选。研究没有组合交易，区间总收益保持空值。这里的 `signal_t1` 是小数比率。

```json
{
  "run_id": "bt-20261212T222035920779-b03786914bae",
  "status": "partial",
  "coverage": "partial",
  "execution_status": null,
  "signals": 141,
  "selected": 42,
  "t1_n": 33,
  "t1_days": 6,
  "signal_t1": 0.00010136294916789368,
  "total_return": null,
  "result_sha256": "c20eef282a4721653355902fd9ceabd9c7a1a7c132568b2672a39240765e2865"
}
```

```mermaid
sequenceDiagram
  autonumber
  participant UI as React
  participant API as 本地 API
  participant CLI as 独立 CLI
  participant Run as 本机实验目录
  UI->>API: POST /runs
  API->>API: 解析前核验大小、JSON、身份和本机来源
  API->>CLI: 标准输入 Job，固定禁推
  Note right of CLI: 验证日历、时点、来源和策略版本
  CLI->>Run: 写新目录，最后发布清单
  Run-->>CLI: 逐文件回读
  CLI-->>API: 退出码和摘要
  API->>Run: 核对新编号、配置、身份、状态和摘要
  API-->>UI: 201 回执或明确错误
```

## 关键字段

| 字段名 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `input_by` | 字符串 | 是 | 无 | CLI 写作 `--input-by`。只在本机清单存储，工作台不呈现 |
| `job.start / end` | 日期字符串 | 是 | 无 | YYYY-MM-DD，含首尾，最多相差 3660 天。组合从 2023 年起 |
| `job.strategies` | 字符串数组 | 否 | `["board-break"]` | 仅限 `GET /api/backtest/strategies` 列出的策略，不能重复。旧编号 `course-macd-next`、`course-yin-pool`、`course-yin-close`、`new-high`、`course-0408-weak` 和 `course-0408-string` 单独或混合提交均返回 422，已归档实验仍可查看，历史研究见[离线命令](signals.md#回测怎样取数) |
| `job.operation / engine` | 枚举 | 否 | `run / vectorbt` | `optimize` 缺省选择 `rqalpha`，研究列和组合两层都执行 |
| `job.seed` | 整数 | 否 | 1212 | 日期簇抽样，不随机打乱交易日 |
| `job.params` | 对象 | 否 | `Params()` | 筛选、时段、权重、持有和成本。[完整校验定义](../../scripts/backtest/config.py) |
| `job.grid` | 对象 | 否 | 优化时 48 组 | `axes`、`train_days` 和 `test_days`。普通回测禁止传入 |
| `job.actions` | 事件数组 | 否 | 空 | 仅组合使用。[权益登记、到账、上市与披露字段](../../scripts/backtest/execution/actions.py) |
| `signal_id` | 字符串 | 是 | 无 | 策略、原批次和代码。`signals.parquet` 唯一身份，订单和反馈靠它关联 |
| `day / cutoff / available_at` | 日期、含时区时刻 | 是 | 无 | 原事实日、计算截止和实际可用时间分列 |
| `rank / mechanical_rank` | 可空整数 | 否 | 空 | 原始名次与纯量价重算名次，缺榜不能补序 |
| `ai / observed` | 可空字符串、可空布尔 | 否 | 空 | 原判断与正式观察，未知不能解释成否 |
| `status / origin / evidence` | 字符串 | 是 | 依策略 | 数据状态、原始或重算来源、可定位的原证据 |
| `eligible_return` | 可空浮点数 | 输出 | 空 | 验证窗满足覆盖与成交条件后才给可计分收益 |
| `valid_folds / paired_folds` | 整数 | 输出 | 按窗计数 | 本组可计算窗和同基准配对有效窗分别统计，旧档未核验留空 |

[完整信号定义](../../scripts/backtest/registry.py) · [清单和表列](../../scripts/backtest/reports/archive.py) · [页面字段裁剪](../../scripts/backtest/workbench.py)

## 消费端核对顺序

1. 先核对退出码和实验编号。HTTP 201 证明本次产生了可回读的归档，不能单独证明有收益。CLI 返回 3 时仍可能有可追溯的失败档。
2. 读 `status`、`coverage`、`execution_status`。`partial` 只反映已核部分，`empty` 代表未入选，`missing_data / source_failed / invalid` 分开处理。`superseded` 的历史网格不得沿用评分。无成交或未到期的数据不补零。
3. 研究同时呈现人次和日期。组合区分已平仓、部分成交、未平仓和待入场。比较核查 `same_interval`、`same_universe`、`same_selected`、`same_execution`、`same_inputs`、`same_code`。只看收益排序会掩盖分母或时点变化。
4. HTTP 403 拒绝非本机来源，404 表示找不到可验证实验，409 可能是忙、旧档或目录问题，413/415/422 分别检查大小、格式、参数与校验，502/503/504 检查回执、依赖与超时。超时、断开或回执不一致时先查历史，避免重复归档。

## 兼容性

研究入口的依赖独立安装。未安装研究引擎时不应影响原命令，工作台目录和策略列表可用，实验创建会明确提示缺依赖。只支持受信任的本机，不面向外部用户。现有 API、调度和发送入口没有改参数。

## 迁移方案

不修改 SQLite 结构，旧报告原样保留，新实验仅追加。旧版缺少 `verified-slots-v2` 的网格禁止沿用验证分数。已有短期市场档案可能绑定绝对路径，迁移工作树时须继续指定原始数据根。输入哈希无法替代原始数据备份。

## 回滚策略

停用独立预览并继续使用原工作区。没有业务迁移或新定时任务需要回滚。不要删除原始证据或既有实验。

## 待确认问题

本期离线验收无阻塞项。正式交易规则、扩充数据、商业授权和生产发布均未作决定。
