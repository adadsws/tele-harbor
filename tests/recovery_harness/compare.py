"""在隔离会话对照持续 500 与同 DC 正常原件；合法分片和 HTTPS/原生路径均有界。"""
import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.browser import open_group, wait_for_login
from telegg.local_config import load_paths, CONFIG_FILE
from live_remote_file_audit import CHECK
from live_test_policy import assert_live_test_allowed
from matrix_harness.isolation import copy_profile, sha, write_json
from recovery_harness.originals import CATALOG, match_identity


async def execute(args):
    paths=load_paths()
    failed=[r for r in json.loads(args.checked.read_text(encoding='utf-8'))
            if r['outcome']=='still_500' and not r['excluded']]
    controls=json.loads(args.control.read_text(encoding='utf-8'))
    for row in failed:
        assert_live_test_allowed(row['peer'],row['mid'])
    suite=args.checked.parent/('compare-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    suite.mkdir()
    copy_profile(paths['chrome_profile'],suite/'profile')
    before={str(p):sha(p) for p in [CONFIG_FILE,*paths['scan_records'].glob('*.jsonl')]}
    checks=[]
    print(json.dumps({'compare_suite':str(suite)}),flush=True)
    async with async_playwright() as p:
        context=await p.chromium.launch_persistent_context(str(suite/'profile'),channel='chrome',headless=True)
        try:
            page=context.pages[0] if context.pages else await context.new_page()
            await page.goto('https://web.telegram.org/k/',wait_until='domcontentloaded')
            await wait_for_login(page,timeout=30_000)
            for row in failed:
                control=next(c for c in controls if c['peer']==row['peer'])
                assert_live_test_allowed(control['peer'],control['mid'])
                await open_group(page,f'https://web.telegram.org/k/#{row["peer"]}',require_message=False)
                meta={r['mid']:r for r in await page.evaluate(CATALOG,
                    dict(peerId=int(row['peer']),mids=[row['mid'],control['mid']]))}
                if not all(match_identity(r,meta[r['mid']]) for r in (row,control)):
                    raise ValueError('原件或对照身份变化，未读取字节')
                await page.evaluate('''({mid, other})=>{
                    const doc=window.__teleggServerMedia.get(mid).media.document;
                    const neighbor=window.__teleggServerMedia.get(other).media.document;
                    if(!doc || !neighbor || Number(doc.dc_id)!==Number(neighbor.dc_id))
                        throw Error('same_dc_document_control_required');
                    window.__teleggRootProbe={doc,other:neighbor,remoteThumbs:[]};
                }''',dict(mid=row['mid'],other=control['mid']))
                cases=['neighbor-4k','original-64k','original-middle','original-tail','original-cdn']
                for name in cases:
                    result=await page.evaluate(CHECK,name)
                    checks.append(dict(mid=row['mid'],transport='default',**result))
                    write_json(suite/'results.json',checks)
                    print(json.dumps(result),flush=True)
                    if result.get('code')==420 or result.get('timeout'):
                        return 1
                await page.evaluate("window.appDownloadManager.managers.apiManager.changeTransportType('https')")
                for name in ('original-4k','neighbor-4k','original-native'):
                    result=await page.evaluate(CHECK,name)
                    checks.append(dict(mid=row['mid'],transport='https',**result))
                    write_json(suite/'results.json',checks)
                    print(json.dumps({'transport':'https',**result}),flush=True)
                    if result.get('code')==420 or result.get('timeout'):
                        return 1
        finally:
            await context.close()
            write_json(suite/'summary.json',dict(checks=len(checks),media_files_written=0,
                config_and_scans_unchanged=all(sha(Path(n))==d for n,d in before.items())))
    return 0


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checked',type=Path,required=True)
    parser.add_argument('--control',type=Path,required=True)
    parser.add_argument('--run',action='store_true')
    args=parser.parse_args()
    if args.run:
        raise SystemExit(asyncio.run(execute(args)))
    parser.print_help()
