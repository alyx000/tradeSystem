"""兼容旧的带标题简报入口。正文生成和事实校验统一走正式入口。"""
from . import final_copy, push_report
from .data import digest


def generate(result, remaining_seconds, delayed=False):
    pages, audit = final_copy.generate(result, remaining_seconds, delayed)
    if not pages:
        return pages, audit
    facts = final_copy._facts(result, delayed)
    header = f"### 断板反包 PK · {facts['日期']} · {facts['阶段']}"
    rendered = [f"{header}\n\n{page}" for page in pages]
    if any(len(page.encode()) > push_report.MAX_BODY_BYTES for page in rendered):
        return None, dict(audit, status="fallback", reason="message_too_large")
    return rendered, dict(audit, body_sha256=digest(rendered))
