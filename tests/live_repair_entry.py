"""中性三段引用链经真实 BAT 验证暂存修复；仅在独立测试根写入。"""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from telegg.content_archive import save_group_manifest, save_message_content
from telegg.layout import Message, destination, group_folder
from telegg.local_config import load_paths, CONFIG_FILE
from telegg.progress import date_label
from telegg.reply_groups import linked_group_names, parent_for, reconcile_link_manifests
from telegg.resumable import PartialFile
from telegg.scan_record import ScanRecord, FoundMedia
from telegg.verification_manifest import verified_digest
from matrix_harness.execution import run_bat
from matrix_harness.isolation import prepare_runtime, configure, sha, write_json
from matrix_harness.validation import evidence


def build(runtime, work, profile):
    paths = configure(runtime, work, profile, '-1')
    record = ScanRecord(paths['scan_records'] / '-1.jsonl')
    items = [Message(str(mid), '', 1700000000 + 300 * mid, 1,
        parts=((str(mid), '', 1700000000 + 300 * mid, True),),
        content_types=((str(mid), 'document'),), album_id=str(7000 + mid), sender_id=str(mid),
        reply_targets=((str(mid), str(mid - 1)),) if mid > 101 else ()) for mid in range(101, 104)]
    record.record_scan(items, reached_oldest=True)
    links = linked_group_names(record)
    files = {}
    for item in items:
        segment = parent_for(paths['staging'] / 'fixture [-1]', item, links) / group_folder(item)
        file = destination(segment.parent, item, [item], item) / f'{date_label(item.timestamp)}-m{item.mid}_1_{1000+int(item.mid)}.bin'
        identity = dict(peer='-1', mid=item.mid, kind='document', id=str(1000 + int(item.mid)), dc=4, thumb='')
        part = PartialFile(paths['partials'] / '-1', item.mid, identity, 4)
        part.open(); part.append(bytes([int(item.mid)]) * 4)
        _, digest = part.finalize(file)
        verified_digest(file, identity, paths['partials'] / '-1' / f'{item.mid}.verified.jsonl',
                        lambda p: hashlib.sha256(p.read_bytes()).hexdigest(), known_digest=digest)
        record.record_discovered(item.mid, [FoundMedia(item.mid, 1, item.mid, 4)])
        record.record_result(item.mid, 'downloaded', detail=str(file), naming_revision=3)
        content = save_message_content(paths['scan_records'].parent / 'messages', item, item.parts[0])
        record.record_content_file(item.mid, content)
        save_group_manifest(segment, [item])
        files[item.mid] = file
    reconcile_link_manifests(paths['staging'] / 'fixture [-1]', record, links)
    # 已在成品的一件保持原位；另一件缺失使整个引用分量继续留暂存。
    completed = paths['output'] / files['101'].relative_to(paths['staging'])
    completed.parent.mkdir(parents=True)
    files['101'].rename(completed)
    record.record_result('101', 'downloaded', detail=str(completed), naming_revision=3)
    held = work / 'held' / files['103'].name
    held.parent.mkdir(parents=True)
    files['103'].rename(held)
    record.record_result('103', 'failed', detail='neutral missing-member fixture')
    return paths, record, files, completed, held


def reject_corrupt_component(runtime, profile, suite, mode):
    """后段同大小损坏时，前段和旧成品均须保持原位，不能部分发布。"""
    paths, record, files, completed, held = build(runtime, suite / (mode + '-corrupt'), profile)
    held.rename(files['103'])
    files['103'].write_bytes(b'evil')
    record.record_result('103', 'downloaded', detail=str(files['103']), naming_revision=3)
    before, prefix = evidence(suite / (mode + '-corrupt')), record.path.read_bytes()
    result = run_bat(runtime, suite / 'logs' / f'{mode}-corrupt.txt', '-1', mode,
        set(files), limit=None, extra_args=['--repair-downloading'])
    result.pop('_console')
    return (result['exit'] == 1 and files['102'].is_file() and completed.is_file()
            and evidence(suite / (mode + '-corrupt')) == before and record.path.read_bytes() == prefix)


def execute():
    project = Path(__file__).resolve().parents[1]
    original = load_paths()
    protected = {str(f): sha(f) for f in [CONFIG_FILE, *original['scan_records'].glob('*.jsonl')]}
    suite = original['test_artifacts'] / 'repair-entry' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    (suite / 'logs').mkdir(parents=True)
    # 维护模式不打开 Chrome；空 profile 不复制或读取真实登录资料。
    blank_profile = suite / 'empty-profile'
    blank_profile.mkdir()
    runtime, profile = prepare_runtime(project, suite, blank_profile)
    results = []
    for mode in ('fast', 'exact'):
        work = suite / mode
        paths, record, files, completed, held = build(runtime, work, profile)
        before, prefix = evidence(work), record.path.read_bytes()
        completed_stat = completed.stat()
        calls = []
        def call(label, preview=False):
            value = run_bat(runtime, suite / 'logs' / f'{mode}-{label}.txt', '-1', mode,
                set(files), limit=None, extra_args=['--repair-downloading', *(['--dry-run'] if preview else [])])
            value.pop('_console')
            calls.append(dict(phase=label, **value))
            return value
        call('preview', True)
        preview_ok = evidence(work) == before and record.path.read_bytes() == prefix
        call('incomplete')
        incomplete_ok = (completed.is_file() and files['102'].is_file() and not files['103'].exists()
                         and record.path.read_bytes() == prefix)
        held.rename(files['103'])
        record.record_result('103', 'downloaded', detail=str(files['103']), naming_revision=3)
        references = {mid: sha(completed if mid == '101' else path) for mid, path in files.items()}
        prefix = record.path.read_bytes()
        call('complete')
        after = ScanRecord(record.path)
        correct = all(Path(after.results[mid]['detail']).is_relative_to(paths['output'])
                      and sha(Path(after.results[mid]['detail'])) == digest for mid, digest in references.items())
        manifest = next((paths['output']).rglob('关联清单.json'), None)
        replies = json.loads(manifest.read_text(encoding='utf-8'))['replies'] if manifest else []
        links_ok = {(r['source_message_id'], r['target_message_id']) for r in replies} == {('102','101'),('103','102')}
        pre_rerun = evidence(work)
        call('rerun')
        stable = evidence(work) == pre_rerun
        empty = sum(p.is_dir() and not any(p.iterdir()) for k in ('output','staging') for p in paths[k].rglob('*'))
        stat = completed.stat()
        result = dict(mode=mode, fixture='synthetic_two_hop_reply_component', preview_read_only=preview_ok,
            incomplete_kept_staged=incomplete_ok, complete_files_and_hashes=correct, links_correct=links_ok,
            completed_file_identity_preserved=(stat.st_ino,stat.st_dev,stat.st_mtime_ns)==
                (completed_stat.st_ino,completed_stat.st_dev,completed_stat.st_mtime_ns),
            scan_prefix_preserved=record.path.read_bytes().startswith(prefix), rerun_idempotent=stable,
            empty_business_directories=empty, calls=calls)
        result['passed'] = all(result[k] for k in ('preview_read_only','incomplete_kept_staged',
            'complete_files_and_hashes','links_correct','completed_file_identity_preserved',
            'scan_prefix_preserved','rerun_idempotent')) and empty == 0 and all(r['exit']==0 for r in calls)
        result['corrupt_component_rejected_without_partial_publish'] = reject_corrupt_component(runtime, profile, suite, mode)
        result['passed'] = result['passed'] and result['corrupt_component_rejected_without_partial_publish']
        results.append(result)
        write_json(suite / 'results.json', results)
        print(json.dumps({k:v for k,v in result.items() if k != 'calls'}), flush=True)
    protection = all(sha(Path(file)) == digest for file, digest in protected.items())
    write_json(suite / 'source-protection.json', dict(config_and_scans_unchanged=protection, real_media_read=False))
    print(json.dumps(dict(suite=str(suite), source_protected=protection, passed=protection and all(r['passed'] for r in results))), flush=True)
    return int(not protection or not all(r['passed'] for r in results))


if __name__ == '__main__':
    raise SystemExit(execute())
