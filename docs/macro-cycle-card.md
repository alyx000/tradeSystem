# 中美利率与美元周期 · 只读宏观参照卡

## 定位与边界

- **用途**：围绕中美利率剪刀差、美元指数（DXY）周期位置、国内 M1-M2 货币剪刀差/通胀温度、全球非美商品（黄金/铜/原油）及 A 股申万一级五大传导分组（商品资源、内需消费、顺周期/地产链、红利防御、利率敏感科技），提供可复核的只读宏观背景参照卡。
- **零侵入约束**：不修改 20:00 `post` 盘后主任务，不写 SQLite 业务表（仅以 `mode=ro` 只读查询 `sector_crowding_daily`），不写关注池/持仓/认知/计划层，不新增 launchd 调度，不推钉钉，不输出具体买卖建议或目标价。

## 常用入口

```bash
# 终端实时预览 Markdown 参照卡（只读不落盘）
scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot

# 生成并原子归档 JSON + Markdown + 离线 HTML 到 data/reports/macro-cycle-card/<YYYY-MM-DD>/
scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot --save --input-by USER

# 历史日期截断回看（拒绝未来日期；历史模式 1..15 日保守截断至 M-2、16..31 日截断至 M-1 防未公告泄露）
scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot --as-of 2026-12-25 --json

# 仅跑外部宏观面板（跳过本地 A 股对照时该面板标 skipped，不影响其余面板 ok 状态）
scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot --no-local-db

# 只读回查已归档快照（强制校验 SHA256 与路径安全）
scripts/project-python -B scripts/tools/macro_cycle_card.py show --date 2026-12-25
scripts/project-python -B scripts/tools/macro_cycle_card.py show --date 2026-12-25 --format html
```

## 五大事实面板与数据源

| 面板 | 主数据源 | 降级数据源 | 核心口径 |
|---|---|---|---|
| **1. 美元指数 DXY** | `sina:forex:DINIW` | `yahoo:DX-Y.NYB` | 20/60/120/250日涨跌、3Y/5Y/10Y 历史分位、MA20/60/250、距 106/108/110 参照带距离 |
| **2. 中美国债与利差** | `akshare:bond_zh_us_rate` | 美债 `tushare:us_tycr` | 中/美 2Y/5Y/10Y/30Y 各自独立去 NaN；**中美 10Y/2Y 利差仅取双方同日有效交集**，休市错位显式注明 |
| **3. 中国货币与通胀** | `tushare:cn_m / cn_cpi / cn_ppi` | `akshare:macro_china_money_supply / macro_china_cpi` | M2/M1 同比、M1-M2 剪刀差及 3Y/5Y 分位、CPI/PPI 与生产/生活资料分化 |
| **4. 全球非美商品** | `sina:global_futures:GC / HG / OIL` | 无（单品种独立失败隔离） | COMEX 黄金（美元/盎司）、COMEX 铜（美分/磅换算为美元/磅）、布伦特原油（美元/桶） |
| **5. A 股内部传导** | 本地只读 `sqlite:sector_crowding_daily` | 可 `--no-local-db` 显式跳过 | 申万 L1 固定 16 行业按五大分组等权聚合，计算「商品资源 − 内需消费」「红利防御 − 利率敏感科技」相对差 |

## 缺口、归档与退出码

- `status = ok`（退出码 `0`）：全部启用面板完整无缺口（含 `--no-local-db` 显式跳过第 5 面板），`--save` 原子落盘 `snapshot.json`、`snapshot.md`、`card.html`。
- `status = partial`（退出码 `2`）：存在局部缺源或数据不足，缺失不补零；默认不覆盖正式归档，显式传 `--allow-partial` 且提供 `--input-by` 时才允许落带 `partial` 标记的本地归档。
- `status = source_failed`（退出码 `2`）：核心宏观面板全部失败，绝不落档。
- 所有归档文件强制 `allow_nan=False` 与 `content_sha256` 校验，`show` 读取时若文件被篡改或结构损坏即 fail-closed 返回退出码 `2`。
