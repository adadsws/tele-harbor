"""按已核对清单恢复正式失败原件；只处理原断点，不覆盖文件或改为永久跳过。"""
import argparse
import asyncio
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.browser import MediaTask, open_group, save_media_with_recovery, wait_for_login
from telegg.diagnostics import start_log
from telegg.errors import LocalDataError, RemoteFileError
from telegg.failure_notes import registered_notes, registry_files
from telegg.layout import destination, grouped
from telegg.reply_groups import linked_group_names, parent_for
from telegg.local_config import load_paths, CONFIG_FILE
from telegg.scan_record import ScanRecord
from telegg.verification_manifest import read_snapshot
from check_all_modes_evidence import check_journal
from live_test_policy import assert_live_test_allowed
from matrix_harness.isolation import copy_profile, sha, write_json


def note_folders(paths, rows, *, staging_only=False):
    """仅从原说明登记取得保存目录，不猜测/重建群标题路径。"""
    wanted = {(r['peer'], r['mid']) for r in rows if not r['excluded'] and not r.get('origin')}
    found = {}
    bases=(paths['staging'],) if staging_only else (paths['staging'], paths['output'])
    for base in bases:
        for group in base.iterdir():
            if not group.is_dir():
                continue
            peers = {peer for peer, _ in wanted if group.name.endswith(f'[{peer}]')}
            for peer in peers:
                if group.is_symlink() or (hasattr(group, 'is_junction') and group.is_junction()):
                    raise LocalDataError('原件群目录是链接或联接，未启动恢复')
                for registry in registry_files(group):
                    if not registry.parent.resolve().is_relative_to(base.resolve()):
                        raise LocalDataError('异常说明路径超出原数据根，未启动恢复')
                    for entry in registered_notes(registry.parent).values():
                        key = (peer, entry['mid'])
                        if key in wanted:
                            if key in found and found[key] != registry.parent:
                                raise LocalDataError('同一原件存在多个活动异常说明，未启动恢复')
                            found[key] = registry.parent
    return found


def recorded_staging_folders(paths, rows, records):
    """显式恢复缺少异常说明的页面关闭项；只按原记录复用生产布局，不访问成品根。"""
    result={}
    for peer in dict.fromkeys(row['peer'] for row in rows):
        record=records[peer]
        roots=[path for path in paths['staging'].iterdir() if path.name.endswith(f' [{peer}]')]
        if len(roots)!=1:
            raise LocalDataError('暂存群目录不唯一，未推测群名或访问成品目录')
        root=roots[0]
        links=linked_group_names(record)
        batches=grouped(record.ordered_messages())
        for row in (row for row in rows if row['peer']==peer):
            found=record.media[row['mid']]
            matches=[(anchor,batch,item) for anchor,batch in batches for item in batch
                     if item.mid==found.source_mid]
            if len(matches)!=1:
                raise LocalDataError('原附件无法唯一映射到记录中的编组')
            anchor,batch,item=matches[0]
            folder=destination(parent_for(root,anchor,links),anchor,batch,item,
                               standalone=record.standalone_contexts.get(item.mid))
            if not folder.absolute().is_relative_to(paths['staging'].absolute()):
                raise LocalDataError('恢复位置超出暂存根')
            for path in (folder,*folder.parents):
                if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
                    raise LocalDataError('恢复位置包含链接或目录联接')
            result[(peer,row['mid'])]=folder
    return result


def prefix_digest(path, size):
    import hashlib
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        remaining = size
        while remaining:
            block = stream.read(min(4 * 1024 * 1024, remaining))
            if not block:
                raise RuntimeError('既有日志前缀缩短')
            digest.update(block)
            remaining -= len(block)
    return digest.hexdigest()


async def wait_for_progress(operation, journal, idle_timeout, *, interval=1.0):
    """大附件只在提交记录停止增长时耗尽预算，持续进度不被总时长误判为失败。"""
    task=asyncio.ensure_future(operation)
    def stamp():
        try:
            value=journal.stat()
            return value.st_size,value.st_mtime_ns
        except FileNotFoundError:
            return None
    previous=stamp()
    last_progress=time.monotonic()
    try:
        while not task.done():
            await asyncio.wait({task},timeout=min(interval,idle_timeout))
            if task.done():
                break
            current=stamp()
            if current!=previous:
                previous=current
                last_progress=time.monotonic()
            elif time.monotonic()-last_progress>=idle_timeout:
                raise TimeoutError('恢复期间提交分片停止增长，已保留断点')
        return await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task,return_exceptions=True)


async def execute(args):
    paths = load_paths()
    rows = json.loads(args.checked.read_text(encoding='utf-8'))
    targets = [r for r in rows if not r['excluded'] and not r.get('origin')]
    records = {peer: ScanRecord(paths['scan_records'] / f'{peer}.jsonl') for peer in
               dict.fromkeys(r['peer'] for r in targets)}
    targets = [r for r in targets if records[r['peer']].results.get(r['mid'],{}).get('status') == 'failed']
    targets.sort(key=lambda row: row['remaining'])
    if args.max_items:
        targets = targets[:args.max_items]
    folders = note_folders(paths, targets,staging_only=args.staging_only)
    if args.recorded_layout:
        if not args.staging_only:
            raise LocalDataError('记录布局恢复必须明确限定暂存目录')
        recorded=recorded_staging_folders(paths,targets,records)
        if any(recorded[key]!=folder for key,folder in folders.items()):
            raise LocalDataError('异常说明位置与当前原记录布局不同，未选择或搬移')
        folders.update(recorded)
    missing = [r['mid'] for r in targets if (r['peer'], r['mid']) not in folders]
    if missing:
        raise LocalDataError(f'{len(missing)} 个原件找不到唯一原说明目录，未写正式数据')
    before = {peer: dict(r.results) for peer, r in records.items()}
    prefixes = {peer: (r.path.stat().st_size, sha(r.path)) for peer, r in records.items()}
    config_sha = sha(CONFIG_FILE)
    suite = args.checked.parent / ('restore-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    suite.mkdir()
    copy_profile(paths['chrome_profile'], suite / 'profile')
    results = []
    write_json(suite / 'before.json', {'config_sha256': config_sha, 'scan_prefixes': prefixes})
    start_log()
    print(json.dumps({'restore_suite': str(suite), 'targets': len(targets),
                      'remaining_bytes': sum(r['remaining'] for r in targets)}), flush=True)
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(str(suite / 'profile'),
                                                             channel='chrome', headless=True)
        try:
            scan = context.pages[0] if context.pages else await context.new_page()
            await scan.goto('https://web.telegram.org/k/', wait_until='domcontentloaded')
            await wait_for_login(scan, timeout=30_000)
            peers = dict.fromkeys(r['peer'] for r in targets)
            for peer in peers:
                record = records[peer]
                await open_group(scan, f'https://web.telegram.org/k/#{peer}', require_message=False)
                download_page = scan
                for row in sorted((r for r in targets if r['peer'] == peer), key=lambda r:r['remaining']):
                    assert_live_test_allowed(peer, row['mid'])
                    mid = row['mid']
                    if record.results.get(mid, {}).get('status') != 'failed':
                        raise LocalDataError('原结果已被其他进程改变，停止恢复')
                    found = record.media[mid]
                    task = MediaTask(record.messages[found.source_mid], found.index, mid,
                        folders[(peer, mid)], row['size'], paths['partials'] / peer,
                        archive_root=paths['output'].parent / '~archive')
                    started = time.monotonic()
                    result = {'group': row['group'], 'peer': peer, 'mid': mid,
                              'published_shanghai': row['server_published_shanghai'],
                              'initial_committed': row['committed']}
                    index = {}
                    try:
                        operation=save_media_with_recovery(
                            scan, download_page, f'https://web.telegram.org/k/#{peer}', task, index,
                            exact_verify=True, server_mode=True)
                        if args.idle_timeout:
                            state, _, download_page=await wait_for_progress(operation,
                                paths['partials']/peer/f'{mid}.jsonl',args.idle_timeout)
                        else:
                            state, _, download_page=await asyncio.wait_for(operation,timeout=args.timeout)
                        saved = index[mid][0]
                        journal = paths['partials'] / peer / f'{mid}.jsonl'
                        snapshot = read_snapshot(paths['partials'] / peer / f'{mid}.verified.jsonl')
                        digest = await asyncio.to_thread(sha, saved)
                        chunks = await asyncio.to_thread(check_journal, saved, journal, mid)
                        if (saved.stat().st_size != row['size'] or not chunks or
                                not snapshot or snapshot['sha256'] != digest):
                            raise LocalDataError('恢复后独立完整性检查未通过，未登记完成')
                        record.record_result(mid, state, detail=str(saved), naming_revision=3)
                        result.update(outcome='restored', size=row['size'], sha256=digest,
                                      independent_chunks_verified=True, path=str(saved))
                    except Exception as error:
                        remote = isinstance(error, RemoteFileError) and error.code == 500
                        mark = '本轮仍失败（500 UNKNOWN）' if remote else '本轮未恢复，原因另列'
                        record.record_result(mid, 'failed', detail=f'{type(error).__name__}: {error}；{mark}')
                        result.update(outcome='still_500' if remote else 'unconfirmed',
                                      error_type=type(error).__name__, mark=mark)
                        if isinstance(error, RemoteFileError):
                            result.update(code=error.code, server_error=error.error_type)
                        if isinstance(error, LocalDataError):
                            results.append(result)
                            write_json(suite / 'results.json', results)
                            raise
                    result['seconds'] = round(time.monotonic() - started, 2)
                    results.append(result)
                    write_json(suite / 'results.json', results)
                    print('RECHECK_RESULT ' + json.dumps({k:v for k,v in result.items()
                                                        if k not in ('peer','path','sha256')}), flush=True)
                if download_page is not scan:
                    await download_page.close()
        finally:
            await context.close()
            target_keys = {(r['peer'], r['mid']) for r in targets}
            untouched = all({mid:v for mid,v in ScanRecord(r.path).results.items() if (peer,mid) not in target_keys}
                            == {mid:v for mid,v in before[peer].items() if (peer,mid) not in target_keys}
                            for peer,r in records.items())
            protection = {'config_unchanged': sha(CONFIG_FILE) == config_sha,
                          'untargeted_results_unchanged': untouched,
                          'original_scan_prefixes_preserved': all(prefix_digest(records[peer].path,size) == digest
                                                                  for peer,(size,digest) in prefixes.items())}
            write_json(suite / 'summary.json', {'complete':len(results)==len(targets),
                       'counts':dict(Counter(r['outcome'] for r in results)), 'protection':protection})
    return 0 if len(results) == len(targets) and all(protection.values()) else 1


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checked',type=Path,required=True)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--timeout',type=int,default=240)
    parser.add_argument('--max-items',type=int,default=0,
                        help='有界调试条数；0 为全部，已完成记录自动跳过')
    parser.add_argument('--idle-timeout',type=int,default=0,
                        help='按无新提交分片的秒数限制，非零时替代单件总时长预算')
    parser.add_argument('--staging-only',action='store_true',help='不访问成品根，仅在暂存目录恢复')
    parser.add_argument('--recorded-layout',action='store_true',help='以原扫描记录及生产布局定位无异常说明的失败附件')
    args=parser.parse_args()
    if args.timeout<=0 or args.idle_timeout<0 or args.max_items<0:
        parser.error('总时长须为正数，空闲预算和调试条数不得为负数')
    if args.apply:
        raise SystemExit(asyncio.run(execute(args)))
    parser.print_help()
