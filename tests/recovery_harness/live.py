"""真实 BAT 和媒体字节配合明确标记的故障注入，验收一次恢复与持续失败后继续。"""
import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from telegg.failure_notes import registered_notes, registry_files
from telegg.local_config import load_paths, CONFIG_FILE
from telegg.scan_record import ScanRecord
from check_all_modes_evidence import check_journal
from live_test_policy import assert_live_test_allowed
from matrix_harness.execution import run_bat
from matrix_harness.fixtures import clear_completion, hold
from matrix_harness.isolation import (configure, copy_case, protected_state, sha,
                                      sync_code, write_json)


INJECT = '''
import os
from telegg.errors import RemoteFileError
from telegg.diagnostics import detail
import telegg.browser as browser
mode = os.environ.get('TELEGG_TEST_RECOVERY_MODE')
target = os.environ.get('TELEGG_TEST_RECOVERY_MID')
original_fetch = browser.fetch_resume_part
injected = False
async def injected_fetch(page, source, offset, limit):
    global injected
    if source['mid'] == target and (mode == 'persistent' or
            (mode == 'transient' and not injected and offset >= 1048576)):
        injected = True
        detail(f'RECOVERY_INJECT mode={mode} offset={offset}')
        raise RemoteFileError(500, 'SYNTHETIC_TEST')
    return await original_fetch(page, source, offset, limit)
browser.fetch_resume_part = injected_fetch
original_recovery = browser.save_media_with_recovery
async def closed_download(scan, download, url, task, index, **kwargs):
    global injected
    if mode == 'closed-page' and not injected and task.media_mid == target:
        injected = True
        download = await scan.context.new_page()
        await browser.open_group(download, url)
        await download.close()
        detail('RECOVERY_INJECT mode=closed-page real_page_closed=true')
    return await original_recovery(scan, download, url, task, index, **kwargs)
browser.save_media_with_recovery = closed_download
'''


def execute(args):
    project = Path(__file__).resolve().parents[2]
    suite = args.suite.resolve()
    if not suite.is_relative_to((project / '~temp/live-matrix').resolve()):
        raise ValueError('suite 必须是项目内既有矩阵批次')
    if not json.loads((suite / 'baseline-result.json').read_text(encoding='utf-8'))['integrity_pass']:
        raise ValueError('真实空白下载基线没有完整性证据')
    baseline, runtime = suite / 'baseline', suite / 'runtime'
    record_path = next((baseline / 'scans').glob('*.jsonl'))
    peer = record_path.stem
    record = ScanRecord(record_path)
    reference = {mid: Path(row['detail']) for mid, row in record.results.items()
                 if row['status'] in ('downloaded', 'skipped', 'relocated')}
    if len(reference) < 2:
        raise ValueError('持续失败后继续验收需要至少两个真实附件')
    for mid in reference:
        assert_live_test_allowed(peer, mid)
    large = [mid for mid, path in reference.items() if path.stat().st_size > 1048576]
    if not large:
        raise ValueError('暂时错误恢复样本须超过一个分片')
    target = max(large, key=int)
    paths = load_paths()
    roots = {key: paths[key] for key in ('output', 'staging', 'partials', 'scan_records', 'chrome_profile')}
    roots['config'] = CONFIG_FILE
    hash_paths = [CONFIG_FILE, *paths['scan_records'].glob('*.jsonl')]
    before = protected_state(roots, hash_paths)
    batch = suite / ('recovery-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    batch.mkdir()
    write_json(batch / 'source-before.json', before)
    sync_code(project, runtime)
    hook = runtime / 'src/sitecustomize.py'
    previous_hook = hook.read_text(encoding='utf-8') if hook.exists() else ''
    hook.write_text(previous_hook + INJECT, encoding='utf-8')
    previous_env = {key: os.environ.get(key) for key in (
        'TELEGG_TEST_RECOVERY_MODE', 'TELEGG_TEST_RECOVERY_MID')}
    results = []
    print(json.dumps({'batch': str(batch), 'files': len(reference),
                      'bytes': sum(p.stat().st_size for p in reference.values())}), flush=True)
    try:
        for case in args.case:
            work = batch / case
            copy_case(baseline, work, {})
            copied_record = work / 'scans' / record_path.name
            current = ScanRecord(copied_record)
            for mid in reference:
                hold(work, Path(current.results[mid]['detail']))
                for suffix in ('jsonl', 'verified.jsonl'):
                    hold(work, work / 'partials' / peer / f'{mid}.{suffix}')
                clear_completion(copied_record, mid)
            configure(runtime, work, suite / 'profile', peer)
            os.environ.update(TELEGG_TEST_RECOVERY_MODE=case, TELEGG_TEST_RECOVERY_MID=target)
            previous_logs = set((runtime / '~temp/logs').glob('telegg-*.log'))
            run = run_bat(runtime, batch / f'{case}.log', peer, args.mode,
                          set(reference), timeout=240)
            console = run.pop('_console')
            current = ScanRecord(copied_record)
            file_checks = {}
            for mid, original in reference.items():
                row = current.results.get(mid, {})
                path = Path(row.get('detail', ''))
                journal = work / 'partials' / peer / f'{mid}.jsonl'
                file_checks[mid] = bool(path.is_file() and sha(path) == sha(original)
                                       and check_journal(path, journal, mid))
            diagnostics = '\n'.join(p.read_text(encoding='utf-8')
                                    for p in set((runtime / '~temp/logs').glob('telegg-*.log')) - previous_logs)
            notes = [row for base in ('output', 'staging')
                     for registry in registry_files(work / base)
                     for row in registered_notes(registry.parent).values()]
            if case == 'persistent':
                behavior = (run['exit'] == 1 and current.results[target]['status'] == 'failed'
                            and not file_checks[target] and len(notes) == 1
                            and all(ok for mid, ok in file_checks.items() if mid != target)
                            and diagnostics.count('RECOVERY_INJECT mode=persistent') == 2)
            else:
                behavior = (run['exit'] == 0 and all(file_checks.values()) and not notes
                            and diagnostics.count('MEDIA_RECOVERY_READY') == 1
                            and ('[续传]' in console if case == 'transient' else
                                 'real_page_closed=true' in diagnostics))
            result = dict(case=case, mode=args.mode, run=run,
                          intact_files=sum(file_checks.values()), expected_files=len(reference),
                          behavior_pass=bool(behavior and run['stop'] is None),
                          fault_source='synthetic 500' if case != 'closed-page' else 'closed real download page')
            results.append(result)
            write_json(batch / 'results.json', results)
            print(json.dumps(result), flush=True)
    finally:
        hook.write_text(previous_hook, encoding='utf-8')
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        after = protected_state(roots, hash_paths)
        write_json(batch / 'source-after.json', after)
        protection = {'metadata_unchanged': before['files'] == after['files'],
                      'config_and_scans_unchanged': before['hashes'] == after['hashes']}
        write_json(batch / 'source-protection.json', protection)
    passed = len(results) == len(args.case) and all(r['behavior_pass'] for r in results) and all(protection.values())
    write_json(batch / 'summary.json', {'passed': passed, 'protection': protection, 'results': results})
    return 0 if passed else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--case', nargs='+', choices=('transient', 'persistent', 'closed-page'),
                        default=['transient', 'persistent', 'closed-page'])
    parser.add_argument('--mode', choices=('fast', 'exact'), default='fast')
    args = parser.parse_args()
    if args.run:
        raise SystemExit(execute(args))
    parser.print_help()
