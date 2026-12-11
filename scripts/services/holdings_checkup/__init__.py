"""活跃持仓盘后深度体检（仅本地归档，不推钉钉，不写业务库）。"""
from .service import DEFAULT_ROOT, run

__all__ = ["DEFAULT_ROOT", "run"]
