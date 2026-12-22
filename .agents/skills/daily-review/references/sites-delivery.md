# 复盘 Sites 按需发布（默认本地交付）

每日复盘及修订**默认仅交付本地 HTML**，不自动上传、发布或重试此前未完成的发布。仅当用户当次明确要求发布到 Sites 时，才执行下方流程；现有站点及本地文件保留。

## 既有站点（保留，非自动发布目标）

- 本地项目：`sites/daily-review`
- 站点 ID：`appgprj_6ae8bf00400c8191be2bd2a1d06393a2`（仅在用户明确要求更新该站点时读取 `.openai/hosting.json` 并复用，不可仅因存在此 ID 自动发布）
- 预期站点地址：`https://alyx-daily-review.alyxforai.chatgpt.site`（以原生部署成功回执为准）
- 访问范围：`owner-private`（仅用户本人，除非用户明确要求调整）

## 仅在用户明确要求 Sites 发布时执行

1. 先按多 Agent 流程完成日期/来源、计算、15 类图形及浏览器验收，保留正式报告和验收附件；Sites 不替代本地验收。
2. 使用当前安装的 Sites 技能，先 `get_site` 核对访问范围，获取临时源码凭据，以官方 source helper 打开已有源码并在返回的 `checkout_path` 继续。凭据仅在内存中经隐藏 stdin 传入，不落盘或打印。
3. 将合格报告加入 `dist/YYYY-MM-DD.html`，更新 `dist/index.html` 指向最新报告日，更新 `dist/archive.html` 日期入口并保留已发布历史页；历史报告经明确授权修订时更新对应日期页。
4. 同步报告实际链接的交付附件并维护站内来源跳转；只打包 HTML 与必要附件，不复制数据库、YAML、原始来源包、环境配置或整个仓库。未发布的前一日链接改为目录说明，不留失效本地路径。
5. 核对图表、股票名称代码、搜索、证据展开、手机布局、事实日期、缺口、关键数值与站内链接；本地验证与部署后网址验证分别记录。
6. 用官方 source helper 完成源码 commit/push 与静态归档打包，以同一 `project_id`、`commit_sha`、archive 调用原生 Sites 发布（`owner-private` 用 private 发布；失败复用同一站点和版本，不重复创建）。
7. 等部署返回 `succeeded` 及 URL 后再报发布完成；失败则交付本地报告并说明缺口。不新增定时任务、云端采集、市场推送或业务写入。
