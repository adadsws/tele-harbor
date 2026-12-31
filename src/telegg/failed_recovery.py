"""安装已完整验收的失败附件；完成、跳过和用户已移动的文件不参与。"""

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from .download_repair import unique_root
from .errors import LocalDataError
from .failure_notes import retire_failure_note
from .layout import destination, grouped
from .progress import date_label
from .publication import digest
from .reply_groups import linked_group_names, parent_for
from .resumable import PartialFile, verified_completed_file
from .scan_record import ScanRecord
from .verification_manifest import read_snapshot, verified_digest


def no_links(path):
    if any(p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction()) for p in (path, *path.parents)):
        raise LocalDataError('失败恢复路径包含链接或目录联接')


def source_plan(paths, row, record):
    mid = row['mid']
    if record.results.get(mid, {}).get('status') != 'failed':
        return None
    source = Path(row['path']).absolute()
    no_links(source)
    source = source.resolve()
    if not source.resolve().is_relative_to(paths['test_artifacts'].resolve()):
        raise LocalDataError('只接受本机隔离恢复产物，不读取已有完成文件')
    found = record.media.get(mid)
    if found is None:
        raise LocalDataError('失败附件缺少已登记的媒体身份')
    partials = source.parent.parent / 'partials'
    no_links(partials)
    snapshot = read_snapshot(partials / f'{mid}.verified.jsonl', strict=True, required=True)
    identity = snapshot['identity']
    if (str(identity.get('peer')) != record.path.stem or str(identity.get('mid')) != mid
            or str(identity.get('id')) != row.get('media_id') or row.get('size') != snapshot['size']
            or snapshot['sha256'] != row.get('sha256') or Path(snapshot['path']) != source
            or (found.expected_size and found.expected_size != snapshot['size'])):
        raise LocalDataError('隔离原件的身份、大小或验收摘要不符')
    journal = partials / f'{mid}.jsonl'
    no_links(journal)
    size, sha = verified_completed_file(source, journal, peer=record.path.stem, mid=mid)
    if sha != snapshot['sha256']:
        raise LocalDataError('隔离原件完整提交分片与 SHA-256 不符')
    root = unique_root(paths['staging'], record.path.stem)
    if root is None:
        raise LocalDataError('找不到失败附件所属的唯一暂存群目录')
    links = linked_group_names(record)
    matches = [(anchor, batch, item) for anchor, batch in grouped(record.ordered_messages())
               for item in batch if item.mid == found.source_mid]
    if len(matches) != 1:
        raise LocalDataError('失败附件在原扫描记录中的定位不唯一')
    anchor, batch, item = matches[0]
    stamp = next(part[2] for part in item.parts if part[0] == mid)
    prefix = f'{date_label(stamp)}-m{mid}_{found.index}_{identity["id"]}'
    if not re.match(re.escape(prefix) + r'(?:_|\.)', source.name):
        raise LocalDataError('隔离文件名与原消息日期、编号或媒体身份不符')
    folder = destination(parent_for(root, anchor, links), anchor, batch, item,
                         standalone=record.standalone_contexts.get(item.mid))
    target = folder / source.name
    no_links(target)
    if target.exists():
        raise LocalDataError('正式恢复目标已存在，不覆盖、不处理已有文件')
    own_parts = paths['partials'] / record.path.stem
    no_links(own_parts)
    payload = own_parts / f'{mid}.part'
    if payload.exists() and payload.stat().st_size:
        raise LocalDataError('已有非空未完成分片不属于本次安装范围，保留不动')
    baseline = read_snapshot(own_parts / f'{mid}.verified.jsonl', strict=True)
    if baseline and (baseline['identity'] != identity or baseline['sha256'] != sha):
        raise LocalDataError('已有其他版本的完成证据，未覆盖')
    return dict(peer=record.path.stem, mid=mid, source=str(source), target=str(target),
                partials=str(own_parts), identity=identity, size=size, sha256=sha,
                scan_sha256=digest(record.path))


def install_recovered(paths, receipt, *, apply=False, peers=None):
    """先核对具体原件及计划；仅 failed -> downloaded，其他结果和旧日志前缀保留。"""
    receipt = Path(receipt).absolute()
    no_links(receipt)
    if not receipt.resolve().is_relative_to(paths['test_artifacts'].resolve()):
        raise LocalDataError('恢复清单须位于本机测试产物根')
    data = json.loads(receipt.read_text(encoding='utf-8'))
    batch = paths['test_artifacts'] / 'failed-install' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    batch.mkdir(parents=True)
    report = dict(applied=apply, scope='failed_only', jobs=[], skipped=[], errors=[])
    for row in data['failures']:
        if row.get('outcome') != 'isolated_full_recovery_verified' or (peers and row['peer'] not in peers):
            continue
        record = ScanRecord(paths['scan_records'] / f'{row["peer"]}.jsonl')
        try:
            job = source_plan(paths, row, record)
            if job is None:
                report['skipped'].append(dict(peer=row['peer'], mid=row['mid'], reason='not_failed_protected'))
                continue
            report['jobs'].append(job)
            if not apply:
                job['outcome'] = 'ready'
                continue
            # 当前结果和扫描日志必须仍对应刚核对的失败项。
            fresh = ScanRecord(record.path)
            if digest(record.path) != job['scan_sha256'] or fresh.results[job['mid']]['status'] != 'failed':
                raise LocalDataError('扫描结果在计划后变化，未启动恢复')
            before = record.path.read_bytes()
            protected = {mid: dict(value) for mid, value in record.results.items() if mid != job['mid']}
            protected_content = dict(record.content_files)
            shutil.copy2(record.path, batch / f'{job["peer"]}-{job["mid"]}.scan-before.jsonl')
            source, target, parts = map(Path, (job['source'], job['target'], job['partials']))
            stat = source.stat()
            partial = PartialFile(parts, job['mid'], job['identity'], job['size'])
            partial.open()
            with source.open('rb') as stream:
                while partial.offset < partial.size:
                    partial.append(stream.read(min(partial.chunk_size, partial.size - partial.offset)))
            after = source.stat()
            if (after.st_size, after.st_mtime_ns, after.st_dev, after.st_ino) != (
                    stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino):
                raise LocalDataError('安装期间隔离文件变化，保留断点并停止')
            _, sha = partial.finalize(target)
            if sha != job['sha256']:
                raise LocalDataError('正式落盘文件 SHA-256 不符，未登记完成')
            verified_digest(target, job['identity'], parts / f'{job["mid"]}.verified.jsonl',
                            digest, known_digest=sha)
            retire_failure_note(target, paths['output'].parent / '~archive')
            if digest(record.path) != job['scan_sha256']:
                raise LocalDataError('恢复时扫描日志被其他进程修改，未提交结果')
            record.record_result(job['mid'], 'downloaded', detail=str(target), naming_revision=3)
            fresh = ScanRecord(record.path)
            if (not record.path.read_bytes().startswith(before)
                    or {mid: value for mid, value in fresh.results.items() if mid != job['mid']} != protected
                    or fresh.content_files != protected_content):
                raise LocalDataError('恢复后记录保护核对失败')
            job.update(outcome='installed_verified', protected_results_unchanged=True,
                       original_scan_prefix_preserved=True)
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            report['errors'].append(dict(peer=row['peer'], mid=row['mid'],
                error_type=type(error).__name__, detail=str(error)))
    path = batch / 'report.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path, report
