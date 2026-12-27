"""低位分型 K 线，严格区分突破后两个交易日。"""

VERSION = "julei-fractal-v1"
FOLDER = "julei-fractal"
GROUPS = {2: "分型二阴", 1: "分型首阴"}
STAGES = {2: "julei-fractal-second", 1: "julei-fractal-first"}
HORIZONS = (1, 3, 5, 10)
