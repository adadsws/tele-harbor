"""只核对已有处理结果（含跳过和错误）的四群范围，不读分片或处理未下载消息。"""

import argparse
import asyncio
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.browser import open_group, wait_for_login
from telegg.content_archive import content_payload
from telegg.content_types import DOWNLOADABLE, validate_types
from telegg.group_menu import load_groups
from telegg.local_config import load_paths, CONFIG_FILE
from telegg.scan_record import ScanRecord
from telegg.verification_manifest import read_snapshot
from matrix_harness.isolation import copy_profile, sha, write_json


# 独立服务器观察：只返回已处理 ID 的白名单元数据，不传正文、文件名或链接。
HISTORY = '''async ({peerId, offset, ids}) => {
    const managers = window.appDownloadManager.managers;
    const peer = await managers.appPeersManager.getInputPeerById(peerId);
    const result = await managers.apiManager.invokeApi('messages.getHistory', {
        peer, offset_id:offset, offset_date:0, add_offset:0, limit:100,
        max_id:0, min_id:0, hash:0
    }, {noErrorBox:true, noRetry:true});
    if(!Array.isArray(result.messages)) throw new Error('missing history rows');
    const rawIds = result.messages.map(m=>Number(m.id));
    if(rawIds.some((id,i)=>!Number.isInteger(id)||id<=0||id>=(i?rawIds[i-1]:offset)))
        throw new Error('history did not advance');
    const allowed = new Set(ids);
    return {next:rawIds.length ? Math.min(...rawIds) : null,
        rows:result.messages.filter(m=>m._==='message' && allowed.has(String(4294967296+Number(m.id))))
        .map(m=>{const media=m.media, doc=media?.document, photo=media?.photo;
            return {mid:String(4294967296+Number(m.id)), date:Number(m.date), album:String(m.grouped_id||''),
                media:media?._||'', media_id:String(doc?.id||photo?.id||''),
                size:Number(doc?.size||0), attrs:(doc?.attributes||[]).map(a=>a._),
                voice:!!doc?.attributes?.some(a=>a.voice||a.pFlags?.voice),
                round:!!doc?.attributes?.some(a=>a.round_message||a.pFlags?.round_message)};})};
}'''


def observed_type(row):
    """独立对照器，不调用产品分类函数。"""
    kind = row['media']
    if kind == 'messageMediaDocument':
        attrs = row['attrs']
        if any(a in attrs for a in ('documentAttributeSticker', 'documentAttributeCustomEmoji')):
            return 'sticker'
        if 'documentAttributeAnimated' in attrs:
            return 'animation'
        if 'documentAttributeAudio' in attrs:
            return 'voice' if row['voice'] else 'audio'
        if 'documentAttributeVideo' in attrs:
            return 'video_note' if row['round'] else 'video'
        return 'document'
    return {'': 'text', 'messageMediaPhoto': 'photo', 'messageMediaWebPage': 'link_preview',
        'messageMediaPoll': 'poll', 'messageMediaContact': 'contact', 'messageMediaGeo': 'location',
        'messageMediaGeoLive': 'location', 'messageMediaVenue': 'venue', 'messageMediaDice': 'dice',
        'messageMediaGiveaway': 'giveaway', 'messageMediaGiveawayResults': 'giveaway_results'}.get(kind, 'unsupported')


def local_check(record):
    by_part = {part[0]: (item, part) for item in record.ordered_messages() for part in item.parts}
    def inspect(entry):
        mid, result = entry
        row = dict(mid=mid, status=result['status'], issues=[])
        if mid not in by_part:
            row['issues'].append('source_not_in_message'); return row
        item, part = by_part[mid]; kind = dict(item.content_types).get(mid)
        row['type'] = kind; row['date'] = part[2]; row['album'] = item.album_id
        try:
            validate_types((part,), tuple(p for p in item.content_types if p[0] == mid))
            expected = content_payload(item, part)
            content = Path(record.content_files[mid])
            if content.suffix.lower() == '.txt':
                if content.read_bytes() != part[1].encode('utf-8'): row['issues'].append('content_changed')
            elif json.loads(content.read_text(encoding='utf-8')) != expected:
                row['issues'].append('content_changed')
        except (OSError, RuntimeError, ValueError, KeyError):
            row['issues'].append('content_missing_or_unsupported')
        if kind not in DOWNLOADABLE or result['status'] == 'failed':
            return row
        file = Path(result.get('detail', ''))
        if not file.is_file():
            row['issues'].append('completed_media_missing'); return row
        try:
            row['bytes'] = file.stat().st_size
        except OSError:
            row['issues'].append('stat_failed')
        return row
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(inspect, record.results.items()))


async def execute(args):
    paths = load_paths(); groups = load_groups()
    records = [(g, ScanRecord(paths['scan_records'] / f'{g.identity}.jsonl')) for g in groups]
    count = sum(len(record.results) for _, record in records)
    if count > args.audit_messages:
        raise ValueError('已处理范围超过明确指定的 --audit-messages 上限，未启动检查')
    suite = paths['test_artifacts'] / 'completed-range-audit' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    suite.mkdir(parents=True)
    originals = [CONFIG_FILE, *(record.path for _, record in records)]
    before = {str(file): sha(file) for file in originals}
    result = dict(scope='all_existing_results_including_skipped_and_failed', partial_payloads_read=False,
                  unprocessed_messages_excluded=True, full_media_rehash=False, groups=[], errors=[])
    for number, (group, record) in enumerate(records, 1):
        rows = local_check(record)
        def check_snapshot(row):
            if row['status'] not in {'downloaded', 'skipped', 'relocated'}: return row
            try:
                snapshot = read_snapshot(paths['partials'] / group.identity / f'{row["mid"]}.verified.jsonl', strict=True, required=True)
                row['media_id'] = str(snapshot['identity']['id'])
                if str(snapshot['identity']['peer']) != group.identity or str(snapshot['identity']['mid']) != row['mid']:
                    row['issues'].append('snapshot_identity_conflict')
                if 'bytes' not in row: return row
                file = Path(record.results[row['mid']]['detail']); stat = file.stat()
                row['snapshot_stamp_matches'] = all(snapshot.get(k) == v for k, v in
                    dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns, dev=stat.st_dev, ino=stat.st_ino).items())
                if snapshot['size'] != row['bytes']: row['issues'].append('completed_size_conflict')
            except (OSError, RuntimeError, ValueError, KeyError):
                row['issues'].append('completion_snapshot_invalid')
            return row
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(check_snapshot, rows))
        result['groups'].append(dict(number=number, peer=group.identity, rows=rows, types=dict(Counter(r.get('type') for r in rows)),
            statuses=dict(Counter(r['status'] for r in rows))))
        write_json(suite / 'results.json', result)
        print(json.dumps(dict(stage='local_done', number=number, messages=len(rows),
            issues=dict(Counter(i for row in rows for i in row['issues'])))), flush=True)
    write_json(suite / 'results.json', result)
    if args.server:
        copy_profile(paths['chrome_profile'], suite / 'profile')
        async with async_playwright() as driver:
            context = await driver.chromium.launch_persistent_context(str(suite / 'profile'), channel='chrome', headless=True,
                **({'proxy': {'server': args.proxy}} if args.proxy else {}))
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto('https://web.telegram.org/k/', wait_until='domcontentloaded', timeout=30000)
                await wait_for_login(page, timeout=30000)
                for group_result, (group, record) in zip(result['groups'], records):
                    wanted = set(record.results)
                    if not wanted: continue
                    await open_group(page, group.url, require_message=False)
                    offset = max(int(mid) % (1 << 32) for mid in wanted) + 1
                    oldest = min(int(mid) % (1 << 32) for mid in wanted)
                    observed = {}; pages = 0
                    while offset > oldest:
                        data = await asyncio.wait_for(page.evaluate(HISTORY, dict(peerId=int(group.identity), offset=offset, ids=sorted(wanted))), timeout=60)
                        observed.update((row['mid'], row) for row in data['rows']); pages += 1
                        if data['next'] is None: break
                        offset = data['next']
                        if pages % 10 == 0:
                            print(json.dumps(dict(stage='server_progress', group=group_result['number'], observed=len(observed), expected=len(wanted))), flush=True)
                    mismatches = []
                    for row in group_result['rows']:
                        other = observed.get(row['mid'])
                        if not other: continue
                        fields = []
                        if observed_type(other) != row.get('type'): fields.append('content_type')
                        if other['date'] != row.get('date'): fields.append('date')
                        if other['album'] != row.get('album'): fields.append('album')
                        if row.get('media_id') and other['media_id'] != row['media_id']: fields.append('media_identity')
                        if other['size'] and row.get('bytes') and other['size'] != row['bytes']: fields.append('size')
                        if fields: mismatches.append(dict(mid=row['mid'], fields=fields))
                    group_result['server'] = dict(pages=pages, expected=len(wanted), observed=len(observed),
                        unavailable=sorted(wanted - observed.keys(), key=int), mismatches=mismatches)
                    write_json(suite / 'results.json', result)
                    print(json.dumps(dict(stage='server_done', group=group_result['number'], **group_result['server'])), flush=True)
            except Exception as error:
                result['errors'].append(dict(stage='server', error_type=type(error).__name__, detail=str(error)))
            finally:
                await context.close()
    result['config_and_scans_unchanged'] = all(sha(file) == before[str(file)] for file in originals)
    write_json(suite / 'results.json', result)
    print(json.dumps(dict(result=str(suite / 'results.json'), errors=len(result['errors']),
        config_and_scans_unchanged=result['config_and_scans_unchanged'])), flush=True)
    return int(bool(result['errors']) or not result['config_and_scans_unchanged'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server', action='store_true')
    parser.add_argument('--audit-messages', type=int, required=True)
    parser.add_argument('--proxy')
    args = parser.parse_args()
    if args.audit_messages <= 0: parser.error('--audit-messages 必须大于 0')
    raise SystemExit(asyncio.run(execute(args)))
