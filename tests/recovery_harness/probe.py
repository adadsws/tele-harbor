"""只读对照未排除失败附件的文件连接和普通连接，不输出正文或媒体字节。"""
import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.browser import open_group, server_media_source, wait_for_login
from telegg.group_menu import load_groups
from telegg.local_config import load_paths, CONFIG_FILE
from telegg.scan_record import ScanRecord
from live_test_policy import assert_live_test_allowed
from matrix_harness.isolation import copy_profile, sha, write_json


PROBE = '''async ({mid, client, offset = 0, limit = 4096}) => {
    const managers = window.appDownloadManager.managers;
    const message = window.__teleggServerMedia.get(mid);
    const media = message.media.document || message.media.photo;
    const thumb = media._ === 'photo' ? media.sizes.at(-1).type : '';
    const location = {_: media._ === 'document' ? 'inputDocumentFileLocation' :
        'inputPhotoFileLocation', id: media.id, access_hash: media.access_hash,
        file_reference: media.file_reference, thumb_size: thumb};
    const started = performance.now();
    let timer;
    try {
        const part = await Promise.race([
            managers.apiManager.invokeApi('upload.getFile', {location, offset, limit},
                {dcId: media.dc_id, fileDownload: !client, noRetry: true,
                 noErrorBox: true, rawError: true, floodMaxTimeout: 0}),
            new Promise((_, reject) => {timer = setTimeout(() => reject(Error('probe_timeout')), 12000);})
        ]);
        return {route: client ? 'client' : 'download', type: part?._ || '',
            bytes: part?.bytes?.length || 0, seconds: (performance.now() - started) / 1000};
    } catch(error) {
        return {route: client ? 'client' : 'download', code: Number(error?.code) || 0,
            type: /^[A-Z0-9_]+$/.test(error?.type || '') ? error.type : '',
            timeout: String(error).includes('probe_timeout'),
            seconds: (performance.now() - started) / 1000};
    } finally {clearTimeout(timer);}
}'''


def select_samples(paths, maximum, group_number=None):
    """失败样本和同群正常对照只从当前元数据选取，尊重诊断排除。"""
    samples = []
    for index, group in enumerate(load_groups(), 1):
        if group_number is not None and index != group_number:
            continue
        record = ScanRecord(paths['scan_records'] / f'{group.identity}.jsonl')
        found = {'failed': [], 'control': []}
        for mid, result in record.results.items():
            media = record.media.get(mid)
            if media is None or not media.expected_size:
                continue
            if result.get('status') == 'failed' and '500 UNKNOWN' in result.get('detail', ''):
                kind = 'failed'
            elif result.get('status') in ('downloaded', 'relocated', 'skipped'):
                kind = 'control'
            else:
                continue
            try:
                assert_live_test_allowed(group.identity, mid)
            except ValueError as error:
                if '排除出专项实测' in str(error):
                    continue
                raise
            found[kind].append((media.expected_size, mid))
        if found['failed']:
            for kind in ('failed', 'control'):
                for size, mid in sorted(found[kind])[:1]:
                    samples.append(dict(group=index, peer=group.identity, mid=mid,
                                        size=size, role=kind))
            if sum(s['role'] == 'failed' for s in samples) >= maximum:
                break
    return samples


async def execute(args):
    paths = load_paths()
    root = Path(__file__).resolve().parents[2]
    suite = root / '~temp/tests' / datetime.now().strftime('download-recovery-probe-%Y%m%d-%H%M%S-%f')
    samples = select_samples(paths, args.max_failed, args.group_number)
    if not samples:
        raise ValueError('没有未排除的 500 样本；未启动浏览器')
    before = {str(p): sha(p) for p in [CONFIG_FILE, *paths['scan_records'].glob('*.jsonl')]}
    suite.mkdir(parents=True)
    copy_profile(paths['chrome_profile'], suite / 'profile')
    write_json(suite / 'samples.json', samples)
    checks = []
    stopped = None
    print(json.dumps({'suite': str(suite), 'samples': len(samples)}), flush=True)
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            str(suite / 'profile'), channel='chrome', headless=True)
        pending_sources = []
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto('https://web.telegram.org/k/', wait_until='domcontentloaded')
            await wait_for_login(page, timeout=30_000)
            for sample in samples:
                assert_live_test_allowed(sample['peer'], sample['mid'])
                await open_group(page, f'https://web.telegram.org/k/#{sample["peer"]}',
                                 require_message=False)
                pending = asyncio.create_task(server_media_source(
                    page, int(sample['peer']), sample['mid']))
                pending_sources.append(pending)
                try:
                    source = await asyncio.wait_for(asyncio.shield(pending), timeout=30)
                except TimeoutError:
                    stopped = 'metadata_timeout'
                    print(json.dumps({'stopped': stopped}), flush=True)
                    return 1
                for client in (False, True):
                    result = await page.evaluate(PROBE, {'mid': sample['mid'], 'client': client})
                    checks.append(dict(sample=sample, dc=source['dc'], result=result))
                    write_json(suite / 'result.json', {'checks': checks})
                    print(json.dumps({'group': sample['group'], 'role': sample['role'],
                                      'dc': source['dc'], **result}), flush=True)
                    if result.get('code') == 420 or result.get('timeout'):
                        stopped = 'rate_limit' if result.get('code') == 420 else 'probe_timeout'
                        return 1
        finally:
            await context.close()
            # 超时只取消外层等待，页面关闭后统一接收原操作终态，避免迟到驱动异常。
            await asyncio.gather(*pending_sources, return_exceptions=True)
            unchanged = all(sha(Path(name)) == digest for name, digest in before.items())
            write_json(suite / 'result.json', {'checks': checks,
                       'config_and_scans_unchanged': unchanged, 'media_files_written': 0,
                       'complete': len(checks) == 2 * len(samples), 'stopped': stopped})
            if not unchanged:
                raise RuntimeError('原配置或扫描记录发生变化；诊断结果不可作为保护通过')
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--max-failed', type=int, choices=(1, 2, 3), default=2)
    parser.add_argument('--group-number', type=int, choices=(1, 2, 3))
    args = parser.parse_args()
    if args.run:
        raise SystemExit(asyncio.run(execute(args)))
    else:
        parser.print_help()
