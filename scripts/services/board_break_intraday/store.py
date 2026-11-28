"""不可覆盖的运行批次、哈希交接与推送去重；只写独立报告目录。"""
from contextlib import contextmanager
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import uuid

from .data import EvidenceError, TZ
from . import push_report


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def lock(root, key):
    folder = Path(root) / '.locks'
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / (sha(key.encode())+'.lock')).open('a') as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def save(root, result, markdown):
    parent = Path(root) / result['mode'] / result['date'] / result['stage']
    parent.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(TZ).strftime('%Y%m%dT%H%M%S%f')+'-'+uuid.uuid4().hex[:8]
    target = parent / run_id
    tmp = Path(tempfile.mkdtemp(prefix='.pending-', dir=parent))
    try:
        report = encode(result)
        md = markdown.encode()
        manifest = dict(schema='board-break-intraday-manifest-v1', run_id=run_id,
                        date=result['date'], mode=result['mode'], stage=result['stage'],
                        files={'report.json': sha(report), 'report.md': sha(md)})
        for name, data in [('report.json', report), ('report.md', md), ('manifest.json', encode(manifest))]:
            with (tmp/name).open('xb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        os.rename(tmp, target)
        load(target/'manifest.json')
        return target/'manifest.json'
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)


def load(manifest_path):
    path = Path(manifest_path)
    try:
        manifest = json.loads(path.read_text())
        if (not isinstance(manifest,dict) or manifest['schema'] != 'board-break-intraday-manifest-v1'
                or not isinstance(manifest['files'],dict) or set(manifest['files']) != {'report.json', 'report.md'}):
            raise EvidenceError('候选批次清单格式非法')
        for name, checksum in manifest['files'].items():
            if sha((path.parent/name).read_bytes()) != checksum:
                raise EvidenceError('候选批次文件哈希不符')
        result = json.loads((path.parent/'report.json').read_text())
        if not isinstance(result,dict):
            raise EvidenceError('候选报告不是对象')
        if any(result[k] != manifest[k] for k in ('date', 'mode', 'stage')):
            raise EvidenceError('候选批次元数据不符')
        return result, sha(path.read_bytes())
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise EvidenceError('候选批次缺失或损坏') from None


def latest(root, day, mode):
    folder = Path(root) / mode / day / 'tail'
    paths = sorted(p/'manifest.json' for p in folder.glob('*') if not p.name.startswith('.') and p.is_dir())
    if not paths:
        raise EvidenceError('严格前一开放日无尾盘候选批次')
    # 只略过哈希、身份均核验过的无操作记录；损坏/失败批次仍阻断。
    for path in reversed(paths):
        result, _ = load(path)
        if (result['date'], result['mode'], result['stage']) != (day, mode, 'tail'):
            raise EvidenceError('候选批次目录身份不符')
        if result['status'] != 'skipped':
            return path
    raise EvidenceError('严格前一开放日只有跳过记录，无尾盘候选批次')


def _platform_status(platform):
    http, code = platform.get('http_status'), platform.get('errcode')
    if type(code) is int and type(http) is int:
        if http == 200 and code == 0:
            return 'sent'
        if (http == 200 or 400 <= http < 500) and code != 0:
            return 'failed'
    return 'unknown'


def deliver(root, manifest_path, input_by, pusher_factory=None, now=None):
    from pushers.dingtalk_pusher import DingTalkPusher
    import requests
    result, manifest_hash = load(manifest_path)
    clock = now or datetime.now(TZ)
    cutoff = datetime.fromisoformat(result['cutoff']).astimezone(TZ)
    if (result['mode'] != 'live' or result['status'] != 'complete'
            or result['date'] != clock.astimezone(TZ).date().isoformat()
            or not 0 <= (clock-cutoff).total_seconds() <= 600):
        raise EvidenceError('只允许同日时点后10分钟内发送完整正式报告')
    pages = push_report.messages(result)

    class ReceiptPusher(DingTalkPusher):
        def _post(self, url, payload):
            self.platform = {}
            try:
                with requests.Session() as session:
                    session.trust_env = self.trust_env
                    response = session.post(
                        url, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                        headers={'Content-Type': 'application/json; charset=utf-8'},
                        timeout=10, allow_redirects=False)
                self.platform['http_status'] = response.status_code
                body = response.json()
                if isinstance(body, dict):
                    self.platform['errcode'] = body.get('errcode')
                return _platform_status(self.platform) == 'sent'
            except Exception as exc:
                self.platform['error'] = type(exc).__name__
                return False
    key = result['date']+'-'+result['stage']
    folder = Path(root)/'delivery'
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder/(key+'.json')
    done = folder/(key+'-result.json')
    with lock(root, 'delivery-'+key):
        if marker.exists():
            # 在网络调用前落发送意图：超时/崩溃后的不确定送达不自动重发。
            return dict(status='already_attempted', receipt=str(done if done.is_file() else marker))
        pusher = pusher_factory() if pusher_factory else ReceiptPusher({})
        if not pusher.initialize():
            return dict(status='failed', reason='钉钉配置缺失')
        receipt = dict(status='attempting', input_by=input_by, at=clock.isoformat(),
                       manifest_sha256=manifest_hash, pages_total=len(pages))
        with marker.open('xb') as stream:
            stream.write(encode(receipt)); stream.flush(); os.fsync(stream.fileno())
        parts = []
        for i, page in enumerate(pages, 1):
            if not 0 <= ((now or datetime.now(TZ)) - cutoff).total_seconds() <= 600:
                parts.append(dict(page=i, status='not_sent', platform={}, reason='超出推送时窗，未发送本段'))
                break
            try:
                pusher.platform = {}
                pusher.send_markdown('断板反包 PK · '+push_report.STAGES[result['stage']], page)
                platform = pusher.platform
            except Exception as exc:
                platform = dict(error=type(exc).__name__)
            status = _platform_status(platform)
            parts.append(dict(page=i, status=status, platform=platform))
            if status != 'sent':
                break
        last = parts[-1]
        attempted = sum(part['status'] != 'not_sent' for part in parts)
        receipt.update(status=last['status'], platform=last['platform'], pages=parts,
                       pages_sent=sum(part['status'] == 'sent' for part in parts),
                       pages_attempted=attempted, pages_unattempted=len(pages)-attempted)
        if last['status'] == 'not_sent':
            receipt.update(status='failed', reason=last['reason'])
        pending = done.with_suffix('.pending')
        with pending.open('xb') as stream:
            stream.write(encode(receipt)); stream.flush(); os.fsync(stream.fileno())
        os.replace(pending, done)
        return {**receipt, 'receipt': str(done)}
