"""区分附件失败和消息核验问题；CMD 汇总不将处理进度当作完成率。"""
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class IssueCounts:
    attachments: int = 0
    verification: int = 0
    seen: set[str] = field(default_factory=set, repr=False)

    def add(self, mid, *, attachment):
        if mid in self.seen:
            return 0
        self.seen.add(mid)
        if attachment:
            self.attachments += 1
        else:
            self.verification += 1
        return 1


def incomplete_messages(parts, record, trusted_content_files=None):
    """快速模式沿用既有内容记录；新内容及逐文件模式仍检查实际保存路径。"""
    trusted_content_files = trusted_content_files or {}
    missing = {}
    for mid, text, _date, has_media in parts:
        source = record.source_messages.get(mid)
        if source is None:
            missing[mid] = '缺少原消息记录'
            continue
        result = record.results.get(mid, {})
        if not result and (text or has_media):
            missing[mid] = '缺少处理结果'
            continue
        if source.get('content_type') in (None, 'unclassified'):
            continue
        path = record.content_files.get(mid)
        trusted = (path and trusted_content_files.get(mid) == path and
                   result.get('status') in ('saved_content', 'no_media', 'downloaded', 'skipped', 'relocated'))
        if not trusted and (not path or not Path(path).is_file()):
            missing[mid] = '登记内容路径不存在' if path else '缺少内容路径记录'
    return missing


def summary_lines(label, messages, downloaded, existing, failures, issues, seconds):
    """各行控制在常见 CMD 宽度内，附件、消息和其他异常按各自单位显示。"""
    other = max(0, failures - issues.attachments - issues.verification)
    return (
        f'[{label}] 已处理原消息 {messages} 条 · 耗时 {seconds:.1f} 秒',
        f'  [附件] 新下载 {downloaded} · 复用 {existing} · 失败 {issues.attachments}',
        f'  [核验与运行] 消息未完成 {issues.verification} 条 · 其他异常 {other} 项',
    )
