"""逐件复核已登记 500 的服务器发布日期和失败偏移；私有清单仅写本机。"""
import argparse
import asyncio
import json
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.browser import open_group, wait_for_login
from telegg.local_config import load_paths, CONFIG_FILE
from live_test_policy import assert_live_test_allowed
from matrix_harness.isolation import copy_profile, sha, write_json
from recovery_harness.probe import PROBE


CATALOG = '''async ({peerId, mids}) => {
    const m = window.appDownloadManager.managers;
    const peer = await m.appPeersManager.getInputPeerById(peerId);
    const ids = mids.map(mid => ({_: 'inputMessageID', id: Number(mid) % 4294967296}));
    let timer;
    try {
        const request = peer.channel_id ? m.apiManager.invokeApi('channels.getMessages', {
            channel: {_: 'inputChannel', channel_id: peer.channel_id, access_hash: peer.access_hash}, id: ids
        }, {noRetry: true, noErrorBox: true, rawError: true, floodMaxTimeout: 0}) :
            m.apiManager.invokeApi('messages.getMessages', {id: ids},
                {noRetry: true, noErrorBox: true, rawError: true, floodMaxTimeout: 0});
        const result = await Promise.race([request, new Promise((_, reject) => {
            timer = setTimeout(() => reject(Error('catalog_timeout')), 20000);
        })]);
        const allowed = new Set(ids.map(row => row.id));
        const rows = [];
        for (const msg of result.messages || []) {
            if (msg._ !== 'message' || !allowed.has(Number(msg.id))) continue;
            if (peer.channel_id && String(msg.peer_id?.channel_id) !== String(peer.channel_id))
                throw Error('catalog_peer_mismatch');
            const media = msg.media?.document || msg.media?.photo;
            const thumb = media?._ === 'photo' ? media.sizes?.at(-1) : null;
            const mid = String(4294967296 + Number(msg.id));
            (window.__teleggServerMedia ||= new Map()).set(mid, msg);
            rows.push({mid, date: Number(msg.date), edit_date: Number(msg.edit_date || 0),
                kind: media?._ || '', id: String(media?.id || ''), dc: Number(media?.dc_id || 0),
                size: Number(media?._ === 'document' ? media.size :
                    (thumb?.size || Math.max(0, ...(thumb?.sizes || []))))});
        }
        return rows;
    } finally {clearTimeout(timer);}
}'''


def shanghai(timestamp):
    return datetime.fromtimestamp(timestamp, timezone(timedelta(hours=8))).isoformat()


def match_identity(row, meta):
    identity = row.get('identity', {})
    return (meta.get('kind') in ('document', 'photo') and meta.get('size') == row['size']
            and (not identity or all(str(meta[key]) == str(identity[key])
                                     for key in ('id', 'dc', 'kind'))))


async def execute(args):
    paths = load_paths()
    inventory = json.loads(args.inventory.read_text(encoding='utf-8'))
    suite = args.inventory.parent / ('check-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    suite.mkdir()
    before = {str(p): sha(p) for p in [CONFIG_FILE, *paths['scan_records'].glob('*.jsonl')]}
    copy_profile(paths['chrome_profile'], suite / 'profile')
    rows = []
    stopped = None
    print(json.dumps({'suite': str(suite), 'resources': len(inventory)}), flush=True)
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(str(suite / 'profile'),
                                                             channel='chrome', headless=True)
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto('https://web.telegram.org/k/', wait_until='domcontentloaded')
            await wait_for_login(page, timeout=30_000)
            for peer in dict.fromkeys(r['peer'] for r in inventory):
                selected = [r for r in inventory if r['peer'] == peer]
                await open_group(page, f'https://web.telegram.org/k/#{peer}', require_message=False)
                metadata = {r['mid']: r for r in await page.evaluate(CATALOG,
                            {'peerId': int(peer), 'mids': [r['mid'] for r in selected]})}
                for original in selected:
                    row = {**original, 'checks': []}
                    meta = metadata.get(row['mid'])
                    if not meta:
                        row['outcome'] = 'metadata_missing'
                    else:
                        row.update(server=meta, server_published_shanghai=shanghai(meta['date']),
                                   original_date_matches=meta['date'] == row['timestamp'])
                        if row['excluded']:
                            row['outcome'] = 'previously_excluded_metadata_only'
                        elif not match_identity(row, meta):
                            row['outcome'] = 'identity_or_size_changed'
                        else:
                            assert_live_test_allowed(peer, row['mid'])
                            offset = row['committed'] // 4096 * 4096
                            for client in (False, True):
                                result = await page.evaluate(PROBE, dict(mid=row['mid'], client=client,
                                                                         offset=offset, limit=4096))
                                row['checks'].append(dict(offset=offset, **result))
                                if result.get('code') == 420 or result.get('timeout'):
                                    stopped = 'rate_limit' if result.get('code') == 420 else 'probe_timeout'
                                    break
                                if result.get('bytes', 0) > 0:
                                    break
                            row['outcome'] = ('failed_offset_readable' if any(
                                r.get('bytes', 0) > 0 for r in row['checks']) else
                                'still_500' if row['checks'] and all(r.get('code') == 500
                                                                 for r in row['checks']) else 'unconfirmed')
                    rows.append(row)
                    write_json(suite / 'results.json', rows)
                    print(json.dumps({'group': row['group'], 'mid': row['mid'],
                                      'date': row.get('server_published_shanghai'),
                                      'outcome': row['outcome'], 'offset': row['committed']}), flush=True)
                    if stopped:
                        break
                if stopped:
                    break
        finally:
            await context.close()
            unchanged = all(sha(Path(name)) == digest for name, digest in before.items())
            write_json(suite / 'summary.json', {'complete': len(rows) == len(inventory),
                       'stopped': stopped, 'counts': dict(Counter(r['outcome'] for r in rows)),
                       'config_and_scans_unchanged': unchanged, 'media_files_written': 0})
    return 0 if len(rows) == len(inventory) and unchanged and not stopped else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--run', action='store_true')
    args = parser.parse_args()
    if args.run:
        raise SystemExit(asyncio.run(execute(args)))
    parser.print_help()
