"""趋势主升检测器阈值（O1 锁定默认；可经 CLI flag / config 覆盖，上线后用真实数据校准）。"""

from utils.ma_position import MIN_LOOKBACK_NATURAL_DAYS


# 首次涨停加速：近 N 交易日内除今日外无涨停
FIRST_LIMIT_LOOKBACK_DAYS = 60

# 加速达标阈值（board-aware）：鞠磊「主板涨停 / 20cm(创业板/科创板)涨15%以上」。
# 双创只需 15%（不必全 20% 涨停）即视为加速；同时作用于「今日加速」与「窗口内先前加速」判定。
ACCEL_DUAL_BOARD_MIN_PCT = 15.0

# 缓涨（角度）：近 M 交易日累计涨幅区间，且期间无涨停
# 上限校准（2026-06-13，用户判断）：40→45。真实样本 605358 立昂微 0508 半导体首板，
# 20 日累涨 42.6% 原差 2.6 点被剔；用户判定其为有效趋势主升，放宽至 45%。单样本调参，后续多日复核。
GENTLE_RISE_WINDOW = 20
GENTLE_RISE_MIN_PCT = 5.0
GENTLE_RISE_MAX_PCT = 45.0

# 贴 MA5：|close - MA5| / MA5 <= 阈值
NEAR_MA5_MAX_DEVIATION = 0.03

# 缩量阴线买点：vol <= min(昨量, MA5量) * 阈值
SHRINK_VOLUME_RATIO = 0.8

# 远离 MA5 见顶：(close - MA5) / MA5 >= 阈值（仅标记，不退池）
FAR_FROM_MA5_MIN_DEVIATION = 0.08

# 历史不足兜底：bar 数 < 此值的检测返回 insufficient_history
MIN_BARS_FOR_SIGNAL = 10

# 漏斗扫描参数（scanner）
RANGE_LOOKBACK_DAYS = 90        # 检测器口径（首次涨停/缓涨/趋势破坏）——切片窗口，行为不变
# 均线位置取数窗口：复用 utils 真源（由 FIB_MA_WINDOWS 推导，校准依据见该处注释）。
# 一次拉长窗口再切片给检测器，不增加 provider 调用次数；检测器仍只吃末 RANGE_LOOKBACK_DAYS 的切片。
MA_POSITION_LOOKBACK_DAYS = MIN_LOOKBACK_NATURAL_DAYS
DEFAULT_TOP_K_SECTORS = 5       # 主线池默认取成交额集中度 Top-K 申万二级
MAIN_SECTOR_LOOKBACK_RECORDS = 3  # 自动申万主线最多观察最近 3 个有效集中度快照
MAIN_SECTOR_MIN_HITS = 2          # 有 2+ 个有效快照时，目标板块至少命中 2 次
DEFAULT_TOP_CONCEPTS = 8        # 概念分支(main_line=l2+concept)取资金净流入 Top-M；初值待月度验证校准
CONCEPT_PREFETCH_MIN = 40       # trend-leader 只查资金流靠前概念成员，避免 ths_member 全量扫
CONCEPT_PREFETCH_MULTIPLIER = 5 # 预取窗口= max(40, Top-M*5)，给容器/缺成员概念留过滤余量
# 概念分支成员数上限：净流入排序前先剔除「容器概念」（融资融券3845/深股通1738/华为概念1009 等遍地标签，
# 聚合净流入天然霸榜但非鞠磊式窄分支）。0522 真实数据验证 cap=300 能干净分离——窄主题分支
# (CPO 195 / PCB 216 / 液冷服务器 214 / 存储芯片 192) 全部 <300，容器(>600) 全部出局。
# 已知限制（defer，触发条件=将默认从 l2 翻到 l2+concept 时再收紧）：弱市无热点日，Top-M 净流入会被
# 防御性篮子（高股息精选/证金持股/同花顺中特估100/白酒/期货概念）填满（成员数<300 过闸但非趋势分支）。
# 全月 27 天验证约 12% 纯概念分支属此类，集中在 l2 入池≈0 的弱市日；默认 l2 时不触发。
# 收紧方案（2026-06 校准结论）：净流入下限门槛【已证伪，勿用】——弱市避险是真金白银大额净流入，
# 高股息精选 0529 净流入 121 反高于正常日真分支（量子科技 78 / CPO 75 / 先进封装 137），金额维度切不开。
# 正解 = 定向防御篮子黑名单（这组风格篮子稳定可枚举，按名字剔，不误伤真分支），可叠极低净流入下限(T≈50)
# 顺手清弱市边角弱题材。翻默认前实现黑名单即可。
CONCEPT_MAX_MEMBERS = 300

# 历史「首次涨停」判定：板块涨停比例直接复用 utils/price_limit.limit_pct_for（权威，含 ST/北交所/双创）。
# 用 pct_chg 回判历史涨停时乘以容差因子（涨停日 pct_chg 因舍入可能略低于名义比例，如 10% 板显 9.96）。
LIMIT_DETECT_FACTOR = 0.98  # 主板 10×0.98=9.8 / 双创 20×0.98=19.6 / 北交所 30×0.98=29.4 / ST 5×0.98=4.9
