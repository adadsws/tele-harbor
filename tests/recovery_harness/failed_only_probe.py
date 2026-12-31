"""只对当前 failed 附件做有界远端探测，不读取任何完成文件或未处理消息。"""
import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright
from telegg.browser import open_group, server_media_source, wait_for_login
from telegg.local_config import load_paths, CONFIG_FILE
from telegg.scan_record import ScanRecord
from live_remote_file_audit import CHECK
from live_test_policy import assert_live_test_allowed
from matrix_harness.isolation import copy_profile, sha, write_json


async def execute(proxy):
    paths = load_paths()
    records = [ScanRecord(file) for file in paths['scan_records'].glob('*.jsonl')]
    targets = [(r.path.stem, mid) for r in records for mid, row in r.results.items()
               if row['status'] == 'failed' and '500' in row.get('detail', '')]
    for peer, mid in targets:
        assert_live_test_allowed(peer, mid)
    suite = paths['test_artifacts'] / 'failed-only-probe' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    suite.mkdir(parents=True)
    before = {str(file): sha(file) for file in [CONFIG_FILE, *(r.path for r in records)]}
    copy_profile(paths['chrome_profile'], suite / 'profile')
    result = dict(scope='failed_only', completed_files_read=False, checks=[], errors=[])
    print(json.dumps(dict(suite=str(suite), targets=len(targets))), flush=True)
    async with async_playwright() as driver:
        context = await driver.chromium.launch_persistent_context(str(suite / 'profile'),
            channel='chrome', headless=True, **({'proxy': {'server': proxy}} if proxy else {}))
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto('https://web.telegram.org/k/', wait_until='domcontentloaded', timeout=30000)
            await wait_for_login(page, timeout=30000)
            for peer, mid in targets:
                await open_group(page, f'https://web.telegram.org/k/#{peer}', require_message=False)
                source = await asyncio.wait_for(server_media_source(page, int(peer), mid), 60)
                await page.evaluate('''mid=>{
                    const doc=window.__teleggServerMedia.get(mid).media.document;
                    if(!doc) throw Error('document_required');
                    window.__teleggRootProbe={doc,other:doc,remoteThumbs:[]};
                }''', mid)
                stopped = False
                for transport in ('default', 'https'):
                    if transport == 'https':
                        await page.evaluate("window.appDownloadManager.managers.apiManager.changeTransportType('https')")
                    for method in ('original-4k', 'original-native'):
                        check = await page.evaluate(CHECK, method)
                        row = dict(peer=peer, mid=mid, transport=transport, media_id=source['id'], **check)
                        result['checks'].append(row)
                        write_json(suite / 'results.json', result)
                        print(json.dumps(row), flush=True)
                        if check.get('code') == 420 or check.get('timeout'):
                            stopped = True
                            break
                    if stopped: break
        except Exception as error:
            result['errors'].append(dict(error_type=type(error).__name__, detail=str(error)))
        finally:
            await context.close()
    result['config_and_scan_records_unchanged'] = all(sha(Path(file)) == digest for file, digest in before.items())
    write_json(suite / 'results.json', result)
    print(json.dumps(dict(report=str(suite/'results.json'), checks=len(result['checks']),
        source_protected=result['config_and_scan_records_unchanged'])), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--proxy')
    args = parser.parse_args()
    asyncio.run(execute(args.proxy))
