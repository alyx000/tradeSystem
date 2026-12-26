# 课程与老师附件按需读取

## 从哪里打开

老师页面仍使用 `/attachments/原相对路径`。折叠时只显示数量，展开后再加载图片、PDF 和下载链接。旧版图片后缀与真实格式不同时，服务按文件头返回 JPEG 或 PNG，不改文件名。未登记的普通附件仍走原静态服务。

**QQ 离线索引和归档自动化继续依赖正式目录及原件。** 单个附件能打开不代表整日清单有效。缓存不参与终审、重封或写入。禁止用缓存、空文件、软链接替换正式原件。保留本地原件、索引、数据库、登记表和终审回执。

## 本地检查

在仓库根目录运行。

```sh
scripts/project-python -B scripts/tools/course_media_read.py status --input-by USER
scripts/project-python -B scripts/tools/course_media_read.py read --source tradeNote --relative "$QQ_RELATIVE" --input-by USER
scripts/project-python -B scripts/tools/course_media_read.py read --source attachments --relative "$ATTACHMENT_RELATIVE" --input-by USER
```

相对路径取自本机备份的 `paths.tsv`，以归档日期开头，不含根目录。只在本机查看命令返回的路径。无须将文件名、链接或标识发送给其他人。

| 结果 | 含义 |
| --- | --- |
| `local` | 原路径存在。网页直接走本地静态服务，CLI 另外核对原字节 |
| `alias` | 原路径缺件，读取同一快照内摘要相同且复核通过的另一份原件 |
| `cache` | 原路径及同内容副本均缺件，命中本地已核验缓存 |
| `drive` | 以上均未命中，有专用授权时从 Google Drive 下载并复核 |
| `connector` | 本机已通过 `receive` 接受与登记内容一致的原始字节 |
| `archive_unavailable` | 已登记但目前无法取回，恢复连接或授权后再试 |
| `blocked` | 未通过完整性检查或本地读取受阻，保留原状核查 |

`status` 不联网、不预下载、不写缓存。它报告优先命中的来源，`drive_configured` 只指配置了专用授权路径。状态检查不能证明登录有效。CLI 退出码 0 表示命令完成，2 表示受阻，3 表示部分可用或暂时不可用，4 表示未登记路径。尚未登记时 `status` 返回 `not_registered`。

## 登记及缓存

仅对已授权、本人未共享、逐件回读通过的备份登记一次。使用独立核实过的顶层 `SHA256SUMS` 文件摘要作为固定校验值，禁止在发现清单变化后自动改信新值。

```sh
scripts/project-python -B scripts/tools/course_media_read.py register --snapshot-sha256 "$VERIFIED_SNAPSHOT_SHA256" --input-by USER
```

- 原始清单目录为 `data/reports/course-media-drive-pilot/`。登记前核对日期清单、所有媒体路径和老师附件绑定。保留本地凭据链，初次登记要求原件齐备。重复登记相同摘要可重入，不会替换其他快照。
- `data/course-media-reader/` 为用户私有目录。登记摘要在 `catalog/sha256`，缓存以完整 SHA-256 分目录。只有下载、确认内容和权限均成功后才整体发布。不同来源共享同一份缓存。冲突时保留已有文件，不强制覆盖。
- 缓存无自动清理，不在每周临时文件清理范围。只处理当前登记快照内的 PDF、JPEG、PNG 和 MP3，单个文件不超过 32 MiB。新日期和仅老师库有的媒体不会自行加入。没有上传、原件删除或调度入口。

### 连接器辅助取回

本机没有独立授权时，当前会话可在允许的范围内用 Google Drive 连接器按文件 ID 查询本人私有文件。下载前后核对文件 ID、唯一父目录、未共享、大小、类型、修改时间和 SHA-256。只接受原始文件，禁止转换格式、公开分享或在命令、回执中写入临时下载链接。

`receive` 只通过标准输入接收二进制内容，核对登记摘要、大小和 MD5 后写入私有缓存。它不做独立云端身份检查，调用方先核对云端权限及版本。下面的方式适用于已经独立核对的现成原始文件。

```sh
scripts/project-python -B scripts/tools/course_media_read.py receive --sha256 "$VERIFIED_FILE_SHA256" --input-by USER < "$VERIFIED_FILE"
```

### 可选的无人值守回源

本机服务无法复用会话连接器的登录。默认不自动查找其他软件的凭据。仅在本人已授权时，给启动服务的进程设置 `COURSE_MEDIA_DRIVE_CREDENTIALS`，值为仓库外的专用 Google OAuth `authorized_user` 文件绝对路径，文件为本人所有、权限 0600。不要在仓库、命令参数、聊天或日志里保存令牌和密钥。

[Google 的逐文件授权](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)需要该应用实际获准访问目标文件。必须能核对已登记文件及各级父目录。先用隔离副本验证，权限不够时保留连接器方案，不自动申请整盘权限。程序仅向固定的 Google 端点[刷新授权](https://developers.google.com/identity/protocols/oauth2/native-app)和[读取原始文件](https://developers.google.com/workspace/drive/api/guides/manage-downloads)，不写令牌、不上传、不改共享。缓存属于本机副本，断网时无法得知之后发生的云端撤权。

### 网页接口及回退

缺件回源仅面向本机回环地址，支持默认的本地前后端端口。保留 GET、HEAD、单段 Range 和条件请求。未登记或来源不允许返回 404，校验冲突返回 409，已登记但暂时不可读返回 503。响应不包含凭据、云端文件 ID 或本机绝对路径。

需要暂停时，在启动网页服务的进程设置 `COURSE_MEDIA_DISABLE_FALLBACK=1`，即可关闭网页缺件回源。取消 `COURSE_MEDIA_DRIVE_CREDENTIALS` 可单独关闭无人值守云端读取。保留本地资料和缓存。不要为此重启行情、归档或推送任务。

## 换目录复核

完整副本应含各日期原件、原清单和各类原始回执。以下命令在本机已登记快照和保留的原终审凭据基础上复核，支持加 `--date YYYY-MM-DD` 限定一个登记日。

```sh
scripts/project-python -B scripts/tools/course_media_read.py verify-copy --archive-root "$RESTORED_TRADE_NOTE_ROOT" --input-by USER
```

按原日期根解释旧主回执和终审回执里的绝对路径，所有当前字节只核对副本。丢件、重建过的不同清单、回执损坏、引用数量不符均阻止通过。`remapped_rows` 为通过原路径解释额外匹配的行数。工具既不修改索引，也不赋予新的终审状态。原 QQ 索引命令仍按原有规则运行。

## 验证

```sh
scripts/project-python -B -m pytest scripts/tests/test_course_media_read.py scripts/tests/test_course_media_archive.py scripts/tests/test_qq_archive_index.py scripts/tests/test_qq_archive_qa.py
npm --prefix web test -- src/__tests__/TeacherNotes.test.tsx
make check
```
