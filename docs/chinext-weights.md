# 创业板指历史成分股与权重

指数代码为 `399006.SZ`。系统保存国证指数的月度全表、每日成分名单和当天实际披露的权重，并从 Tushare 逐月回补历史。每个版本同时记录表内事实日、系统取得时间、来源、请求者、原件路径及 SHA-256。原发布时刻缺证据时留空。

| 来源 | 事实日期与覆盖 |
| --- | --- |
| 国证「样本权重」XLSX | 读取原表的日期、6 位样本代码、简称、行业、权重百分数。 |
| 国证当日样本 XLS | 保留整份名单；只累计数值权重，原表显示 `--` 的成员权重为 `null`。下载文件名里的日期可能是下载日。 |
| Tushare `index_weight` | 逐月请求原始 `index_code/con_code/trade_date/weight`。同月有多个事实日则分别保存。该接口未提供简称和行业。 |

国证原始下载、指数说明和 Tushare 字段可对照查验。[国证指数](https://www.cnindex.com.cn/module/index-detail.html?activeName=2&indexCode=399006) · [Tushare 指数成分和权重](https://tushare.pro/document/2?doc_id=96)

## 迟到的当期披露

盘后取得的国证当期表若仍属前一日，回执标记 `pending_disclosure`。可用 `scripts/project-python -B scripts/tools/chinext_weights.py disclosure --date YYYY-MM-DD --input-by USER` 单查指定日期。只有原表事实日完全一致时才写入该日快照，取得时间按实际下载时间记录。回查当晚已知数据请带 `--known-by`。原件归档成功与完整权重披露分别判断，未披露权重保持空值。该操作不启动历史和月度批次。

## 查询

以下命令在仓库根目录运行。默认取观察日及以前最近一份完整权重；返回的 `fact_date` 是这份权重自己的日期。`--view members` 取最近的完整名单，附其当日实际披露的权重。`--view disclosed` 也可查只获部分证据的早期快照。每个视图选用同一来源的一个版本。`--code` 可重复使用。

```bash
python3 scripts/tools/chinext_weights.py show --as-of 2026-11-27 --code 300308 --code 300502 --code 300394
python3 scripts/tools/chinext_weights.py show --as-of 2026-11-27 --view members --code 300308
python3 scripts/tools/chinext_weights.py show --as-of 2026-11-27 --known-by 2026-11-27T20:00:00+08:00
```

回放当时系统实际能看到的版本时，传入含时区的 `--known-by`。例如，11 月 29 日补采的 10 月档可用于事后研究。将取得截止时间设成 11 月 27 日，则这份补采档不会出现。查询会校验快照及入选原件，回执可追查后续修订。

## 定时采集与回补

现有工作日 20:00 的盘后 runner 调用 `chinext_weights.py daily`，根据上海时间和本地 SSE 开放日日历执行。每次独立取得两份国证原表，核对最近应齐的月度权重，并轮流补采自 2010 年 6 月以来最多 6 个更早的缺月。连接故障中止本轮连续历史请求，后续运行继续。手工回补可指定整个日期范围。结果保存在 `data/reports/chinext-weights/`，其中 `raw/` 为原件或接口原始字段 CSV，`snapshots/` 为按事实日保存的版本，`runs/` 为执行回执。

```bash
python3 scripts/tools/chinext_weights.py daily --date 2026-11-27 --input-by USER
python3 scripts/tools/chinext_weights.py backfill --start-month 2010-06 --end-month 2026-10 --input-by USER
python3 scripts/tools/chinext_weights.py import-cni --kind monthly --file 399006_cons.xlsx --source-url 'https://www.cnindex.com.cn/sample-detail/download-history?indexcode=399006' --input-by USER
```

普通回补可复用已核验月末。若缺少整月开放日日历，则接受自然月末有证据的日期，或月结之后重新查询全月留下的回执，展示仍保留实际事实日。`--refresh` 重新请求指定区间。成员重复、错指数、错月、已知休市日、权重越界或全表权重合计超出披露精度均拒收。缺失权重不会补零。重复取得保留轻量回执，来源修订保留旧值。国证当前样本暂只披露部分权重时，仍可验收当日的成员名单；月度目标缺失或该轮来源失败会返回非零退出码。

指数在 2010 年 8 月 20 日达到 100 只样本。最初两个可核对的月末分别为 2010-06-30 的 86 只和 2010-07-30 的 93 只。此前其他日期如未核准应有样本数，归档可见，但完整性保留为待核。[深交所发布公告](https://www.szse.cn/disclosure/notice/general/t20100531_500454.html) · [国证首次调样说明](https://www.cnindex.com.cn/zh_information/notices_news/2010/201207/P020191213351775959318.pdf) · [早期月末样本数比对](https://github.com/th19xcf/python-quant/blob/main/docs/evidence/指数历史成分重建_20261109/指数历史成分重建_2026-11-09.md)
