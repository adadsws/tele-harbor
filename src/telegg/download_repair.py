"""只读盘点下载遗漏；明确执行时仅发布完整、逐件验收的暂存编组。"""

import json
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

from .content_archive import content_payload
from .content_types import DOWNLOADABLE, METADATA_ONLY, validate_types
from .errors import LocalDataError
from .extra_files import inventory, SEGMENT_NAME, classify_partials, loose_storage_files, storage_groups
from .failure_notes import validate_failure_notes
from .layout import destination, grouped, group_folder
from .local_validation import _check_content, _check_manifest
from .media_index import existing_media_index, media_version
from .publication import digest, merge_staged_group
from .reply_groups import linked_group_names, parent_for, _record_moved_paths
from .resumable import verified_completed_file
from .scan_record import ScanRecord
from .verification_manifest import read_snapshot


def unique_root(base, peer):
    roots = [p for p in base.iterdir() if p.name.endswith(f' [{peer}]')] if base.is_dir() else []
    if len(roots) > 1:
        raise LocalDataError(f'群 {peer} 存在多个同 ID 目录，未选择或移动')
    return roots[0] if roots else None


def existing_inventory(roots):
    return inventory([root for root in roots if root.exists()])


def inspect_partials(paths, peer):
    """只读分片身份头；不把保留的提交日志算成未完成下载。"""
    files, stamps = existing_inventory([paths['partials'] / peer])
    classified = classify_partials(files, peer)
    return dict(files=len(files), bytes=sum(stamp[0] for stamp in stamps.values()),
        payloads=[dict(path=str(row.path), size=stamps[row.path][0], identity_valid=row.role == 'partial')
                  for row in classified if row.path.suffix == '.part'],
        invalid_headers_or_unknown_files=[str(row.path) for row in classified if row.role != 'partial'],
        payload_bytes_checked=False)


def reconcile_paths(paths, record, roots, index, file_set, *, exact=False):
    """只修复唯一、可证明身份的失效引用；快速复用未变化的快照，exact 重读字节。"""
    events, rows = [], []
    parts = {part[0]: part for item in record.ordered_messages() for part in item.parts}
    for mid, result in record.results.items():
        if result['status'] not in {'downloaded', 'skipped', 'relocated'}:
            continue
        old = Path(result.get('detail', ''))
        if old in file_set:
            continue
        candidates = index.get(mid, [])
        row = dict(mid=mid, kind='media', outcome='unresolved')
        rows.append(row)
        if len(candidates) != 1 or candidates[0].name != old.name:
            row['reason'] = 'missing_or_ambiguous_media'
            continue
        file = candidates[0]
        try:
            snapshot = read_snapshot(paths['partials'] / record.path.stem / f'{mid}.verified.jsonl', strict=True, required=True)
            stat = file.stat()
            identity = snapshot['identity']
            found = record.media.get(mid)
            if (str(identity.get('mid')) != mid or str(identity.get('peer')) != record.path.stem
                    or not found or snapshot['size'] != stat.st_size
                    or (found.expected_size and stat.st_size != found.expected_size)
                    or Path(snapshot['path']).name != file.name):
                raise LocalDataError('媒体身份、文件名或大小与完成快照不符')
            unchanged = all(snapshot.get(k) == v for k, v in dict(size=stat.st_size,
                mtime_ns=stat.st_mtime_ns, dev=stat.st_dev, ino=stat.st_ino).items())
            if exact or not unchanged:
                version = media_version(file)
                key = mid if not version else f'{mid}.v{version}'
                journal = paths['partials'] / record.path.stem / f'{key}.jsonl'
                if version == 1 and not journal.exists():
                    journal = paths['partials'] / record.path.stem / f'{mid}.jsonl'
                _, sha = verified_completed_file(file, journal, peer=record.path.stem, mid=mid)
                if sha != snapshot['sha256']:
                    raise LocalDataError('媒体 SHA-256 与完成快照不符')
                proof = 'chunks_and_sha256_reread'
            else:
                proof = 'unchanged_file_identity_snapshot'
            events.append({**result, 'detail': str(file)})
            row.update(outcome='repairable', proof=proof, bytes=stat.st_size)
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            row.update(reason='verification_failed', error_type=type(error).__name__)
    by_name = {}
    for file in file_set:
        if file.suffix.lower() == '.txt' and any(file.is_relative_to(root) for root in roots):
            by_name.setdefault(file.name, []).append(file)
    for mid, value in record.content_files.items():
        old = Path(value)
        if old.is_file():
            continue
        candidates = by_name.get(old.name, [])
        row = dict(mid=mid, kind='content', outcome='unresolved')
        rows.append(row)
        if len(candidates) == 1 and mid in parts and candidates[0].read_bytes() == parts[mid][1].encode('utf-8'):
            events.append(dict(kind='content_file', mid=mid, path=str(candidates[0])))
            row.update(outcome='repairable', proof='text_matches_scan')
        else:
            row['reason'] = 'missing_ambiguous_or_changed_content'
    return events, rows


def verify_batch(paths, record, batch, pending, target, index):
    """移动前独立重读提交分片，并与完成快照、消息内容和布局共同核对。"""
    from .browser import saved_media_identity, media_file_position
    partials = paths['partials'] / record.path.stem
    allowed = {pending / '段内清单.json'}
    for segment in (pending, target):
        if segment.is_dir() and (segment / '段内清单.json').exists():
            _check_manifest(segment, batch)
            # 旧版本清单由发布层按原名称保留。
            allowed.update(segment.glob('段内清单.v[0-9]*.json'))
    if not any((segment / '段内清单.json').is_file() for segment in (pending, target)):
        raise LocalDataError('暂存与成品均缺少段内清单')
    checks = []
    for item in batch:
        validate_types(item.parts, item.content_types)
        context = record.standalone_contexts.get(item.mid)
        folders = {destination(segment.parent, batch[0], batch, item, standalone=context)
                   for segment in (pending, target)}
        for part in item.parts:
            content_payload(item, part)
            content = Path(record.content_files[part[0]])
            roots = (pending, target, paths['scan_records'].parent / 'messages')
            if not any(content.resolve().is_relative_to(root.resolve()) for root in roots):
                raise LocalDataError('消息内容路径超出本编组或消息状态目录')
            if any(path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())
                   for path in (content, *content.parents)):
                raise LocalDataError('消息内容路径包含链接或目录联接')
            _check_content(record, item, part, folders)
            allowed.add(content)
        for mid, kind in item.content_types:
            if kind not in DOWNLOADABLE:
                continue
            media = index[mid][0]
            found = record.media.get(mid)
            if not found or media.parent not in folders or media_file_position(media, mid) != found.index:
                raise LocalDataError(f'媒体 m{mid} 的位置或扫描身份不符')
            if Path(record.results[mid].get('detail', '')) != media:
                raise LocalDataError(f'媒体 m{mid} 的结果路径与实物不符，未猜测修正')
            version = media_version(media)
            key = mid if not version else f'{mid}.v{version}'
            journal = partials / f'{key}.jsonl'
            if version == 1 and not journal.exists():
                journal = partials / f'{mid}.jsonl'
            header = saved_media_identity(partials, mid, version)
            size, sha = verified_completed_file(media, journal, peer=record.path.stem, mid=mid)
            snapshot = read_snapshot(partials / f'{mid}.verified.jsonl', strict=True, required=True)
            if (not header or snapshot['identity'] != header['identity'] or snapshot['size'] != size
                    or snapshot['sha256'] != sha or (found.expected_size and found.expected_size != size)):
                raise LocalDataError(f'媒体 m{mid} 的提交分片、大小与完成快照不符')
            allowed.add(media)
            checks.append((media, sha))
    files, _ = inventory([pending])
    # 未登记的文件不能随完整编组顺带成为成品；需要先用检查模式核对。
    if set(files) - allowed:
        raise LocalDataError('暂存编组含未验收的额外文件或异常说明，请先检查缺失和额外文件')
    return checks


def preflight_linked_components(paths, record, pending_root, final_root, index, links, batches):
    """关联链先整体验收；后段损坏时禁止先发布前段。这里只读，不改记录或文件。"""
    from .browser import staged_batch_complete, pending_reply_target
    results = {}
    for name in sorted(set(links.values())):
        if not (pending_root / name).is_dir():
            continue
        members = [(position, anchor, batch) for position, (anchor, batch) in enumerate(batches)
                   if links.get(anchor.mid) == name]
        result = {}
        results[name] = result
        if any(position == 0 for position, _, _ in members) and not record.history_complete:
            result['reason'] = 'older_boundary_unconfirmed'
        elif any(not staged_batch_complete(batch, record, index) for _, _, batch in members):
            result['reason'] = 'messages_files_or_content_incomplete'
        elif any(pending_reply_target(batch, record, index, final_root) for _, _, batch in members):
            result['reason'] = 'reply_component_incomplete'
        else:
            try:
                _, before = existing_inventory([pending_root / name, final_root / name])
                scan_hash = digest(record.path)
                for _, anchor, batch in members:
                    pending = pending_root / name / group_folder(anchor)
                    target = final_root / name / group_folder(anchor)
                    verify_batch(paths, record, batch, pending, target, index)
                if (existing_inventory([pending_root / name, final_root / name])[1] != before
                        or digest(record.path) != scan_hash):
                    raise LocalDataError('关联分量验收期间文件或扫描记录变化')
            except (OSError, RuntimeError, ValueError, KeyError) as error:
                result.update(reason='linked_component_verification_failed',
                              error_type=type(error).__name__, detail=str(error))
    return results


def inspect_record(record, file_set):
    types = Counter(value.get('content_type', 'unclassified') for value in record.source_messages.values())
    unsupported = []
    for item in record.ordered_messages():
        for part in item.parts:
            try:
                validate_types((part,), tuple(row for row in item.content_types if row[0] == part[0]))
                if item.content_types:
                    content_payload(item, part)
            except (RuntimeError, ValueError, KeyError):
                unsupported.append({'mid': part[0], 'type': dict(item.content_types).get(part[0], 'unclassified')})
    missing = []
    for mid, result in record.results.items():
        if result['status'] in {'downloaded', 'skipped', 'relocated'}:
            value = result.get('detail', '')
            if not value or Path(value) not in file_set:
                missing.append({'mid': mid, 'kind': 'media', 'path': value})
    for mid, value in record.content_files.items():
        # 中央消息 JSON 不在下载目录树中，单独检查；不输出正文。
        path = Path(value)
        if path not in file_set and not path.is_file():
            missing.append({'mid': mid, 'kind': 'content', 'path': value})
    return dict(peer=record.path.stem, sources=len(record.source_messages), types=dict(types),
                history_complete=record.history_complete,
                without_result=sorted(record.source_messages.keys() - record.results.keys(), key=int),
                failed=[mid for mid, row in record.results.items() if row['status'] == 'failed'],
                unsupported=unsupported, missing_completed_paths=missing)


def repair_downloads(paths, peers=None, *, apply=False, exact=False):
    """检查全部实际暂存目录；不因最新消息限额跳过已有待发布编组。"""
    from .browser import (staged_batch_complete, pending_reply_target,
                          ensure_publish_association, archive_empty_relocated_folders)
    selected = set(peers) if peers else ({f.stem for f in paths['scan_records'].glob('*.jsonl')} |
        storage_groups(paths['output'], paths['staging'], paths['partials']))
    report_dir = paths['test_artifacts'] / 'download-repair' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    report_dir.mkdir(parents=True)
    report = dict(applied=apply, exact=exact, groups=[], staged=[], errors=[],
        support=dict(files=sorted(DOWNLOADABLE), metadata=sorted(METADATA_ONLY),
            incomplete=['game', 'invoice', 'story', 'link_preview_with_embedded_media', 'unknown_media_constructor']))
    try:
        files, stamps = inventory([root for root in (paths['output'], paths['staging']) if root.exists()])
        file_set = set(files)
        report['inventory'] = dict(files=len(files), bytes=sum(v[0] for v in stamps.values()),
            hash_scope='ready_staged_groups_and_stale_paths_with_exact_or_changed_identity', full_media_rehash=False)
        report['loose_storage_files'] = list(map(str, loose_storage_files(paths['output'], paths['staging'], paths['partials'])))
        covered = set()
        for number, peer in enumerate(sorted(selected), 1):
            print(f'[下载修复] 核对群组 {number}/{len(selected)} 的记录、路径和分片头', flush=True)
            scan = paths['scan_records'] / f'{peer}.jsonl'
            if not scan.is_file():
                report['errors'].append(dict(peer=peer, reason='scan_record_missing'))
                continue
            record = ScanRecord(scan)
            group_report = inspect_record(record, file_set)
            group_report['partials'] = inspect_partials(paths, peer)
            report['groups'].append(group_report)
            pending_root, final_root = unique_root(paths['staging'], peer), unique_root(paths['output'], peer)
            roots = [root for root in (final_root, pending_root) if root is not None]
            if not roots:
                continue
            index = existing_media_index(roots[0], *roots[1:], known_text_media=set(record.media))
            scan_hash = digest(scan)
            events, path_rows = reconcile_paths(paths, record, roots, index, file_set, exact=exact)
            group_report['path_repairs'] = path_rows
            if events:
                targets = [Path(event.get('detail', event.get('path', ''))) for event in events]
                if (digest(scan) != scan_hash or any(path not in stamps or
                        (path.stat().st_size, path.stat().st_mtime_ns, path.stat().st_dev, path.stat().st_ino) != stamps[path]
                        for path in targets)):
                    raise LocalDataError('路径核对期间文件或扫描记录变化，未提交修复')
                if apply:
                    shutil.copy2(scan, report_dir / f'{peer}.scan-before.jsonl')
                    record.append(events)
                    group_report['path_updates_applied'] = len(events)
                else:
                    for event in events:
                        record._apply(event)  # 仅在内存模拟，以预览修复后的发布条件。
            if pending_root is None:
                continue
            final_root = final_root or paths['output'] / pending_root.name
            validate_failure_notes(pending_root)
            links = linked_group_names(record)
            batches = grouped(record.ordered_messages())
            component_checks = preflight_linked_components(paths, record, pending_root, final_root, index, links, batches)
            for position, (anchor, batch) in enumerate(batches):
                pending = parent_for(pending_root, anchor, links) / group_folder(anchor)
                if not pending.is_dir():
                    continue
                covered.add(pending)
                target = parent_for(final_root, anchor, links) / group_folder(anchor)
                row = dict(peer=peer, anchor=anchor.mid, path=str(pending), outcome='kept_staged')
                report['staged'].append(row)
                component = component_checks.get(links.get(anchor.mid), {})
                if component.get('reason'):
                    row.update(component)
                    if component.get('error_type'):
                        row['outcome'] = 'error'
                elif not position and not record.history_complete:
                    row['reason'] = 'older_boundary_unconfirmed'
                elif not staged_batch_complete(batch, record, index):
                    row['reason'] = 'messages_files_or_content_incomplete'
                elif pending_reply_target(batch, record, index, final_root):
                    row['reason'] = 'reply_component_incomplete'
                else:
                    try:
                        _, before = existing_inventory([pending, target])
                        scan_hash = digest(scan)
                        checked = verify_batch(paths, record, batch, pending, target, index)
                        if existing_inventory([pending, target])[1] != before or digest(scan) != scan_hash:
                            raise LocalDataError('验收期间文件或扫描记录变化，未移动')
                        row.update(outcome='ready', verified_media=len(checked), verified_bytes=sum(p.stat().st_size for p, _ in checked))
                        if apply:
                            backup = report_dir / f'{peer}.scan-before.jsonl'
                            if not backup.exists():
                                shutil.copy2(scan, backup)
                            target.parent.mkdir(parents=True, exist_ok=True)
                            ensure_publish_association(target, pending, record, links)
                            row['moved_files'] = merge_staged_group(pending, target, record, index, paths['output'].parent / '~archive')
                            _record_moved_paths(record, pending, target)
                            for old, expected in checked:
                                new = target / old.relative_to(pending) if old.is_relative_to(pending) else old
                                if digest(new) != expected:
                                    raise LocalDataError('发布后媒体哈希变化，保留当前位置供核对')
                            archive_empty_relocated_folders(final_root, {pending})
                            index = existing_media_index(final_root, pending_root, known_text_media=set(record.media))
                            row['outcome'] = 'published'
                    except (OSError, RuntimeError, ValueError, KeyError) as error:
                        row.update(outcome='error', error_type=type(error).__name__, reason=str(error))
            for segment in pending_root.rglob('[[]From_*]'):
                if segment.is_dir() and SEGMENT_NAME.fullmatch(segment.name) and not segment.name.endswith('关联组') and segment not in covered:
                    report['staged'].append(dict(peer=peer, path=str(segment), outcome='kept_staged', reason='segment_not_in_scan_record'))
    except (OSError, RuntimeError, ValueError) as error:
        report['errors'].append(dict(error_type=type(error).__name__, reason=str(error)))
    report['counts'] = dict(Counter(row['outcome'] for row in report['staged']))
    report_path = report_dir / 'report.json'
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report_path, report
