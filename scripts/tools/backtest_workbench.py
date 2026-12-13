"""在主项目的独立研究环境预览现有 React 页面。仅注册回测 API，不启动生产应用及其它业务能力。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))


def create_app(source: Path):
    from api.routes.backtest import router

    app = FastAPI(title="本地量化回测", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.backtest_source_root = source.resolve()
    app.include_router(router)
    dist = ROOT / "web/dist"
    if not (dist / "index.html").is_file():
        raise ValueError("先在 web 目录执行 npm run build")
    app.mount("/assets", StaticFiles(directory=str(dist / "assets")), name="assets")

    @app.get("/")
    def start():
        return RedirectResponse("/backtest")

    @app.get("/favicon.svg")
    def favicon():
        return FileResponse(dist / "favicon.svg")

    @app.get("/backtest")
    def page():
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-store"})

    return app


def main():
    import uvicorn

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--source-root", type=Path, default=ROOT, help="只读本地 TradeSystem 数据根目录"
    )
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args()
    if not 0 <= args.port <= 65535:
        p.error("端口无效")
    try:
        app = create_app(args.source_root)
    except ValueError as exc:
        p.error(str(exc))
    uvicorn.run(
        app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False
    )


if __name__ == "__main__":
    main()
