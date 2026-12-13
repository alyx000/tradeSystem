"""只投影 2026-10-23 已封存的旧日线缺口。未知版本或其他快照不解码。"""

from __future__ import annotations

import hashlib
import io
import pickle
from datetime import datetime

import numpy as np
import pandas as pd

from .calendar import TZ, local

DAY = "2026-10-23"
PREVIOUS = "2026-08-14"
SHA = "d24b6d8f64d4ebf1215adaba0e324bb80932cb95b0ba337f1957cf37d04bcfc1"
FIELDS = ("open", "high", "low", "close", "vol", "amount", "adj_factor")


class _Block:
    """仅持有数据。即使读取已知文件也不导入或执行快照里指向的任何类。"""

    def __init__(self, *args):
        self.args = args

    def __setstate__(self, state):
        self.state = state


class _Projection(pickle.Unpickler):
    def find_class(self, module, name):
        if name not in {
            "DataFrame",
            "BlockManager",
            "_unpickle_block",
            "_reconstruct",
            "ndarray",
            "dtype",
            "slice",
            "_new_Index",
            "Index",
            "RangeIndex",
            "_frombuffer",
        }:
            raise ValueError("未知的历史行情列块")
        return _Block


def project(raw):
    # 只允许唯一已核对的序列。SHA 固定在代码中，不能由外部清单指定。
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("不是已核实的历史行情快照")
    blocks, axes = _Projection(io.BytesIO(raw)).load().state["_mgr"].args
    labels = axes[0].args[1]["data"].state[-1]
    data = {}
    for block in blocks:
        arr, loc, level = block.args
        _, shape, dtype, fortran, values = arr.state
        indices = range(*loc.args)
        if level != 2 or fortran or shape != (len(indices), 773110):
            raise ValueError("行情投影维度异常")
        if dtype.args[0] == "f8" and dtype.state[1] == "<":
            columns = np.frombuffer(values, dtype="<f8").reshape(shape)
        elif dtype.args[0] == "O8" and isinstance(values, list):
            columns = [
                values[i * shape[1] : (i + 1) * shape[1]] for i in range(shape[0])
            ]
        else:
            raise ValueError("行情投影类型异常")
        for key, col in zip(indices, columns, strict=True):
            if labels[key] in ("ts_code", "trade_date", *FIELDS):
                data[labels[key]] = col
    df = pd.DataFrame(data)
    if df.duplicated(["ts_code", "trade_date"]).any():
        raise ValueError("历史行情身份重复")
    return df


def verified_bridge(m, first, last, days):
    """仅追加两端中间缺失的日期。两个原始来源均须逐证券核对边界日。"""
    folder = m.base / "volume-buildup/runs" / DAY
    manifest = m._manifest(DAY)
    path = folder / "cache/daily.pkl"
    name = m.relative(path)
    at = datetime.fromtimestamp(path.stat().st_mtime, TZ)
    if (
        not manifest
        or manifest["source_sha256"].get(str(path.resolve())) != SHA
        or not local(DAY, "15:00") <= at < local(DAY, "23:59:59")
        or path.stat().st_size > 105_000_000
    ):
        raise ValueError("滚动日线清单、时间或摘要不一致")
    df = project(path.read_bytes())
    cov = manifest["coverage"]
    dates = sorted(df.trade_date.unique())
    if (
        len(dates) != cov["open_days"]
        or len(df) != cov["total_rows"]
        or dates[0] != cov["start"]
        or dates[-1] != DAY
        or cov["end"] != DAY
        or dates[-len(days) :] != days
    ):
        raise ValueError("滚动行情开放日或总行数不一致")
    m.track(name, SHA, at, len(df))
    frames = {
        d: g.set_index("ts_code")[list(FIELDS)].sort_index()
        for d, g in df.loc[df.trade_date >= PREVIOUS].groupby("trade_date")
    }
    for d, original in ((PREVIOUS, first), (DAY, last)):
        target = frames[d]
        if not target.index.equals(original.index) or not np.allclose(
            target.to_numpy(), original.to_numpy(), rtol=0, atol=1e-8
        ):
            raise ValueError("历史接续日行情或因子存在差异")
    return at, {d: frames[d] for d in days[1:-1]}
