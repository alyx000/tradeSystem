# 本地模型接入（LM Studio）

通过现有 `utils.llm_cli` 为纯文本任务增加 `lmstudio` 选项。默认仍为 Antigravity；已有 OpenAI 配置继续有效。本次接入不修改 `scripts/.env` 或定时任务，不新增调度、推送、业务写入或数据库迁移。

## 启动与单次验证

模型需已下载；模型 ID 以 `lms ps` / 本机 `/v1/models` 为准。在仓库根目录运行：

```bash
lms server start --bind 127.0.0.1 --port 1234
lms server status
lms ps
LLM_PROVIDER=lmstudio LLM_MODEL=qwen3.5-9b LLM_TIMEOUT_SECONDS=180 PYTHONPATH=scripts python3 - <<'PY'
from services.recommend.llm_commentary import comment
text = comment('请只总结以下测试资料，不添加事实：甲项目完成样本采集，乙项目来源失败、结论待核。')
if not text:
    raise SystemExit('本地摘要失败，不能视作成功')
print(text)
PY
```

上述试点通过已有行业点评的统一调用入口，只打印结果，不运行推荐业务、不读写业务数据库、不推送。环境覆盖只对本次进程有效，不会修改其他任务。接入层只传文本，不具备文件读取、联网检索或执行工具能力。

## 配置

| 环境变量 | 默认值 / 说明 |
|---|---|
| `LLM_PROVIDER` | 显式设为 `lmstudio` 才使用本地模型 |
| `LLM_MODEL` | 必须显式设置，例如本机已加载的 `qwen3.5-9b` |
| `LLM_TIMEOUT_SECONDS` | 沿用各任务默认超时；试点可设为 `180` |
| `LMSTUDIO_BASE_URL` | `http://127.0.0.1:1234/v1`；仅接受本机 HTTP 地址 `127.0.0.1` / `localhost` / `::1` |
| `LMSTUDIO_MAX_OUTPUT_TOKENS` | `2048`，合法范围 `1..32768`；仍须受已加载模型上下文限制 |
| `LMSTUDIO_API_KEY` | 可选，仅用于本地服务认证；不读取云端密钥 |

适配器请求 `/v1/chat/completions`，关闭流式输出，温度设为 0。禁用环境代理、`.netrc` 和重定向；仅返回最终正文，不返回独立的推理字段。没有跨供应商自动重试，失败沿用各业务既有降级，不伪装成功。

## 范围与验收

- 已使用 `utils.llm_cli` 的文本任务可显式选择本地模型；三位一体运行记录包含 `lmstudio` 和适配器版本，缓存仍按供应商隔离。
- 本次仅以短文本摘要验证连通性，不代表主线判断、最票、因子评分或 PK 已通过质量验收。建议先积累样本检查遗漏、虚构、缺失状态和响应时间，再逐项启用。
- 2026-11-08 检查时 `qwen3.5-9b` 加载上下文为 8192 tokens。输入、输出和推理需要共同预算；超长资料应先按来源切分，不静默截断证据。此数字是当时配置，不是模型最大能力声明。
- `finish_reason=length`、空输出、仅推理内容、拒绝、工具调用、HTTP 错误和超时均判失败。JSON/schema 及业务红线由现有调用方继续校验；本适配器不宣称强制结构化输出。
- 慧博 PDF reader 仍强制走 Antigravity；纯文本 API 不会把文件路径当作已读内容。独立 JS workflow 不受本接入影响。
- 本机服务需要保持可用。休眠、退出软件、模型卸载均可能导致调用失败；本次没有安装开机自启。

## 测试与回滚

```bash
python3 -m pytest scripts/tests/test_lmstudio.py scripts/tests/test_openai_responses.py -q
make check-scripts
```

单元测试隔离网络与密钥。真实请求另行验证；仅退出码为零不足以证明摘要质量，须核对输出是否忠于输入并保留缺失状态。

本次进程结束即恢复原配置。若日后主动修改全局配置，回滚需同时恢复原 `LLM_PROVIDER`、`LLM_MODEL` 并重启常驻调用进程；`lms server stop` 可关闭本地 API 服务，无需迁移数据。

## 2026-11-08 实测状态

- 本地适配与原 OpenAI 适配针对性测试共 70 项通过；`make check-scripts` 全量结果为 8151 通过、1 跳过、21 项环境/依赖警告。两名会话内独立审查者未发现需要修复的问题。
- 曾启动仅监听 `127.0.0.1:1234` 的服务，`/v1/models` 正确返回 `qwen3.5-9b`。
- 通过现有文本调用入口执行了虚构材料摘要：结构化 JSON 摘要和一句话摘要都在 180 秒内未返回最终正文，按失败处理。短预算诊断请求返回 `finish_reason=length`，内容主要在独立推理字段，未当作有效摘要。
- 本机原生接口明确返回该模型不提供 reasoning 配置；兼容接口的关闭推理尝试未能消除推理。因此尚未验证可用的快速摘要配置。
- 长时探针由本次检查主动中止；官方推荐采样参数的对比请求随后因模型卸载/服务断开而未完成，不能宣称采样调整有效。用户确认已退出 LM Studio，保留退出状态。
- 结论：接入代码就绪、接口曾连通，**真实摘要质量与耗时验收未通过**。未修改全局模型配置、自动任务或 LM Studio 模型配置。下次打开应用后继续验证，不应据本次结果批量替换云端任务。

依据：[LM Studio 兼容接口](https://lmstudio.ai/docs/developer/openai-compat)。
