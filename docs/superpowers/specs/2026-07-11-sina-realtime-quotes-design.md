# 新浪股票与指数实时报价

[SinaProvider](../../../scripts/providers/sina_provider.py) 的 `get_realtime_quotes` 按代码批量查询行情。本文保留 2026-07-11 的选型记录，接口说明按 2026-12-12 的实现核对。

## 选型与历史实测

2026-07-11 本机通过新浪 HTTPS 行情接口串行请求 5,609 个代码，含北交所，每片最多 800 码，全程约 6.4 秒。当时其他候选来源在本机出现访问或接口错误。**这次测量只反映当时的网络、样本和批量设置**，不能据此推断当前延迟、数据覆盖或可用性。

最初的设计只覆盖实时报价。现在[注册入口](../../../scripts/main.py)会按配置加载 `SinaProvider`，盘中监控已使用实时报价。分钟线、盘后跨资产报价和 ETF 期权链有独立的方法与校验，本文只描述 `get_realtime_quotes`。盘中时段、报价新鲜度和提醒规则由调用方校验，见[价位规则](../../intraday-price-rules.md)。

## 请求与代码转换

```python
def get_realtime_quotes(self, codes: list[str], include_book: bool = False) -> DataResult:
    ...
```

1. 初始化只检查 `requests` 依赖。`get_capabilities()` 声明可用方法，[数据源注册表](../../../scripts/providers/registry.py)通过能力名路由。初始化成功不能证明网络可达。
2. 优先传完整代码。`.SH`、`.SZ`、`.BJ` 分别转换为 `sh`、`sz`、`bj` 前缀。数字部分必须为六位。裸码按前缀推断市场，指数尤其需要后缀，例如 `000001.SH` 和 `000001.SZ` 指向不同对象。`.CSI` 等不支持的后缀跳过并记录原因。
3. 按转换后的代码去重，串行分片请求 `https://hq.sinajs.cn/list=`，每片最多 800 码，`timeout=10` 秒。会话设置 `Referer` 为 `https://finance.sina.com.cn`，响应按 GBK 解码。原始行按返回代码匹配请求，调用方应按 `code` 对齐结果。
4. 每片请求都完成后解析报价。任一片请求抛错时整批失败，错误中保留分片序号。单码解析失败时仍可返回其他有效报价。

## 返回字段

成功时 `DataResult.data` 为报价列表，`source` 为 `sina`，`timeliness` 为 `REALTIME`。原始字段下标从 0 开始。

| 字段 | 来源 | 解释 |
| --- | --- | --- |
| `code`、`name` | 请求映射、字段 0 | 标准代码及中文名称 |
| `open`、`pre_close`、`price`、`high`、`low` | 字段 1 至 5 | 开盘、昨收、最新、最高、最低 |
| `pct_chg` | 最新价与昨收 | `(price - pre_close) / pre_close × 100`，保留四位小数。昨收非正时为 `None`。 |
| `volume`、`amount` | 字段 8、9 | 原始成交量和成交额。股票按股、元保留，指数沿用来源口径。 |
| `quote_date`、`quote_time` | 字段 30、31 | 源报价日期和时间。消费方还须判断是否属于目标日和有效时段。 |

### 可选买卖一档

仅当 `include_book=True` 且代码属于支持的沪深人民币普通股号段时附加 `book`。指数、基金、北交所等不套用普通股盘口布局。买一取字段 10、11，卖一取字段 20、21，各侧先数量后价格。

- `bid1_size`、`ask1_size` 保留原始股数，`size_unit` 为 `shares`，`unit_evidence` 记录单位依据。`bid1_price`、`ask1_price` 单位为元。
- 同侧价量全零表示空档。格式错误、负数或只有一项为零时，该侧价量都为 `None`。另一侧独立解析。

## 缺口与错误

| 情形 | 直接调用 `SinaProvider` 的结果 |
| --- | --- |
| 空列表或没有有效代码 | `data=None`，`error` 为“无有效代码” |
| 单码无数据、响应缺行、字段不足 32 个、数值解析失败或非有限 | 跳过该码，在 `note` 记录原因 |
| 最新价小于等于零 | 记录“停牌或无最新价”，跳过该码，避免产生虚假跌幅 |
| 有有效请求但没有一条有效报价 | `data=None`，`error` 为“全部代码无有效行情”，保留 `note` |
| 任一分片超时或 HTTP 请求失败 | `data=None`，整批报错，不返回其他分片作完整快照 |

**收到非空列表仍需核对请求覆盖。** `registry.call` 在方法成功时直接返回结果，部分缺码不会逐码触发其他来源。所有候选来源都失败时，汇总错误的 `source` 为 `registry`。

## 离线验证

[报价测试](../../../scripts/tests/test_sina_provider.py)使用模拟响应覆盖代码转换、混合报价、分片失败、盘口和缺行。以下命令在仓库根目录执行，排除真实网络抽检。

```sh
scripts/project-python -B -m pytest -q scripts/tests/test_sina_provider.py -k "not real_network"
```
