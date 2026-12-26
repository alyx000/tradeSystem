"""原附件路径优先使用本机静态服务。只有已登记的缺件可在本机回源。"""
from __future__ import annotations

import os
from pathlib import Path
import re

import anyio
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException

from services import course_media as cm
from services.course_media_drive import configured

_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::(?:5173|8000))?")


def reader():
    if os.environ.get("COURSE_MEDIA_DISABLE_FALLBACK") == "1" or not (cm.STATE / cm.PIN).exists():
        return None
    catalog = cm.registered(cm.ARCHIVE, cm.STATE)
    return cm.Reader(catalog, cm.ROOTS, cm.STATE, configured(catalog.folders))


def _private_client(scope, headers):
    client = scope.get("client")
    if not client or client[0] not in {"127.0.0.1", "::1"}:
        return False
    if not _HOST.fullmatch(headers.get("host", "")):
        return False
    site = headers.get("sec-fetch-site", "none")
    if site not in {"same-origin", "same-site", "none"}:
        return False
    if site == "same-site" and not ("origin" in headers or "referer" in headers):
        return False
    for h in ("origin", "referer"):
        for value in headers.getlist(h):
            scheme, sep, rest = value.partition("://")
            if not sep or scheme not in ("http", "https") or not _HOST.fullmatch(rest.split("/", 1)[0]):
                return False
    return True


def _image_type(path):
    # 旧图片可能以不同后缀留档，仅修正响应头，保留原始字节和路径。
    with open(path, "rb") as f:
        signature = f.read(8)
    if signature.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if signature == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return None


def _media_response(result, method, headers):
    # 直接返回校验过的那一份字节，避免校验后再次打开路径。
    data, item = result.data, result.media
    tag = f'"{item.sha256}"'
    fields = {"Cache-Control": "private, no-store", "ETag": tag,
              "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff"}
    if headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=fields)
    status = 200
    if method == "GET" and headers.get("if-range", tag) == tag and "range" in headers:
        match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", headers["range"])
        if match and any(match.groups()):
            first, last = match.groups()
            lo = int(first) if first else max(0, item.size - int(last))
            hi = min(int(last) + 1, item.size) if first and last else item.size
            if lo >= hi:
                fields["Content-Range"] = f"bytes */{item.size}"
                return Response(status_code=416, headers=fields)
            data = data[lo:hi]
            fields["Content-Range"] = f"bytes {lo}-{hi - 1}/{item.size}"
            status = 206
    fields["Content-Length"] = str(len(data))
    return Response(data if method == "GET" else b"", status_code=status, headers=fields, media_type=item.mime)


class CourseAttachments(StaticFiles):
    def __init__(self, *, directory, reader_factory=reader):
        super().__init__(directory=str(directory))
        self.reader_factory = reader_factory
        self._reads = anyio.CapacityLimiter(4)

    def _read_missing(self, path):
        source = self.reader_factory()
        if source is None:
            raise KeyError
        return source.read("attachments/" + path)

    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        else:
            if (response.status_code == 200 and Path(path).suffix.lower() in {".jpg", ".jpeg", ".png"}
                    and getattr(response, "path", None)):
                kind = await anyio.to_thread.run_sync(_image_type, response.path)
                if kind:
                    response.headers["Content-Type"] = kind
            return response

        headers = Headers(scope=scope)
        expected = scope.get("root_path", "").rstrip("/") + "/" + path
        if not cm.valid_relative(path) or scope["path"] != expected or not _private_client(scope, headers):
            raise HTTPException(404)
        try:
            result = await anyio.to_thread.run_sync(self._read_missing, path, limiter=self._reads)
        except KeyError:
            raise HTTPException(404) from None
        except cm.IntegrityError:
            return JSONResponse({"code": "integrity_check_failed", "retryable": False,
                                 "message": "文件或登记信息不一致，已停止读取。"},
                                status_code=409, headers={"Cache-Control": "no-store"})
        except (cm.Unavailable, OSError, ValueError, RuntimeError):
            return JSONResponse({"code": "archive_unavailable", "retryable": True,
                                 "message": "已登记的附件暂时不可用，请恢复连接或补齐本地副本。"},
                                status_code=503, headers={"Cache-Control": "no-store"})
        return _media_response(result, scope["method"], headers)
