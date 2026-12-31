"""对照代理独立采集的白名单 DOM；仅读取记录和清单，不读或整理成品媒体。"""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.group_menu import load_groups
from telegg.local_config import CONFIG_FILE, load_paths
from telegg.scan_record import ScanRecord
from matrix_harness.isolation import copy_profile, sha, write_json
from priority_harness.observer import manifests, roots_for, compare_bubbles
from completed_range_audit import observed_type


# 独立取指定消息的服务器元数据；正文、文件名、链接和图片不返回 Python。
CATALOG = '''async ({peerId, mids}) => {
    const m=window.appDownloadManager.managers;
    const peer=await m.appPeersManager.getInputPeerById(peerId);
    const id=mids.map(mid=>({_: 'inputMessageID',id:Number(mid)%4294967296}));
    const options={noRetry:true,noErrorBox:true,rawError:true,floodMaxTimeout:0};
    const result=await m.apiManager.invokeApi(peer.channel_id?'channels.getMessages':'messages.getMessages',
        peer.channel_id?{channel:{_: 'inputChannel',channel_id:peer.channel_id,access_hash:peer.access_hash},id}:{id},options);
    return (result.messages||[]).filter(x=>x._==='message').map(x=>{
        if(peer.channel_id && String(x.peer_id?.channel_id)!==String(peer.channel_id)) throw Error('peer_mismatch');
        const doc=x.media?.document;
        return {mid:String(4294967296+Number(x.id)),date:Number(x.date),album:String(x.grouped_id||''),
            reply:x.reply_to?.reply_to_peer_id?'':(x.reply_to?.reply_to_msg_id?String(4294967296+Number(x.reply_to.reply_to_msg_id)):''),
            media:x.media?._||'',media_id:String(doc?.id||x.media?.photo?.id||''),size:Number(doc?.size||0),
            attrs:(doc?.attributes||[]).map(a=>a._),voice:!!doc?.attributes?.some(a=>a.voice||a.pFlags?.voice),
            round:!!doc?.attributes?.some(a=>a.round_message||a.pFlags?.round_message)};
    });
}'''


def compare_capture(capture, peer, record, membership, albums):
    """不将范围外气泡、未显示的相邻消息或 DOM 时间当成通过证据。"""
    issues, selected, seen = [], [], set()
    parts = {p[0]: (item, p) for item in record.ordered_messages() for p in item.parts}
    for bubble in capture['bubbles']:
        ids = bubble['members'] or [bubble['id']]
        if bubble['peer'] != peer:
            issues.append(dict(type='peer_mismatch', mid=bubble['id']))
            continue
        if not all(mid in record.results for mid in ids):
            issues.append(dict(type='outside_processed_scope', mid=bubble['id']))
            continue
        item = parts[ids[0]][0]
        if bubble['members'] and set(ids) != {p[0] for p in item.parts}:
            issues.append(dict(type='record_album_members', mid=bubble['id']))
        if seen.intersection(ids):
            issues.append(dict(type='duplicate_dom_member', mid=bubble['id']))
        seen.update(ids)
        missing = [mid for mid in ids if mid not in membership]
        if missing:
            issues.append(dict(type='manifest_members_missing', mids=missing))
        kinds = dict(item.content_types)
        if all(kinds.get(mid) == 'document' for mid in ids):
            count = sum('document' in structure for structure in bubble['structures'])
            if count != len(ids):
                issues.append(dict(type='document_attachment_count', mid=bubble['id']))
        selected.append({**bubble, 'service': False})
    differences, pairs = compare_bubbles(selected, membership, albums)
    # 可见窗口跨越未显示消息时，两端不相邻，不据此判断头像段。
    order = {item.mid: i for i, item in enumerate(record.ordered_messages())}
    by_mid = {p[0]: item.mid for item in record.ordered_messages() for p in item.parts}
    adjacent = {(p['left'], p['right']) for p in pairs
                if order[by_mid[p['right']]] == order[by_mid[p['left']]] + 1}
    pairs = [p for p in pairs if (p['left'], p['right']) in adjacent]
    issues.extend(d for d in differences if d['type'] != 'avatar_boundary'
                  or tuple(d['ids']) in adjacent)
    return dict(group=capture['group'], messages=len(seen), bubbles=len(selected),
                adjacent_pairs=len(pairs), boundaries=sum(not p['same_segment'] for p in pairs),
                issues=issues, dom_passed=not issues and bool(selected), pairs=pairs,
                mids=sorted(seen, key=int))


def compare_server(rows, expected, record):
    issues = []
    by_mid = {row['mid']: row for row in rows}
    parts = {p[0]: (item, p) for item in record.ordered_messages() for p in item.parts}
    for mid in expected:
        row = by_mid.get(mid)
        if row is None:
            issues.append(dict(type='server_missing', mid=mid))
            continue
        item, part = parts[mid]
        for key, actual, wanted in (
            ('date', row['date'], part[2]), ('album', row['album'], item.album_id),
            ('type', observed_type(row), dict(item.content_types).get(mid)),
            ('reply', row['reply'], str(record.source_messages[mid].get('reply_to') or ''))):
            if actual != wanted:
                issues.append(dict(type='server_' + key, mid=mid))
    return issues


async def execute(args):
    paths = load_paths()
    observed = json.loads(args.observed.read_text(encoding='utf-8'))
    suite = paths['test_artifacts'] / 'browser-crosscheck' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    suite.mkdir(parents=True)
    before = {str(f): sha(f) for f in [CONFIG_FILE, *paths['scan_records'].glob('*.jsonl')]}
    records, results = {}, []
    groups = load_groups()
    for capture in observed:
        number = capture['group']
        group = groups[number - 1]
        record = ScanRecord(paths['scan_records'] / f'{group.identity}.jsonl')
        records[number] = record
        membership, albums, _ = manifests(roots_for(paths, group.identity))
        results.append(compare_capture(capture, group.identity, record, membership, albums))
    write_json(suite / 'observed.json', observed)
    if args.server:
        copy_profile(paths['chrome_profile'], suite / 'profile')
        async with async_playwright() as driver:
            context = await driver.chromium.launch_persistent_context(str(suite / 'profile'), channel='chrome', headless=True,
                **({'proxy': {'server': args.proxy}} if args.proxy else {}))
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto('https://web.telegram.org/k/', wait_until='domcontentloaded', timeout=30000)
                await page.wait_for_function('!!window.appDownloadManager?.managers?.apiManager && !!window.appImManager', timeout=30000)
                for result in results:
                    number = result['group']
                    group = groups[number - 1]
                    try:
                        rows = await asyncio.wait_for(page.evaluate(CATALOG,
                            dict(peerId=int(group.identity), mids=result['mids'])), 45)
                        result['server'] = rows
                        result['issues'].extend(compare_server(rows, result['mids'], records[number]))
                        result['server_passed'] = not result['issues']
                    except Exception as error:
                        result['issues'].append(dict(type='server_error', error_type=type(error).__name__))
                        result['server_passed'] = False
                    write_json(suite / 'results.json', results)
            finally:
                await context.close()
    protected = all(sha(Path(file)) == digest for file, digest in before.items())
    summary = dict(groups=[{k:v for k,v in r.items() if k not in ('server','mids','pairs')} for r in results],
                   config_and_scans_unchanged=protected, media_payloads_read=False,
                   observed=str(args.observed.resolve()), server_requested=args.server)
    write_json(suite / 'results.json', results)
    write_json(suite / 'summary.json', summary)
    print(json.dumps(dict(suite=str(suite), **summary), ensure_ascii=False), flush=True)
    return int(not protected or any(r['issues'] for r in results))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--observed', type=Path, required=True)
    parser.add_argument('--server', action='store_true')
    parser.add_argument('--proxy')
    raise SystemExit(asyncio.run(execute(parser.parse_args())))
