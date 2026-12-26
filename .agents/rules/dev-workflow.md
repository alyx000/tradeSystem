---
description: 先定验收标准，再实现和测试，按风险独立审查。
alwaysApply: true
---

# 开发与验收

## 开发前

按[分支与运行目录管理](../../docs/branch-management.md)核实远端主线、当前工作树和已有修改。新开发使用独立任务分支，运行目录保持原位。

1. 核对工作树、范围和既有改动。只读排查以复现证据为准。开发先说明拟用的验证命令、预期输出、不能接受的错误和未覆盖边界。
2. 实施计划按[计划规则](implementation-plan.md)写出影响层次、测试路径和完成标准。新模块、存储或协议变化、多文件开发先按[测试设计](test-design.md)设计隔离用例。

## 实现时

1. 逻辑改动须在同一提交周期增补单测。缺陷优先用能复现的回归测试。用临时目录和模拟服务隔离数据库、网络、付费调用和发送。优先放在 [scripts/tests](../../scripts/tests/)，仓库集成可放在根目录 `tests/`。
2. 核对默认值、权限、失败恢复、边界与 lint。只改相关文件。按[同步规则](skills-sync.md)核对文档、命令索引与技能依赖，只有行为或对应说明改变才更新；文档变更遵循原地更新与单一真源，禁止在头尾堆叠日期补丁段落。安装、启动或用户功能改变时核对 `README.md`。
3. 禁止拿正式盘前盘后任务、真实账本或通知作测试数据。`scripts/tests/test_pushers.py` 为手工实发联调，须另行授权。仅使用 `--no-push` 仍可能写库或调用模型。

## 验收时

| 影响 | 最小验证 |
| --- | --- |
| 只读问题 | 复现或只读核对，明确未验证项 |
| 纯文档、样式或展示文案 | 相关链接、预览、布局或渲染检查，注明无逻辑变更 |
| 协作入口、技能或规则 | `make check-agents`、`make commands-check`、`scripts/project-python -B -m pytest -q scripts/tests/test_check_agents.py scripts/tests/test_agent_symlinks.py scripts/tests/test_doc_hygiene.py scripts/tests/test_cli_smoke.py` |
| 后端、CLI、API、采集或报告逻辑 | 目标 pytest 和 `make check-scripts`，按需追加根目录用例。签名检查不能代替行为验证 |
| Web 逻辑 | 目标前端测试和 `make check-web` |
| 跨前后端或全仓 | `make check` 和受影响场景验证 |

1. 从目标测试到适用的完整检查，修复引入的问题后重跑。明确区分既有失败、环境阻塞与本次回归。
2. 按[开发后审查](post-dev-review.md)完成适用的独立审查和复验，再核对 `git diff --check`、暂存范围、工作树以及运行数据是否被意外修改。
3. 完成发布后复查远端提交与本地工作树，按[收尾条件](../../docs/branch-management.md#任务收尾)清理已授权的任务分支和工作树，记录清理数及保留原因。
4. 交付时报告变更、测试结果、审查及剩余风险。合并、远端核验、运行目录同步、调度触发和送达回执分开说明。未经授权不部署、不实发。
