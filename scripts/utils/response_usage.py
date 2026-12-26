"""仅用于已核验的默认档 Astra 响应，计费口径与六组试点共用。"""


def usage(payload, *, output_cap=None):
    """微美元整数，缓存读取按每百万 $0.40 向上取整，输出已含推理。"""
    u = payload.get("usage")
    if not isinstance(u, dict) or payload.get("service_tier", "default") != "default":
        raise ValueError("无有效用量")
    n, out = u.get("input_tokens"), u.get("output_tokens")
    detail = u.get("input_tokens_details", {})
    if not isinstance(detail, dict):
        raise TypeError("无效用量明细")
    cached = detail.get("cached_tokens", 0)
    writes = detail.get("cache_write_tokens")
    if not all(type(x) is int and x >= 0 for x in (n, out, cached)) or not n or (output_cap is not None and out > output_cap):
        raise ValueError("无效计费数量")
    if writes is None:
        writes = n - cached
    if type(writes) is not int or writes < 0 or writes + cached > n:
        raise ValueError("无效缓存用量")
    cost = (n - writes - cached) * 8 + (cached * 4 + 9) // 10 + writes * 10 + out * 40
    return {
        "input_tokens": n,
        "output_tokens": out,
        "cached_tokens": cached,
        "write_tokens": writes,
        "estimated_writes": detail.get("cache_write_tokens") is None,
        "micro_usd": cost,
    }
