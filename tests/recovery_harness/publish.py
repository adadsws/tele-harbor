"""仅发布本轮修复涉及且完整验收的编组；现有成品冲突保留，不扫描其他成品组。"""
import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from telegg.browser import (staged_batch_complete,pending_reply_target,
    ensure_publish_association,archive_empty_relocated_folders)
from telegg.content_types import DOWNLOADABLE
from telegg.content_archive import content_payload
from telegg.extra_files import inventory
from telegg.publication import merge_staged_group
from telegg.layout import grouped,group_folder
from telegg.local_config import load_paths,CONFIG_FILE
from telegg.local_validation import _check_manifest
from telegg.media_index import existing_media_index,recorded_media_index
from telegg.reply_groups import linked_group_names,parent_for,_record_moved_paths
from telegg.resumable import verified_completed_file
from telegg.scan_record import ScanRecord
from telegg.verification_manifest import read_snapshot
from matrix_harness.isolation import sha,write_json
from recovery_harness.restore import prefix_digest


def publish_batch(paths,record,anchor,batch,root,*,apply=True):
    links=linked_group_names(record)
    pending=parent_for(root,anchor,links)/group_folder(anchor)
    target=parent_for(paths['output']/root.name,anchor,links)/group_folder(anchor)
    result=dict(anchor=anchor.mid,media=sum(kind in DOWNLOADABLE for item in batch for _,kind in item.content_types))
    def blocked(reason):
        return {**result,'outcome':'kept_staged','reason':reason}
    for path in (pending,*pending.parents):
        if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
            return blocked('source_link_rejected')
    if not pending.is_dir():
        return blocked('no_pending_group')
    inventory([pending])  # 在枚举媒体索引前拒绝链接、联接和非普通文件。
    index=existing_media_index(target,pending,known_text_media=set(record.media))
    if not staged_batch_complete(batch,record,index):
        return blocked('files_or_content_incomplete')
    if pending_reply_target(batch,record,recorded_media_index((paths['output'],paths['staging']),record),paths['output']/root.name):
        return blocked('reply_dependency_incomplete')
    for path in (target,*target.parents):
        if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
            return blocked('target_link_rejected')
    manifests=[folder for folder in (pending,target) if (folder/'段内清单.json').is_file()]
    for folder in manifests or [pending]:
        _check_manifest(folder,batch)
    checked=[]
    for item in batch:
        for part in item.parts:
            mid=part[0]
            text=Path(record.content_files[mid])
            # 生产 save_message_content 将 JSON 存在扫描状态的 messages 下，TXT 才随编组发布。
            content_roots=(pending,target,paths['scan_records'].parent/'messages')
            if not any(text.is_relative_to(base) for base in content_roots):
                return blocked('content_outside_authorized_roots')
            for path in (text,*text.parents):
                if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
                    return blocked('content_link_rejected')
            if not any(text.resolve().is_relative_to(base.resolve()) for base in content_roots):
                return blocked('content_outside_authorized_roots')
            if text.suffix.lower()=='.txt':
                if text.read_bytes()!=part[1].encode('utf-8'):
                    return blocked('text_differs_from_record')
            elif json.loads(text.read_text(encoding='utf-8'))!=content_payload(item,part):
                return blocked('content_metadata_differs_from_record')
        for mid,kind in item.content_types:
            if kind not in DOWNLOADABLE:
                continue
            media=index[mid][0]
            size,digest=verified_completed_file(media,paths['partials']/record.path.stem/f'{mid}.jsonl',peer=record.path.stem,mid=mid)
            snapshot=read_snapshot(paths['partials']/record.path.stem/f'{mid}.verified.jsonl',strict=True,required=True)
            if snapshot['sha256']!=digest or snapshot['size']!=size:
                return blocked('independent_media_verification_failed')
            checked.append((media.relative_to(pending if media.is_relative_to(pending) else target),digest))
    if not apply:
        return {**result,'outcome':'ready','verified_media':len(checked)}
    target.parent.mkdir(parents=True,exist_ok=True)
    ensure_publish_association(target,pending,record,links)
    count=merge_staged_group(pending,target,record,index,paths['output'].parent/'~archive')
    _record_moved_paths(record,pending,target)
    if any(sha(target/relative)!=digest for relative,digest in checked):
        raise RuntimeError('发布后独立哈希不符，已保留当前位置与记录')
    archive_empty_relocated_folders(paths['output']/root.name,{pending})
    return {**result,'outcome':'published','moved_files':count,'verified_media':len(checked)}


def execute(checked,*,apply=True):
    paths=load_paths()
    rows=json.loads(checked.read_text(encoding='utf-8'))
    suite=checked.parent/('publish-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    suite.mkdir()
    results=[];config=sha(CONFIG_FILE)
    for peer in dict.fromkeys(row['peer'] for row in rows):
        record=ScanRecord(paths['scan_records']/f'{peer}.jsonl')
        original_size=record.path.stat().st_size;original_sha=sha(record.path)
        selected={row['mid'] for row in rows if row['peer']==peer}
        roots=[p for p in paths['staging'].iterdir() if p.name.endswith(f' [{peer}]')]
        if len(roots)!=1:
            raise ValueError('修复群的暂存根不唯一')
        for position,(anchor,batch) in enumerate(grouped(record.ordered_messages())):
            if not any(mid in selected for item in batch for mid,*_ in item.parts):
                continue
            if position==0 and not record.history_complete:
                result=dict(anchor=anchor.mid,outcome='kept_staged',reason='oldest_boundary_unconfirmed')
            else:
                result=publish_batch(paths,record,anchor,batch,roots[0],apply=apply)
            results.append(dict(peer=peer,**result))
            write_json(suite/'results.json',results)
        if prefix_digest(record.path,original_size)!=original_sha:
            raise RuntimeError('发布后原扫描日志前缀改变')
    summary=dict(counts=dict(Counter(r['outcome'] for r in results)),config_unchanged=sha(CONFIG_FILE)==config,
                 scan_prefixes_preserved=True,applied=apply,suite=str(suite))
    write_json(suite/'summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checked',type=Path,required=True)
    action=parser.add_mutually_exclusive_group()
    action.add_argument('--apply',action='store_true')
    action.add_argument('--preview',action='store_true')
    args=parser.parse_args()
    if args.apply or args.preview:
        execute(args.checked,apply=args.apply)
    else:
        parser.print_help()
