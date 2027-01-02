# Tushare 接口免费替代源对照参考

本文沉淀自已归档的历史实测调研（A–F 六组，核对窗口：2026-04-29 至 2026-05-29 共 20 个交易日，通过 Python 实跑取数与 Tushare 逐字段比对）。仅作为数据源故障降级与后续 provider 演进的技术参考，不代表生产已切换对应数据源；具体运行数据源配置仍以代码与 `config/data-sources.yaml` 为准。

## 核心结论

- **可替代覆盖**：约 39 项底层接口中，绝大多数可由免费源（新浪、百度、巨潮、交易所官网、yfinance、东方财富）覆盖；其中个股日线、均线、两融、龙虎榜、个股复权因子、交易日历、外盘指数等在实测窗口内达到逐位精确或误差极小。
- **4 类无免费等价源的硬缺口**：
  1. **北向资金**（`moneyflow_hsgt` 净额与 `hsgt_top10` 十大活跃股）：交易所官方已于 2024-08-16 停更日度明细，免费公开源均无法取得。
  2. **量比 `volume_ratio`**：无独立免费历史快照源。
  3. **概念题材最强板块 `limit_cpt_list`**：无等价免费概念涨停统计接口。
  4. **同花顺概念成分 `ths_member`**：无同分类体系免费成分函数（仅能用东财成分跨体系近似，名称不可直接互换）。
- **网络可用性边界**：在东方财富端点不可达或限流环境下，akshare 默认东财后端会批量失败；改用新浪、百度、巨潮、交易所官网与 yfinance 后端仍可覆盖大部分核心数据。
- **原调研记录的两处 provider 缺陷已修复**：原报告指出 `tushare_provider.get_top_volume_stocks` 成交额换算偏大 10 倍（应为 `/1e5`）及 `akshare_provider` 涨停榜封单列名映射错误（应取 `封板资金`），两处问题均已在主线代码中修复。

## 分组接口对照表

### A 组：指数与个股行情

| # | Tushare 接口 / 能力 | 推荐免费替代源 | 实测结论 | 口径与时效说明 |
| --- | --- | --- | --- | --- |
| 1 | `index_daily` 指数日线 | akshare 新浪 `stock_zh_index_daily` | 基本对得上 | OHLC 精确；涨跌幅需按前收自算；成交量单位「股」= Tushare「手」×100；新浪无指数历史成交额列（腾讯接口 `amount` 实为成交量） |
| 2 | `market_volume` 两市成交额 | 新浪实时 `hq.sinajs.cn` | 当日精确 | 仅当日实时精确；历史两市成交额仍依赖东财或 Tushare |
| 3 | `index_weekly` 指数周线 | 新浪日线按 `W-FRI` 重采样 | 对得上 | 逐周收盘精确一致 |
| 4 | `market_breadth` 涨跌家数 | 新浪 `stock_zh_a_spot` | 基本对得上 | 仅当日实时快照；总数差 <0.5%（北交所口径差异） |
| 5 | `stock_daily` 个股日线 | 新浪 `stock_zh_a_daily` | 对得上 | OHLC/成交额精确；`volume` 为股（×100）、换手率为小数（×100）、涨跌幅与振幅需自算 |
| 6 | `stock_ma` 均线 | 新浪日线自算 | 对得上 | MA5/10/20 样本零误差 |
| 7 | `top_volume_stocks` 成交额 Top | 新浪实时快照排序 | 对得上 | 仅当日快照；Top20 代码与排序一致 |

### B 组：每日指标、复权因子与基础资料

| # | Tushare 接口 / 能力 | 推荐免费替代源 | 实测结论 | 口径与时效说明 |
| --- | --- | --- | --- | --- |
| 8 | `daily_basic` 每日指标 | 新浪换手率 + 百度 `stock_zh_valuation_baidu` | 部分对得上 | 缺量比 `volume_ratio`；百度 PB 仅 2 位小数（偏差约 0.05%–1.7%）且市值单位为亿元（Tushare 为万元）；全市场历史同日截面需逐股拉取 |
| 9 | `adj_factor` 复权因子 | 新浪后复权 ÷ 不复权收盘比值 | 对得上 | 241 交易日归一化最大误差约 0.036% |
| 10 | `stock_basic` 列表/简称 | akshare `stock_info_a_code_name` | 对得上 | 代码集合一致，仅当前快照 |
| 11 | `stock_st` ST 列表 | `stock_info_a_code_name` 名称筛 ST | 对得上 | 仅当前快照，无法还原历史 ST 状态 |
| 12 | `trade_cal` 交易日历 | akshare `tool_trade_date_hist_sina` | 对得上 | 实测整月交易日完全一致 |
| 13 | `daily_info` 交易所统计 | `stock_sse_summary` + `stock_szse_summary` | 对得上 | 市值与成交额精确；上交所接口仅最新快照 |

### C 组：涨跌停体系

| # | Tushare 接口 / 能力 | 推荐免费替代源 | 实测结论 | 口径与时效说明 |
| --- | --- | --- | --- | --- |
| 14 | `limit_list_d` 涨停榜 | akshare 东财 `stock_zt_pool_em` | 近窗口精确 | 含封板资金、连板、首封时间；**仅保留最近约 13 个交易日** |
| 15 | `limit_list_d` 跌停榜 | akshare 东财 `stock_zt_pool_dtgc_em` | 近窗口基本一致 | 样本日存在 1 只边界差异（49 vs 50）且缺首次封板时间字段，同样受近窗口限制 |
| 16 | `stk_limit` 涨跌停价 | 按板块涨跌幅限制（10%/20%/30%）自算 | 基本对得上 | 样本核验约 99.91%；需单独处理 ST、新股与特殊规则 |
| 17 | `limit_step` 连板天梯 | 由涨停池连板数字段分组还原 | 基本对得上 | 与 Tushare `limit_step` 口径存在细微差异 |
| 18 | `limit_cpt_list` 最强板块 | 无 | 硬缺口 | 无可用免费等价接口 |

### D 组：板块与资金流

| # | Tushare 接口 / 能力 | 推荐免费替代源 | 实测结论 | 口径与时效说明 |
| --- | --- | --- | --- | --- |
| 19 | `sector_rankings` 申万行业 | akshare `sw_index_second_info` | 局部可替代 | 分类数量基本一致（L2 实测 134 vs 131），但缺少当日涨跌幅排序；不可直接用东财行业名替代申万名称 |
| 20 | `sector_rankings` 同花顺概念 | akshare `stock_fund_flow_concept`（即时）+ `stock_board_concept_name_ths` | 当日对得上 | 涨跌幅排行来自 `stock_fund_flow_concept`（仅即时快照、无历史回溯），`stock_board_concept_name_ths` 仅覆盖概念清单名称 |
| 21 | `moneyflow_ind_ths` 同花顺行业资金 | akshare `stock_fund_flow_industry` | 当日对得上 | 仅即时快照，无历史回溯 |
| 22 | `moneyflow_cnt_ths` 同花顺概念资金 | akshare `stock_fund_flow_concept` | 当日对得上 | 仅即时快照，无历史回溯 |
| 23 | `moneyflow_ind_dc` 东财行业/概念资金 | akshare `stock_sector_fund_flow_rank` | 依赖东财可达 | 东财端点断连时无法补核 |
| 24 | `moneyflow_mkt_dc` 大盘资金流 | akshare `stock_market_fund_flow` | 依赖东财可达 | 含历史序列，依赖东财网络可达性 |
| 25 | `index_classify` 申万分类 | akshare `sw_index_first_info` / `second_info` | 对得上 | L1/L2 分类结构基本一致 |
| 26 | `ths_index` 同花顺板块主数据 | akshare `stock_board_concept_name_ths` | 基本对得上 | 概念总数口径略有差异 |
| 27 | `ths_member` 同花顺概念成分 | 无同体系函数 | 硬缺口 | 跨体系映射会引入概念名称漂移 |

### E 组：资金、两融、龙虎榜与大宗交易

| # | Tushare 接口 / 能力 | 推荐免费替代源 | 实测结论 | 口径与时效说明 |
| --- | --- | --- | --- | --- |
| 28 | `moneyflow_hsgt` 北向净额 | 无（官方停更） | 硬缺口 | 官方已停更，akshare 历史接口返回空值且耗时较长 |
| 29 | `hsgt_top10` 北向十大活跃股 | 无（官方停更） | 硬缺口 | 数据止于 2024-08-16 |
| 30 | `margin` 两融汇总 | `stock_margin_sse` + `stock_margin_szse` | 逐位精确 | 需注意沪市单位（元）与深市单位（亿元）换算，且 Tushare 含北交所 |
| 31 | `margin_detail` 逐股两融 | `stock_margin_detail_sse` / `szse` | 沪深逐位精确 | 代表股融资余额逐位一致，但同样不含北交所（样本日 4,365 vs 4,053） |
| 32 | `top_list` 龙虎榜 | akshare `stock_lhb_detail_em` | 逐位精确 | 因上榜原因拆分粒度不同，比对应按去重代码与金额口径，而非总行数 |
| 33 | `block_trade` 大宗交易 | akshare `stock_dzjy_mrmx` | 基本对得上 | 单笔精确，但全市场笔数与总额存在约 19% 口径差异，全市场聚合不可直接互换 |

### F 组：公告、监管事件与外盘指数

| # | Tushare 接口 / 能力 | 推荐免费替代源 | 实测结论 | 口径与时效说明 |
| --- | --- | --- | --- | --- |
| 34 | `anns_d` 个股/市场公告 | akshare 东财公告端点 | 依赖东财可达 | 现行系统已停采全市场公告，仅按需查询持仓与关注股 |
| 35 | `disclosure_date` 财报披露计划 | akshare 巨潮 `stock_report_disclosure` | 对得上且覆盖更全 | 非东财源、稳定性好，可避免单页 3,000 行截断问题 |
| 36 | `share_float` 限售解禁 | 东财 `stock_restricted_release_detail_em` | 依赖东财可达 | 东财不可达时需保留原主源 |
| 37 | `suspend_d` 停复牌 | akshare 东财 `stock_tfp_em` | 基本对得上 | 返回偏向查询时点快照，接入时须按「停牌时间」显式过滤目标交易日 |
| 38 | `stk_alert` / `stk_shock` 监管异动 | akshare `stock_changes_em`（近似） | 建议留主源 | 口径与交易所监管异动列表不等价 |
| 39 | `index_global` 外盘指数 | `yfinance`（`^DJI` / `^IXIC` / `^GSPC` / `^N225` / `^KS11`） | 逐行精确 | 同交易日收盘价完全一致 |

## 跨组接入注意事项

1. **快照与历史回溯不可混用**：同花顺资金流、全市场涨跌家数、当前 ST 列表、成交额 Top 与东财涨停池（仅约 13 日）均存在历史回溯限制，不可静默用当日快照回填历史交易日。
2. **板块分类体系严格隔离**：申万、东财、同花顺三套板块命名与成分不等价；降级替代必须同体系对同体系，跨体系切换需显式标记来源与口径变化。
3. **单位与聚合口径校验**：
   - 新浪个股/指数成交量单位为「股」（Tushare 为「手」），换手率为小数（Tushare 为百分比）。
   - 上交所两融汇总单位为「元」，深交所为「亿元」，且 Tushare 两融汇总与逐股明细均包含北交所（交易所免费源仅覆盖沪深）。
   - 龙虎榜按去重代码集合与买卖金额核验；大宗交易全市场汇总不可跨源直接拼接。
   - 停复牌快照需按目标事实日二次过滤，避免把未来或历史停牌混入当日截面。
