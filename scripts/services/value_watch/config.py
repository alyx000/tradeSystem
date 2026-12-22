"""value-watch 口径常量（spec v8 定稿，用户已确认；改动=口径变更须 bump LOGIC_VERSION）。"""
from __future__ import annotations

# 事件键版本前缀：口径升级 bump = 有意让同一自然事件在新口径下重新评价（旧账本不压制新键）。
# bump 属显式决策，须在 PR 说明重推影响面。
#
# **按事件族独立**（门2 2026-07-25 high finding）：三族键共用一个全局版本时，改任一族
# 口径都会让另两族的 v(N-1) 账本键失效 → ladder enter（永久 active）与 scarcity signal
# （signaled 期间 active）被当新事件重推钉钉。族间口径互不依赖，版本必须解耦。
KEY_VERSIONS: dict[str, int] = {
    # v2（2026-07-25）：episode 退出增加"基准刷新门"（详见 engine.drawdown_events）
    "drawdown": 2,
    "ladder": 1,
    "scarcity": 1,
}

# 快照 payload 版本（`value_watch_daily.logic_version` 列 + 报告页脚）：标记这份快照由
# 哪一代口径算出，任一族 bump 即 +1。不参与事件键，不影响账本去重。
LOGIC_VERSION = 3

# ① 红利买入触发（回撤 episode）
BASIS_WINDOW = 120                      # 波段高点滚动窗口（交易日）
# episode 退出迟滞（用户 2026-07-22 回测后采纳）：进入 dd>=B、退出须 dd < B-HYSTERESIS_PP。
# 无迟滞时 dd 贴档位线抖动会把同一轮回撤拆成多次事件（回测实证：银行一年 9→5 次、
# 长电 15→2 次，砍掉的全是贴线噪音）。发布前口径修订，LOGIC_VERSION 保持 1。
# 迟滞只治贴线抖动，治不了"分母锁死时反弹让读数变浅"——后者由基准刷新门负责
# （用户 2026-07-25 提出，实证 2025-11-11 → 2025-12-10 间隔 22 个交易日、
# 中间最浅 7.14% 却被拆成两轮）。两道门正交，都保留。
HYSTERESIS_PP = 2
BANK_INDEX = "801780.SI"                # 申万一级银行指数
# 2026-12-22 首次核验，之前 119 个开放日只作预热，不补发上线前事件。
INDEX_ANCHOR = "2026-06-30"
INDEX_START = "2026-12-22"
CSI_LOW_VOL = "930955"
SP_LOW_VOL = "SPCLLHCP"
DIVIDEND_INDICES = {
    CSI_LOW_VOL: "中证红利低波动100",
    SP_LOW_VOL: "标普中国A股大盘红利低波50",
}
DRAWDOWN_TARGETS: dict[str, list[int]] = {
    **{code: [10] for code in DIVIDEND_INDICES},
    "801780.SI": [10, 15],              # 银行板块指数：10%/15% 两档
    "600900.SH": [10],                  # 长江电力：仅 10% 档（老师未给 15% 档）
}

# ② 卖出阶梯（读持仓池）
LADDER_CODES: dict[str, str] = {
    "601398.SH": "工商银行", "601939.SH": "建设银行",
    "601288.SH": "农业银行", "601988.SH": "中国银行",
    "600900.SH": "长江电力",
}
LADDER_RUNGS = [10, 15, 20]             # 首触各档提示；20 档后回落全清提示

# ③ 稀缺价值（周线）
SCARCITY_CODES: dict[str, str] = {"600436.SH": "片仔癀"}
MA_SPREAD_MAX = 0.03                    # 周 MA5/10/20 粘合阈值 (max-min)/min ≤ 3%
WARMUP_WEEKS = 35                       # 周 MACD 最少完成周数，不足 → insufficient_history
INVALIDATE_WEEKS = 2                    # signaled 后连续 N 完成周不满足才失效（去抖）

# 采集锚定起点（门1 G2 中等 finding：键确定性依赖"同历史"前提——若 collector 用
# "目标日往前 N 天"滚动窗口，窗口前移会让头部截断处的 dd/EMA 值漂移，已开 episode 的
# crossing_date、scarcity 的临界周随之漂移 → 键变 → 账本去重失效重复推送。
# 因此取数一律从固定锚日起：episode 可任意老，滚动 buffer 无法根治，只有固定起点能保证
# "重跑同历史→同键"。数据量 2 年+日线 × 3 标的，每日一跑完全可接受。）
HISTORY_ANCHOR_DATE = "2024-01-02"      # 固定锚定起点（≥BASIS_WINDOW+WARMUP 深度，勿随日期滚动）

# 认知出处（推送/报告引用区标注）
TEACHER_NOTE_REF = "teacher_notes#391"
