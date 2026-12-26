# PROMPTS

> 直接复制下方短句。需要限定修改范围或指定验收条件时，使用 [Codex 提示词与案例](docs/codex-prompts.md)。审查和离线巡检入口见[速查表](AGENTS-CODEX-QUICKREF.md)。

## Debug

```text
先读 AGENTS.md 和相关代码，排查这个问题：<现象>。先定位真实入口、service 和状态流转，找到根因后直接修复。只改必要文件，不要顺手重构。改完跑最小验证，最后告诉我根因、改动、验证结果、剩余风险。
```

## Review

```text
review 当前改动，重点找这些问题：绕过人工确认直接写 confirmed TradePlan、把 judgement 伪装成 fact、CLI/API/Web 语义不一致、双写或回填链路的数据不一致风险、缺少必要测试。按严重程度列 findings，给出文件和行号。先说问题，再说总结；如果没有 findings，明确说明剩余风险和测试空白。
```

## 每日巡检

```text
按 AGENTS.md 只读巡检 plan、knowledge、ingest。核对 CLI/API/Web 的服务与校验、--input-by、plan diagnose 证据不足时的 missing_data、双写、测试和文档索引。分列确定问题、可疑风险、可机械修复项和未检查范围。不修改文件、不补跑、不推送。
```
