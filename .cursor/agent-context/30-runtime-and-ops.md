# 运行职责与仓库操作

先核对[运行入口与推送设置](../../AGENTS.md#运行入口与推送设置)、[运行与发送](../../.agents/topics/operations.md)、[市场任务](../../.agents/skills/market-tasks/SKILL.md)。定时执行、手工补跑和历史回验分别检查时间、身份、并发、写入、外发授权与回执。07:00 盘前简报和 08:00 盘前早报独立。采集成功不能证明已发送。

在当前仓库根目录用 `scripts/project-python`。查 `make help` 和[命令索引](../../docs/commands.md)，机器可读版见 [commands.json](../../docs/commands.json)。索引列出人工可用命令，执行前检查是否满足 Agent 审计和授权要求。注意 `make today-*` 等入口可能实际写入或发送。

## 项目目录结构

```text
tradeSystem/
├── .cursor/
│   └── skills/               # 链接到 .agents/skills/
├── scripts/                  # Python 业务脚本
│   ├── main.py               # CLI 入口（pre/post/db 子命令）
│   ├── db/                   # 数据库模块
│   │   ├── connection.py     # 连接管理（WAL 模式）
│   │   ├── schema.py         # 表结构、FTS 与触发器
│   │   ├── queries.py        # 查询封装
│   │   ├── migrate.py        # 版本迁移 + YAML 导入
│   │   ├── dual_write.py     # 双写 + 故障恢复
│   │   └── cli.py            # db 子命令定义
│   ├── api/                  # FastAPI 后端
│   │   ├── main.py           # 应用入口 + CORS
│   │   ├── deps.py           # 连接依赖注入
│   │   └── routes/           # 路由：review / search / crud
│   ├── collectors/           # 数据采集器
│   ├── providers/            # 数据源提供者
│   └── tests/                # 单元测试
├── web/                      # React 前端
│   └── src/
│       ├── pages/            # 页面组件
│       ├── lib/              # API 客户端 + 类型定义
│       └── __tests__/        # 前端测试
├── data/                     # 运行时数据（.gitignore）
│   ├── trade.db              # SQLite 数据库
│   └── attachments/          # 附件存储
├── daily/                    # 每日 YAML 归档
├── tracking/                 # 主线/情绪/关注池跟踪
├── config/                   # 静态配置
└── templates/                # 报告模板
```

## 文件修改规范
- 每日数据一旦归档（次日开盘后），不再修改
- `tracking/` 文件每日更新，保留历史记录
- `config/` 文件变更需说明原因
- `scripts/.env` 含敏感 token，不提交到 Git
- `data/trade.db` 和 `data/attachments/` 不提交到 Git（已在 `.gitignore`）
- `web/node_modules/` 和 `web/dist/` 不提交到 Git

## 仓库操作速查表

| 用途 | 命令或文档 |
| --- | --- |
| 安装与环境 | `make bootstrap`、`make doctor` |
| 检查 | `make check-agents`、`make commands-check`，其他按[开发流程](../../.agents/rules/dev-workflow.md) |
| 前后端开发 | `make dev`、`make dev-api`、`make dev-web` |
| 市场与复盘查询 | `make market-json DATE=YYYY-MM-DD`、`make review-prefill DATE=YYYY-MM-DD`、[八步提问](../../.agents/skills/daily-review/references/eight-step-prompt-templates.md) |
| 采集状态 | `make ingest-inspect DATE=YYYY-MM-DD`、`make ingest-health DAYS=7` |
| 交易记录、资料和计划 | [依赖索引](../../.agents/skills/INDEX.md)、[协作规范](10-agent-collaboration.md) |

新增 Make 入口时运行 `make commands-doc` 并回验。协作规则按[巡检说明](../../.agents/ai-workflow-audit.md)只读检查。
