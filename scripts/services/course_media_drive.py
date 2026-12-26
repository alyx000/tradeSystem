"""可选的独立 Google Drive 读取。仅显式提供的专用授权可用，不复用其他程序的登录。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from time import monotonic

import requests

from services.course_media import ID, ROOT, IntegrityError, Unavailable, regular, require

SETTING = "COURSE_MEDIA_DRIVE_CREDENTIALS"
_FILES = "https://www.googleapis.com/drive/v3/files/"
_FIELDS = ("id,name,mimeType,parents,ownedByMe,permissions(type,role),shared,trashed,driveId,"
           "shortcutDetails,size,modifiedTime,sha256Checksum,md5Checksum,version,capabilities(canDownload)")


def _auth(session, credential):
    require(credential.is_absolute() and not credential.is_relative_to(ROOT))
    auth = json.loads(regular(credential, private=True, limit=16384))
    require(auth.get("type") == "authorized_user")
    values = {key: auth[key] for key in ("client_id", "client_secret", "refresh_token")}
    require(all(isinstance(v, str) and v.strip() for v in values.values()))
    # 固定端点，不接受配置文件提供的目标 URL，不在磁盘持久化 access_token。
    with session.post("https://oauth2.googleapis.com/token", data={**values, "grant_type": "refresh_token"},
                      timeout=(5, 15), allow_redirects=False) as response:
        if response.status_code != 200:
            raise Unavailable("云端授权暂不可用")
        body = response.json()
        require(body["token_type"].lower() == "bearer" and body["access_token"])
        session.headers["Authorization"] = "Bearer " + body["access_token"]


def _metadata(session, fid, name, mime, parent):
    require(ID.fullmatch(fid))
    with session.get(_FILES + fid, params={"fields": _FIELDS},
                     timeout=(5, 12), allow_redirects=False) as resp:
        if resp.status_code != 200:
            raise Unavailable("无法核对云端信息")
        data = resp.json()
    require(data["id"] == fid and data["name"] == name and data["parents"] == [parent]
            and data["mimeType"] == mime and data["ownedByMe"] is True
            and data["shared"] is False and data["trashed"] is False
            and not data.get("driveId") and not data.get("shortcutDetails")
            and data["permissions"] == [{"type": "user", "role": "owner"}])
    return data


def _verify(session, folders, item):
    chain = [*folders[:3], *(f for f in folders[3:] if f[1] == item.parent)]
    require(len(chain) == 4)
    for name, fid, parent in chain:
        _metadata(session, fid, name, "application/vnd.google-apps.folder", parent)
    meta = _metadata(session, item.file_id, item.name, item.mime, item.parent)
    require(meta["capabilities"]["canDownload"] is True and meta["modifiedTime"] == item.modified
            and int(meta["size"]) == item.size and meta["sha256Checksum"] == item.sha256
            and meta["md5Checksum"] == item.md5 and meta["version"])
    return meta["version"]


def _fetch(credential, folders, item):
    try:
        with requests.Session() as session:
            session.trust_env = False
            _auth(session, credential)
            version = _verify(session, folders, item)
            with session.get(_FILES + item.file_id, params={"alt": "media"}, stream=True,
                             timeout=(5, 30), allow_redirects=False) as resp:
                if resp.status_code != 200:
                    raise Unavailable("暂时无法取回原件")
                data = bytearray()
                end = monotonic() + 180
                for part in resp.iter_content(64 * 1024):
                    if monotonic() > end:
                        raise Unavailable("读取超时")
                    require(len(data) + len(part) <= item.size)
                    data.extend(part)
            item.check(data)
            require(_verify(session, folders, item) == version)
            return bytes(data)
    except (IntegrityError, Unavailable):
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, requests.RequestException):
        raise Unavailable("无法完成云端核验") from None


def configured(folders):
    path = os.environ.get(SETTING)
    if not path:
        return None
    return lambda item: _fetch(Path(path), folders, item)
