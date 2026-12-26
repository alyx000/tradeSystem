"""所有原件、远端和回执均为临时样本。"""
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import replace
from hashlib import md5, sha256
import json
import os
from pathlib import Path
import sqlite3
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.course_attachments import CourseAttachments
from services import course_media as cm
from services import course_media_drive as drive
from tools import course_media_read as cli

DAY = "2026-10-30"
A = f"attachments/{DAY}/示例.png"
Q = f"tradeNote/{DAY}/原图.png"
DATA = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
HASH = sha256(DATA).hexdigest()


@pytest.fixture
def fixture(tmp_path):
    roots = {name: tmp_path / name for name in ("attachments", "tradeNote")}
    for folder in roots.values():
        folder.mkdir()
    obj = cm.Media(HASH, len(DATA), "image/png", "file1", "month1",
                   "20261030_" + HASH[:20] + ".png", "2026-10-31T12:00:00.000Z", md5(DATA).hexdigest())
    catalog = cm.Catalog({A: obj, Q: obj}, (), {}, {Q: 1}, {A: "11,1"})
    return cm.Reader(catalog, roots, tmp_path / "state", fetch=None)


def put(p, data=DATA):
    p.parent.mkdir(exist_ok=True, parents=True)
    p.write_bytes(data)
    return p


def test_offline_priority_and_no_implicit_download(fixture):
    r = fixture
    with pytest.raises(cm.Unavailable):
        r.read(A)
    assert not r.state.exists()
    r.fetch = lambda o: pytest.fail("本地有文件时禁止联网")
    put(r.path(Q))
    assert r.read(A).source == "alias"
    assert r.read(Q).source == "local"
    put(r.path(A))
    assert r.read(A).source == "local"
    assert not r.state.exists()


def test_download_is_deduplicated_across_aliases_and_restarts(fixture):
    r = fixture
    calls = []

    def remote(item):
        calls.append(item.sha256)
        time.sleep(0.04)
        return DATA

    r.fetch = remote
    with ThreadPoolExecutor(max_workers=6) as pool:
        got = list(pool.map(r.read, [A, Q] * 3))
    assert calls == [HASH]
    assert [x.source for x in got].count("drive") == 1
    assert all(x.data == DATA for x in got)
    assert not r.path(A).exists() and not r.path(Q).exists()
    assert cm.Reader(r.catalog, r.roots, r.state).read(Q).source == "cache"
    assert r.cached(r.catalog.files[A]).stat().st_mode & 0o777 == 0o600
    assert r.state.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("payload", [b"", DATA[:20], DATA[:-1] + b"x", DATA + b"!"])
def test_corrupt_download_leaves_no_object(fixture, payload):
    r = fixture
    r.fetch = lambda o: payload
    with pytest.raises(cm.IntegrityError):
        r.read(A)
    assert not r.cached(r.catalog.files[A]).exists()
    assert not list(r.state.rglob("*.part"))


@pytest.mark.parametrize("where", ["local", "alias", "cache"])
def test_corrupt_copy_never_overwritten(fixture, where):
    r = fixture
    r.fetch = lambda o: pytest.fail("不可用新内容掩盖冲突")
    p = {"local": r.path(A), "alias": r.path(Q), "cache": r.cached(r.catalog.files[A])}[where]
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    put(p, b"other")
    with pytest.raises(cm.IntegrityError):
        r.read(A)
    assert p.read_bytes() == b"other"


def test_unregistered_and_symbolic_paths_fail_closed(fixture, tmp_path):
    r = fixture
    r.fetch = lambda o: pytest.fail("未知路径不得下载")
    for key in ["attachments/foo", "file1", Q + "/..", A.replace("示例", "../示例")]:
        with pytest.raises(KeyError):
            r.read(key)
    path = r.path(A)
    path.parent.mkdir()
    outside = put(tmp_path / "outside")
    path.symlink_to(outside)
    with pytest.raises(cm.IntegrityError):
        r.read(A)
    path.unlink()
    os.link(outside, path)
    with pytest.raises(cm.IntegrityError):
        r.read(A)


def test_connector_import_requires_exact_object(fixture):
    r = fixture
    with pytest.raises(KeyError):
        r.receive("a" * 64, DATA)
    with pytest.raises(cm.IntegrityError):
        r.receive(HASH, b"wrong")
    assert r.receive(HASH, DATA).data == DATA
    assert r.receive(HASH, DATA).source == "cache"
    assert r.read(A).source == "cache"
    assert not r.path(A).exists()


def receipt(path, rows):
    path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0], delimiter="\t")
        w.writeheader()
        w.writerows(rows)
    path.chmod(0o600)


def seal(directory, paths):
    p = directory / "SHA256SUMS"
    p.write_text("".join(f"{sha256(q.read_bytes()).hexdigest()}  {q.relative_to(directory)}\n" for q in paths))
    p.chmod(0o600)
    return sha256(p.read_bytes()).hexdigest()


def example(archive, obj, *, change=None, rel=None):
    batch = archive / "batch-20261213"
    day = archive / DAY
    archive.mkdir(mode=0o700)
    folders = []
    parent = "root1"
    for name, id_ in [("交易研究资料", "base1"), ("课程与老师附件", "topic1"), ("原件", "files1"),
                      ("2026-10", obj.parent)]:
        folders.append(dict(name=name, id=id_, parent=parent, owner="true", shared="false"))
        parent = id_
    data = dict(day=DAY, name=obj.name, id=obj.file_id, mime=obj.mime, sha256=obj.sha256, md5=obj.md5,
                size=obj.size, parent=obj.parent, modified=obj.modified, owner="true", shared="false",
                roundtrip="verified")
    data.update(change or {})
    receipt(batch / "folders.tsv", folders)
    receipt(batch / "recheck.tsv", [data])
    receipt(batch / "qq-evidence.tsv", [dict(day=DAY, manifest_sha256="b"*64, receipt_sha256="c"*64,
                                             media_paths=1, receipt_period=DAY)])
    receipt(day / "paths.tsv", [dict(sha256=obj.sha256, size=obj.size, source=k.split("/")[0],
                                     relative=rel or k.split("/", 1)[1], links="11,1" if k == A else "",
                                     qq_refs=1 if k == Q else 0) for k in (A, Q)])
    seal(batch, sorted(batch.glob("*.tsv")))
    seal(day, [day / "paths.tsv"])
    return seal(archive, [batch/"SHA256SUMS", day/"SHA256SUMS"])


def test_registration_and_digest_chain(tmp_path, fixture):
    r = fixture
    ar = tmp_path / "records"
    pin = example(ar, r.catalog.files[A])
    assert cm.load_catalog(ar, pin).files == r.catalog.files
    cm.pin_catalog(r.state, pin)
    assert cm.registered(ar, r.state).files == r.catalog.files
    cm.pin_catalog(r.state, pin)
    with pytest.raises(cm.IntegrityError):
        cm.pin_catalog(r.state, "a"*64)
    data = ar / DAY / "paths.tsv"
    data.write_bytes(data.read_bytes()+b"\n")
    with pytest.raises(cm.IntegrityError):
        cm.registered(ar, r.state)
    seal(ar / DAY, [data])
    with pytest.raises(cm.IntegrityError):
        cm.registered(ar, r.state)


@pytest.mark.parametrize("fields", [{"shared":"true"}, {"owner":"false"}, {"size":-1},
    {"mime":"text/html"}, {"id":"../any"}, {"parent":"other"}, {"roundtrip":"pending"},
    {"name":"pretend.png"}, {"sha256":"g"*64}, {"md5":"x"}])
def test_manifest_rejects_unapproved_entries(tmp_path, fixture, fields):
    ar = tmp_path / "receipts"
    pin = example(ar, fixture.catalog.files[A], change=fields)
    with pytest.raises(cm.IntegrityError):
        cm.load_catalog(ar, pin)


@pytest.mark.parametrize("rel", ["/a.png", "../a.png", DAY+"/../a.png", DAY+"/./a.png",
                                  DAY+"/a\\b.png", "2026-10-26/not-that-day.png"])
def test_invalid_mapping_rejected(tmp_path, fixture, rel):
    ar = tmp_path / "receipts"
    pin = example(ar, fixture.catalog.files[A], rel=rel)
    with pytest.raises(cm.IntegrityError):
        cm.load_catalog(ar, pin)


class HttpReply:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def json(self):
        return self.payload

    def iter_content(self, size):
        yield self.payload[:10]
        yield self.payload[10:]


class HttpSession:
    def __init__(self, f, item):
        self.requests = []
        self.files = {fid: dict(id=fid, mimeType="application/vnd.google-apps.folder",
                      parents=[parent], name=name) for name, fid, parent in f}
        self.files[item.file_id] = dict(id=item.file_id, parents=[item.parent], name=item.name,
            mimeType=item.mime, modifiedTime=item.modified, size=str(item.size), md5Checksum=item.md5,
            sha256Checksum=item.sha256, capabilities={"canDownload": True}, version="7")
        for f in self.files.values():
            f.update(permissions=[dict(type="user", role="owner")], ownedByMe=True, trashed=False, shared=False)
        self.received = False
        self.token_status = self.media_status = 200
        self.change = {}
        self.data = DATA
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def post(self, url, **kwargs):
        assert url == "https://oauth2.googleapis.com/token"
        assert not kwargs["allow_redirects"] and not self.trust_env
        assert kwargs["data"]["refresh_token"] == "mock-only"
        return HttpReply(dict(access_token="fake", token_type="Bearer"), self.token_status)

    def get(self, url, **kw):
        assert not kw["allow_redirects"] and kw["timeout"]
        assert self.headers["Authorization"] == "Bearer fake"
        fid = url.split("/")[-1]
        assert url == "https://www.googleapis.com/drive/v3/files/" + fid
        self.requests.append(fid)
        if kw["params"].get("alt") == "media":
            self.received = True
            self.files[fid].update(self.change)
            return HttpReply(self.data, self.media_status)
        return HttpReply(self.files[fid].copy())


@pytest.fixture
def google(tmp_path, fixture, monkeypatch):
    item = fixture.catalog.files[A]
    folder = (("交易研究资料","top","root"),("课程与老师附件","course","top"),
              ("原件","objects","course"),("2026-10","month1","objects"))
    mock = HttpSession(folder, item)
    cred = tmp_path / "private"
    cred.write_text('{"type":"authorized_user","client_id":"local","client_secret":"not-real",'
                    '"refresh_token":"mock-only","token_uri":"https://untrusted.invalid"}')
    cred.chmod(0o600)
    monkeypatch.setenv(drive.SETTING, str(cred))
    monkeypatch.setattr(drive.requests, "Session", lambda: mock)
    return item, mock, drive.configured(folder), cred


def test_http_fetch_private_and_rechecked(google):
    item, mock, reader, _ = google
    assert reader(item) == DATA
    assert mock.received and mock.requests.count("file1") == 3
    assert all(mock.requests.count(i) == 2 for i in ("top", "course", "objects", "month1"))


@pytest.mark.parametrize("attr,val", [
    ("shared",True), ("ownedByMe",False), ("trashed",True), ("shortcutDetails",{"id":"x"}),
    ("permissions",[]), ("driveId","shared"), ("mimeType","application/json"), ("id","another"),
    ("md5Checksum","old"), ("sha256Checksum","new"), ("parents",["wrong"]),
    ("name","new"), ("size","12"), ("version",None), ("capabilities",{"canDownload":False}),
])
def test_no_transfer_if_metadata_unsafe(google, attr, val):
    item, mock, reader, _ = google
    mock.files["file1"][attr] = val
    with pytest.raises(cm.IntegrityError):
        reader(item)
    assert not mock.received


def test_owner_folder_shared_no_download(google):
    item, mock, reader, _ = google
    mock.files["top"]["shared"] = True
    with pytest.raises(cm.IntegrityError):
        reader(item)
    assert not mock.received


@pytest.mark.parametrize("key", ["version", "modifiedTime","parents","shared"])
def test_changed_after_download_never_cached(google, fixture, key):
    item, mock, reader, _ = google
    mock.change = {key:"changed"}
    fixture.fetch = reader
    with pytest.raises(cm.IntegrityError):
        fixture.read(A)
    assert not fixture.cached(item).exists()


@pytest.mark.parametrize("attr,code", [("media_status",302),("media_status",503),
                                       ("token_status",400),("token_status",401)])
def test_oauth_and_fetch_errors_conceal_details(google, attr, code):
    item, mock, reader, _ = google
    setattr(mock, attr, code)
    with pytest.raises(cm.Unavailable) as exc:
        reader(item)
    assert "mock-only" not in str(exc.value)


def test_no_ambient_login_or_insecure_credential_file(monkeypatch, google):
    item, mock, reader, path = google
    path.chmod(0o644)
    with pytest.raises(cm.IntegrityError):
        reader(item)
    assert mock.requests == []
    monkeypatch.delenv(drive.SETTING)
    assert drive.configured(()) is None


def site(r, factory=None, host="127.0.0.1", base_url="http://localhost:8000"):
    app = FastAPI()
    app.mount("/attachments", CourseAttachments(directory=r.roots["attachments"],
                                                reader_factory=factory or (lambda: r)))
    return TestClient(app, base_url=base_url, client=(host, 12345))


def test_native_reads_without_manifest_or_credentials(fixture):
    put(fixture.path(A), b"\xff\xd8\xff" + bytes(range(60)))
    put(fixture.roots["attachments"] / "other.docx", b"word")
    with site(fixture, lambda: pytest.fail("本地命中不能读取清单或联网")) as t:
        assert t.get("/"+A).headers["content-type"] == "image/jpeg"
        assert t.get("/attachments/other.docx").content == b"word"
        assert t.head("/"+A).headers["content-length"] == "63"
        assert t.get("/"+A, headers={"Range": "bytes=0-1"}).status_code == 206
        assert t.post("/"+A).status_code == 405


def test_private_serving_contract(fixture):
    with site(fixture) as t:
        res = t.get("/"+A)
        assert res.status_code == 503 and res.json()["code"] == "archive_unavailable"
        assert str(fixture.state).encode() not in res.content
        assert t.get("/attachments/file1").status_code == 404
        assert t.get("/attachments/"+HASH).status_code == 404
        assert t.get("/attachments/%2e%2e/"+A).status_code == 404
        fixture.fetch = lambda item: DATA
        good = t.get("/"+A)
        assert good.status_code == 200 and good.content == DATA
        assert good.headers["content-type"] == "image/png"
        assert good.headers["cache-control"] == "private, no-store"
        assert t.head("/"+A).content == b""
        assert int(t.head("/"+A).headers["Content-Length"]) == len(DATA)
        fixture.fetch = None
        for spec, expected in [("0-10", DATA[:11]),("7-", DATA[7:]),("-32", DATA[-32:])]:
            resp = t.get("/"+A, headers={"Range":"bytes="+spec})
            assert resp.status_code == 206 and resp.content == expected
        assert t.get("/"+A, headers={"Range":"bytes=9000-"}).status_code == 416
        assert t.get("/"+A, headers={"If-None-Match":good.headers["ETag"]}).status_code == 304
        assert t.get("/"+A, headers={"Range":"bytes=2-","If-Range":"old"}).status_code == 200
        assert not fixture.path(A).exists()


@pytest.mark.parametrize("host,base,headers", [
    ("192.0.2.7","http://localhost:8000",{}),
    ("127.0.0.1","http://invalid.example",{}),
    ("127.0.0.1","http://localhost:8000",{"Origin":"https://invalid.example"}),
    ("127.0.0.1","http://localhost:8000",{"Sec-Fetch-Site":"cross-site"}),
    ("127.0.0.1","http://localhost:8000",{"Sec-Fetch-Site":"same-site"}),
    ("127.0.0.1","http://localhost:8000",{"Referer":"http://localhost:3000/widget"}),
    ("127.0.0.1","http://localhost:8000",{"Sec-Fetch-Site":"same-site","Origin":"http://localhost:9999"}),
])
def test_foreign_requests_never_start_fallback(fixture, host, base, headers):
    with site(fixture, lambda:pytest.fail("来源不允许"), host, base) as t:
        assert t.get("/"+A, headers=headers).status_code==404


def test_alias_only_local_client_and_no_overlay_of_unrelated_paths(fixture):
    put(fixture.path(Q))
    fixture.fetch = lambda item:pytest.fail("不应回源")
    with site(fixture) as t:
        resp=t.get("/"+A, headers={"Origin":"http://localhost:5173","Sec-Fetch-Site":"same-origin"})
        assert resp.content == DATA
        assert t.get("/attachments/another.png").status_code==404
        put(fixture.path(Q),b"wrong")
        assert t.get("/"+A).status_code==409
        assert not fixture.state.exists()


def test_cli_status_and_local_read_do_not_access_cloud(tmp_path, fixture, monkeypatch, capsys):
    ar = tmp_path / "records"
    pin = example(ar, fixture.catalog.files[A])
    monkeypatch.setattr(cm,"ARCHIVE",ar)
    monkeypatch.setattr(cm,"STATE",fixture.state)
    monkeypatch.setattr(cm,"ROOTS",fixture.roots)
    by = ["--input-by","USER"]
    assert cli.main(["status",*by])==0
    assert json.loads(capsys.readouterr().out)["status"]=="not_registered"
    assert not fixture.state.exists()
    cm.pin_catalog(fixture.state,pin)
    put(fixture.path(Q))
    monkeypatch.setattr(drive,"configured",lambda f: lambda o:pytest.fail("无意外联网"))
    assert cli.main(["status",*by])==0
    res=json.loads(capsys.readouterr().out)
    assert res["paths"]==2 and res["sources"]=={"alias":1,"local":1}
    assert cli.main(["read","--source","attachments","--relative",A.split("/",1)[1],*by])==0
    assert json.loads(capsys.readouterr().out)["source"]=="alias"
    assert cli.main(["read","--source","attachments","--relative","../private",*by])==4
    assert "private" not in capsys.readouterr().out


@pytest.mark.parametrize("layout", ["relative", "absolute", "broken", "foreign", "count"])
def test_restore_keeps_historical_root_but_requires_exact_evidence(tmp_path, fixture, layout):
    from tools.course_media_archive import qa
    root=tmp_path/"replay"
    original=tmp_path/"original"
    day=root/DAY
    rel=Q.split("/",2)[-1]
    img=put(day/rel)
    raw = str(original / DAY / rel) if layout == "absolute" else rel
    if layout == "foreign":
        raw = str(tmp_path / "other" / DAY / rel)
    if layout == "broken":
        put(day / "QQ补存_损坏.json", b"{")
    put(day/"QQ归档_1.json", json.dumps({"run_date":DAY,"saved":[
        dict(source="沈淳",original_date=DAY,filename=rel,path=raw,
             bytes=len(DATA),sha256=HASH)]}).encode())
    manifest=seal(day,sorted(day.iterdir()))
    work=tmp_path/"work"
    proof=put(work/f"qq-archive-{DAY}/independent/final-readback.json",json.dumps({
            "final_pass":True,"dates":{DAY:{"manifest_sha256":manifest}},
            "accepted_media":[{"path":str(original/DAY/rel),"sha256":HASH}]
    }).encode())
    evidence={DAY:dict(day=DAY,receipt_period=DAY,media_paths="1",manifest_sha256=manifest,
                       receipt_sha256=sha256(proof.read_bytes()).hexdigest())}
    catalog=replace(fixture.catalog,evidence=evidence)
    if layout == "count":
        catalog = replace(catalog, qq_counts={Q: 2})
    if layout in {"broken", "foreign", "count"}:
        with pytest.raises(cm.IntegrityError):
            cli.verify_copy(root, catalog, original, work)
        return
    result=cli.verify_copy(root,catalog,original,work)
    assert result["status"]=="verified_copy" and result["matched_rows"]==1 and result["remapped_rows"]==1
    assert not original.exists() and not (root/"QQ归档索引").exists()
    old=proof.read_bytes()
    proof.write_bytes(old+b"\n")
    with pytest.raises(cm.IntegrityError):
        cli.verify_copy(root,catalog,original,work)
    proof.write_bytes(old)
    img.write_bytes(b"different")
    with pytest.raises(qa.ArchiveError):
        cli.verify_copy(root,catalog,original,work)
    seal(day,[p for p in sorted(day.iterdir()) if p.name!="SHA256SUMS"])
    with pytest.raises(cm.IntegrityError):
        cli.verify_copy(root,catalog,original,work)


def test_crash_at_atomic_directory_move_does_not_damage_published_object(fixture, monkeypatch):
    r = fixture
    move = os.rename

    def interrupted(src, dst):
        move(src, dst)
        raise InterruptedError

    monkeypatch.setattr(os, "rename", interrupted)
    with pytest.raises(InterruptedError):
        r.receive(HASH,DATA)
    assert r.read(A).data == DATA
    assert r.cached(r.catalog.files[A]).stat().st_nlink == 1


def test_cache_preexisting_other_object_untouched(fixture):
    r = fixture
    target = r.cached(r.catalog.files[A])
    target.parent.mkdir(parents=True,mode=0o700)
    sentinel = put(target.parent/"unrelated",b"keep")
    with pytest.raises(cm.IntegrityError):
        r.receive(HASH, DATA)
    assert sentinel.read_bytes()==b"keep" and not target.exists()


def test_register_redacts_db_failures(monkeypatch, capsys):
    def unavailable(pin):
        raise sqlite3.OperationalError("private-db-location")

    monkeypatch.setattr(cli, "register", unavailable)
    assert cli.main(["register","--snapshot-sha256",HASH,"--input-by","USER"]) == 2
    out = capsys.readouterr()
    assert not out.err and json.loads(out.out)["status"]=="blocked" and "private-db" not in out.out


def test_private_snapshot_integration_and_rollback_switch(tmp_path, fixture, monkeypatch):
    state, ar = fixture.state, tmp_path / "sealed"
    pin = example(ar, fixture.catalog.files[A])
    cm.pin_catalog(state, pin)
    monkeypatch.setattr(cm, "ARCHIVE", ar)
    monkeypatch.setattr(cm, "ROOTS", fixture.roots)
    monkeypatch.setattr(cm, "STATE", state)
    monkeypatch.delenv(drive.SETTING, raising=False)
    monkeypatch.delenv("COURSE_MEDIA_DISABLE_FALLBACK", raising=False)
    from api.course_attachments import reader

    prior = set(state.rglob("*"))
    with site(fixture, reader) as t:
        assert t.get("/" + A).status_code == 503
        assert set(state.rglob("*")) == prior
        put(fixture.path(Q))
        assert t.get("/" + A).content == DATA
        monkeypatch.setenv("COURSE_MEDIA_DISABLE_FALLBACK", "1")
        assert t.get("/" + A).status_code == 404
        put(fixture.path(A))
        assert t.get("/" + A).content == DATA


def test_recheck_local_change_during_download(fixture):
    def remote(_):
        put(fixture.path(A), b"updated")
        return DATA

    fixture.fetch = remote
    with pytest.raises(cm.IntegrityError):
        fixture.read(A)
    assert fixture.path(A).read_bytes() == b"updated"
    assert not fixture.cached(fixture.catalog.files[A]).exists()


def test_timeout_or_revoke_does_not_publish(fixture):
    def remote(_):
        raise cm.Unavailable("测试断网")

    fixture.fetch = remote
    with pytest.raises(cm.Unavailable):
        fixture.read(Q)
    assert not fixture.cached(fixture.catalog.files[A]).exists()
    fixture.fetch = lambda o: DATA
    assert fixture.read(Q).source == "drive"
    assert fixture.read(A).source == "cache"


def test_reader_forbids_linked_cache_directory(tmp_path, fixture):
    fixture.state.mkdir(mode=0o700)
    other = tmp_path / "outside"
    other.mkdir(mode=0o700)
    fixture.cached(fixture.catalog.files[A]).parent.symlink_to(other, target_is_directory=True)
    with pytest.raises(cm.IntegrityError):
        fixture.receive(HASH, DATA)
    assert not list(other.iterdir())


def test_register_requires_all_originals_and_links(tmp_path, fixture, monkeypatch):
    ar = tmp_path / "sealed"
    pin = example(ar, fixture.catalog.files[A])
    monkeypatch.setattr(cm, "ARCHIVE", ar)
    monkeypatch.setattr(cm, "ROOTS", fixture.roots)
    monkeypatch.setattr(cm, "STATE", fixture.state)
    monkeypatch.setattr(cli.archive, "bindings", lambda db: {})
    put(fixture.path(Q))
    with pytest.raises(cm.IntegrityError):
        cli.register(pin)
    put(fixture.path(A))
    with pytest.raises(cm.IntegrityError):
        cli.register(pin)
    assert not fixture.state.exists()


def test_cache_hit_requires_no_lock_or_authentication(fixture, monkeypatch):
    fixture.receive(HASH, DATA)
    monkeypatch.setattr(cm, "_lock", lambda *_: pytest.fail("离线读取无须写锁文件"))
    fixture.fetch = lambda item: pytest.fail("不应再次下载")
    assert fixture.read(A).source == "cache"
    assert fixture.read(Q).data == DATA
