"""隔离登录副本，有界核对服务器类型并尝试恢复当前失败附件；正式数据只读。"""

import argparse
import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.browser import (MediaTask, open_group, wait_for_login, server_media_source,
                            fetch_resume_part, save_media_with_recovery)
from telegg.content_types import classify
from telegg.errors import RemoteFileError
from telegg.local_config import load_paths, CONFIG_FILE
from telegg.scan_record import ScanRecord
from telegg.resumable import verified_completed_file
from telegg.verification_manifest import read_snapshot
from live_test_policy import assert_live_test_allowed
from matrix_harness.isolation import copy_profile, sha, write_json
from priority_harness.observer import HISTORY
from recovery_harness.restore import wait_for_progress


async def execute(args):
    paths = load_paths()
    suite = paths['test_artifacts'] / 'download-repair-live' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    suite.mkdir(parents=True)
    records = {file.stem: ScanRecord(file) for file in paths['scan_records'].glob('*.jsonl')}
    originals = [CONFIG_FILE, *(record.path for record in records.values())]
    before = {str(file): sha(file) for file in originals}
    copy_profile(paths['chrome_profile'], suite / 'profile')
    result = dict(groups=[], failures=[], errors=[], source='isolated_profile_real_server')
    print(json.dumps(dict(suite=str(suite), groups=len(records))), flush=True)
    phase = 'launch_chrome'
    try:
        async with async_playwright() as driver:
            context = await driver.chromium.launch_persistent_context(str(suite / 'profile'), channel='chrome', headless=True,
                **({'proxy': {'server': args.proxy}} if args.proxy else {}))
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                phase = 'open_telegram'
                await page.goto('https://web.telegram.org/k/', wait_until='domcontentloaded', timeout=30000)
                phase = 'wait_for_login'
                await wait_for_login(page, timeout=30000)
                for peer, record in sorted(records.items()):
                    print(json.dumps(dict(stage='server_metadata', peer=peer)), flush=True)
                    try:
                        await open_group(page, f'https://web.telegram.org/k/#{peer}', require_message=False)
                        rows = await asyncio.wait_for(page.evaluate(HISTORY.replace('limit:100', f'limit:{args.metadata_limit}'),
                            dict(peer=int(peer), offset=0)), timeout=60)
                        for row in rows:
                            row['classified'] = classify(row['media'], tuple(row['attrs']) +
                                (('voice',) if row['voice'] else ()) + (('round',) if row['round'] else ()))
                        result['groups'].append(dict(peer=peer, limit=args.metadata_limit, rows=rows,
                            new_unscanned=[row['mid'] for row in rows if row['kind'] == 'message' and row['mid'] not in record.source_messages]))
                    except Exception as error:
                        result['errors'].append(dict(peer=peer, stage='metadata', error_type=type(error).__name__))
                        continue
                    for mid, value in record.results.items():
                        if value['status'] != 'failed':
                            continue
                        assert_live_test_allowed(peer, mid)
                        found = record.media.get(mid)
                        if found is None:
                            result['failures'].append(dict(peer=peer, mid=mid, outcome='media_identity_missing'))
                            continue
                        row = dict(peer=peer, mid=mid)
                        result['failures'].append(row)
                        print(json.dumps(dict(stage='retry_failed', peer=peer, mid=mid)), flush=True)
                        try:
                            source = await asyncio.wait_for(server_media_source(page, int(peer), mid), timeout=60)
                            row.update(size=source['size'], media_id=source['id'], kind=source['kind'])
                            sample = await asyncio.wait_for(fetch_resume_part(page, source, 0, 4096), timeout=45)
                            row['probe_bytes'] = len(sample)
                            if not args.download_failed:
                                row['outcome'] = 'probe_readable_not_full_download'
                                continue
                            work = suite / 'recovered' / peer
                            partials = work / 'partials'
                            partials.mkdir(parents=True)
                            for suffix in ('.part', '.jsonl'):
                                original = paths['partials'] / peer / (mid + suffix)
                                if original.is_file():
                                    shutil.copy2(original, partials / original.name)
                            task = MediaTask(record.messages[found.source_mid], found.index, mid,
                                work / 'files', found.expected_size, partials, archive_root=work / 'archive')
                            index = {}
                            state, _, download_page = await wait_for_progress(save_media_with_recovery(
                                page, page, f'https://web.telegram.org/k/#{peer}', task, index, exact_verify=True, server_mode=True),
                                partials / f'{mid}.jsonl', args.idle_timeout)
                            file = index[mid][0]
                            size, digest = verified_completed_file(file, partials / f'{mid}.jsonl', peer=peer, mid=mid)
                            snapshot = read_snapshot(partials / f'{mid}.verified.jsonl', strict=True, required=True)
                            if size != source['size'] or snapshot['sha256'] != digest:
                                raise RuntimeError('isolated_recovery_verification_failed')
                            row.update(outcome='isolated_full_recovery_verified', state=state, path=str(file), sha256=digest)
                            if download_page is not page:
                                await download_page.close()
                        except RemoteFileError as error:
                            row.update(outcome='remote_file_error', code=error.code, server_error=error.error_type)
                        except Exception as error:
                            row.update(outcome='unrecovered', error_type=type(error).__name__)
                        write_json(suite / 'results.json', result)
                        print(json.dumps({k: v for k, v in row.items() if k not in ('path', 'sha256')}, ensure_ascii=False), flush=True)
            finally:
                await context.close()
    except Exception as error:
        result['errors'].append(dict(stage=phase, error_type=type(error).__name__, detail=str(error)))
    result['config_and_scans_unchanged'] = all(sha(file) == before[str(file)] for file in originals)
    write_json(suite / 'results.json', result)
    print(json.dumps(dict(result=str(suite / 'results.json'), groups_checked=len(result['groups']),
        failed_attempts=len(result['failures']), errors=[{k:v for k,v in row.items() if k != 'detail'} for row in result['errors']],
        config_and_scans_unchanged=result['config_and_scans_unchanged']), ensure_ascii=False), flush=True)
    return int(bool(result['errors']) or not result['config_and_scans_unchanged'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--metadata-limit', type=int, choices=range(1, 101), default=20)
    parser.add_argument('--download-failed', action='store_true')
    parser.add_argument('--idle-timeout', type=int, default=180)
    parser.add_argument('--proxy', help='明确指定的代理服务器地址；仅用于本次隔离实测')
    args = parser.parse_args()
    if args.idle_timeout < 1:
        parser.error('--idle-timeout 必须大于 0')
    if args.run:
        raise SystemExit(asyncio.run(execute(args)))
    parser.print_help()
