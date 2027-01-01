# tradeSystem 架构蓝图

这份蓝图说明行情怎样成为可追溯的事实、资料怎样形成草稿，以及哪些动作需要人工确认。`ingest`、`plan` 和 `knowledge` 的命令回执通过 `blueprint` 字段指向本文。运行入口、调度约束和推送偏好见 [AGENTS.md](../../AGENTS.md)。

## 领域结构图

```mermaid
flowchart TB
    subgraph entry["协作入口"]
        web["人工 Web"] --> api["API"]
        cli["人工或 Agent 使用 CLI"]
    end
    subgraph services["共享服务"]
        ingest["IngestService"]
        knowledge["KnowledgeService"]
        planning["PlanningService"]
    end
    subgraph storage["事实与资料"]
        raw[("原始结果和采集审计")]
        facts[("事实快照和实体索引")]
        sources[("普通资料和老师观点")]
    end
    subgraph work["分析与计划"]
        signals["派生信号和报告"]
        observation["MarketObservation"]
        draft["TradeDraft"]
        gate{"人工确认本次计划及检查项？"}
        plan["TradePlan"]
        check["按需诊断"]
        review["PlanReview"]
    end
    api --> services
    cli --> services
    ingest --> raw --> facts
    facts --> signals
    facts --> check
    sources --> knowledge --> observation
    planning --> observation
    signals -.人工选取证据.-> observation
    observation --> draft --> gate
    gate -->|待确认| draft
    gate -->|已确认| plan
    plan --> check
    plan --> review
```

人工可通过 Web、API 或 CLI 操作。Web 经 API 访问服务，CLI 与 API 复用业务校验和状态流转。Agent 业务写入只走标准 CLI，显式传入 `--input-by` 和真实请求者。**确认资料、关注池、持仓和正式计划各有独立的授权范围。**

## 采集底座

1. [接口注册表](../../scripts/ingest/registry.py)定义接口名、取数方法、阶段、参数策略、去重字段和默认启用状态。[IngestService](../../scripts/services/ingest_service.py)按阶段选取默认启用的接口，也支持指定接口执行。
2. [数据源注册](../../scripts/main.py)与[能力路由](../../scripts/providers/registry.py)决定由谁取数。指定来源与按能力降级的行为不同。保留实际来源、查询参数、请求目标日和数据所属日。实时数据还须核对源报价时间，见[新浪实时报价](../superpowers/specs/2026-07-11-sina-realtime-quotes-design.md)。
3. 按批次核对接口状态、覆盖和归档。`empty`、`partial` 和 `failed` 分别表示空结果、部分完成和失败。缺失保留原因，不补零。盘后核对与定向补采按[运行健康](../operations-health.md)执行。

## 原始事实层

结构化业务数据以 SQLite 为主，表定义见 [schema.py](../../scripts/db/schema.py)。每日行情及复盘的 YAML 归档和数据库按[双写逻辑](../../scripts/db/dual_write.py)核对。查询时区分事实日、取得时点和观察日，历史回看以指定事实日为截止。

用 `scripts/project-python scripts/main.py db reconcile` 只读核对两侧日期、盘后归档和次日反馈。上证收盘、成交额与涨停数逐项核对 YAML、库内原始归档和数据库列，缺失与零分开报告。两份归档都未提供的指标不对照独立补充列。无记录、单侧缺档、错日或损坏会提示异常，坏档不阻断后续日期。

| 数据 | 用途和回查方式 |
| --- | --- |
| `ingest_runs`、`ingest_errors` | 用 `run_id` 关联运行记录和错误。核对接口、阶段、日期、请求者、行数、错误类型和解决状态。 |
| `raw_interface_payloads` | 按接口、目标日和去重参数定位原始结果，保留请求参数、哈希和来源元数据。同键可更新，只有显式开启 `preserve_nonempty_on_empty` 的接口才保护已有非空结果。 |
| `market_fact_snapshots` | 按业务日、事实类型、对象类型和代码组织标准化事实，保存来源接口和置信度。 |
| `fact_entities` | 索引股票、板块、指数和题材在各接口中的角色，供按对象追查来源。 |

普通采集将同次原始回包、适用的快照、实体和完成回执一起提交。对产生快照或实体的接口，只有明确的空列表才按空结果处理，仅撤销同日该接口独有的快照和实体。保留旧非空回包时也保留对应事实。超时清理后的迟到请求不能覆盖结果或重复记错。字段转换或写入失败时回滚本次替换，另记失败回执，不据此关闭旧错误。[受限补采](../operations-health.md)若已保存原始回包而派生失败，保留原始回包并撤回本次派生，标为 `partial`。

## 派生信号层

成交额集中度、板块相关性和趋势状态等可由原始事实或行情重算。`daily_volume_concentration`、`sector_correlation_daily` 和 `trend_leader_pool` 分别保存对应结果。报告区分 `[事实]` 与 `[判断]`，列明样本、日期和缺口。重算快照与发送去重记录分开处理，见[价值监控](../superpowers/specs/2026-07-21-value-watch-design.md)。

### 盘后只读监控族

`volume-watch`、`sector-correlation`、`trend-leader` 等任务可以更新自己的派生数据。`research-digest`、`earnings-digest`、`cognition-digest` 等任务按各自约定读取或归档资料。这里的“只读”指监控不直接写入计划层。要用于计划，先把选定的依据整理为观察，再走草稿和确认流程。

- 沿用现有任务的调度、采集和推送开关。暂停某类推送时保留该任务规定的采集和本地交付。
- 按命令区分预览、仅落库和发送。`--no-push` 仍可能写入，`--dry-run` 的范围查各命令说明。发送结果以回执为准。

## 交易计划层

[KnowledgeService](../../scripts/services/knowledge_service.py)负责资料提炼，[PlanningService](../../scripts/services/planning_service.py)负责观察、草稿、确认、诊断和回写。相关入口在[计划与资料路由](../../scripts/api/routes/planning.py)、[复盘路由](../../scripts/api/routes/review.py)和 [plan-workbench](../../.agents/skills/plan-workbench/SKILL.md)。

| 阶段 | 存储与边界 |
| --- | --- |
| `MarketObservation` | `market_observations` 分开保存事实、判断与来源。`source_type` 支持 `review`、`knowledge_asset`、`teacher_note`、`manual`、`system_prefill`、`agent_assisted`。 |
| `TradeDraft` | `trade_drafts` 可汇总多条观察，保留来源 ID、假设、歧义、缺失字段和候选检查项。`ready_for_confirm` 仍须人工核对。 |
| `TradePlan` | 人工确认后，`confirm_plan` 将草稿候选项合入 `watch_items_json`，新建 `confirmed` 计划，并将同一交易日原先的 `confirmed` 计划转为 `draft`。普通编辑接口不能直接改状态。 |
| `PlanReview` | `review_plan` 核对计划和交易日，写入 `plan_reviews`，并将对应计划标为 `reviewed`。 |

普通资料通过 `knowledge add-note` 保存到 `knowledge_assets`，新建类型限 `news_note`、`manual_note`。老师观点先确认，走 `db add-note` 写入 `teacher_notes` 并回读。两者分别通过 `knowledge draft-from-asset`、`knowledge draft-from-teacher-note` 形成观察和草稿。盘后复盘也可通过 `plan draft --from-review` 生成草稿。

### 检查项与诊断

- 每个观察对象保留身份、理由、触发条件和失效条件。草稿用 `fact_check_candidates_json`、`judgement_check_candidates_json` 分开保存客观与主观候选。**执行 `plan confirm` 前，先由人确认本次内容及检查项。**
- `fact_checks` 记录 `check_type`、`label` 和 `params`。例如收盘价与均线关系、板块涨跌和成交额比较。`judgement_checks` 保留需要人工判断的内容，例如主线是否确认。
- `plan diagnose` 按需计算，按检查类型读取事实快照、当日市场数据或可用的补充来源。逐项区分 `pass`、`fail`、`missing_data` 和 `unsupported`。`data_ready` 表示没有缺失或不支持的客观项，仍要看每项结果。诊断不替代人工确认或复盘回写。

## 核验入口

在仓库根目录使用 `scripts/project-python`。CLI 参数与技能依赖见[命令索引](../../.agents/skills/INDEX.md)。下列测试覆盖命令解析、采集审计、资料分流、计划状态和诊断。

```sh
scripts/project-python -B -m pytest -q scripts/tests/test_cli_smoke.py \
  scripts/tests/test_ingest_service.py scripts/tests/test_knowledge_service.py \
  scripts/tests/test_planning_service.py
```
