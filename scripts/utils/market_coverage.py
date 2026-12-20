"""近年沪深北整表最低覆盖，防止行情和证券清单同时缺尾。"""
from collections import Counter


def check_exchanges(day, codes):
    if day < "20250101":
        return
    counts = Counter(code[-2:] for code in codes)
    if len(codes) < 5000 or counts["SH"] < 2000 or counts["SZ"] < 2500 or counts["BJ"] < 200:
        raise ValueError(f"{day} 沪深北覆盖不足 SH={counts['SH']} SZ={counts['SZ']} BJ={counts['BJ']}")
