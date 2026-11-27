"""联合两根核验单组现有文件，只追加路径记录；不移动、覆盖媒体或读取排除原件。"""
import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path

from telegg.content_archive import content_payload
from telegg.extra_files import inventory,MEDIA_NAME
from telegg.layout import grouped,group_folder
from telegg.local_config import CONFIG_FILE,load_paths
from telegg.media_index import existing_media_index
from telegg.reply_groups import linked_group_names,parent_for
from telegg.resumable import verified_completed_file
from telegg.scan_record import ScanRecord
from telegg.verification_manifest import read_snapshot,verified_digest
from matrix_harness.isolation import sha,write_json
from recovery_harness.restore import prefix_digest


def guarded(path,roots):
    """限定读取授权目录，拒绝链接与路径穿越。"""
    for parent in (path,*path.parents):
        if parent.is_symlink() or (hasattr(parent,'is_junction') and parent.is_junction()):
            raise ValueError('路径包含链接或目录联接')
    if not any(path.resolve().is_relative_to(root.resolve()) for root in roots):
        raise ValueError('路径超出本次授权范围')
    return path


def segments(paths,record,anchor_id):
    selected=[(a,b) for a,b in grouped(record.ordered_messages()) if a.mid==anchor_id]
    if len(selected)!=1:
        raise ValueError('记录锚点不唯一')
    anchor,items=selected[0];links=linked_group_names(record);roots={}
    for key in ('staging','output'):
        groups=[p for p in paths[key].iterdir() if p.name.endswith(f' [{record.path.stem}]')]
        if len(groups)!=1:
            raise ValueError('授权群根不唯一')
        roots[key]=guarded(parent_for(groups[0],anchor,links)/group_folder(anchor),(paths[key],))
    return items,roots


def execute(args,*,paths=None,config_file=CONFIG_FILE):
    paths=paths or load_paths()
    record=ScanRecord(paths['scan_records']/f'{args.peer}.jsonl')
    items,roots=segments(paths,record,args.anchor)
    wanted={mid for item in items for mid,*_ in item.parts}-set(args.exclude_mid)
    if not wanted or not wanted<=record.media.keys():
        raise ValueError('附件身份未完整发现，未启动修复')
    batch=Path(__file__).resolve().parents[2]/'~outputs-intermediate/split-group-reconciliation'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    batch.mkdir(parents=True)
    before_size=record.path.stat().st_size;before_hash=sha(record.path);config_hash=sha(config_file)
    original_results=dict(record.results);original_content=dict(record.content_files)
    _,stamps=inventory(list(roots.values()))
    index={}
    for root in roots.values():
        for mid,files in existing_media_index(root,known_text_media=set(record.media)).items():
            index.setdefault(mid,[]).extend(files)
    selected=sorted(wanted,key=lambda mid:(record.media[mid].expected_size or 0,int(mid)))
    if args.max_items:
        selected=selected[:args.max_items]
    proposals=[];content_updates=[];issues=[];references={};verified_bytes=0
    print(json.dumps(dict(batch=str(batch),total_nonexcluded=len(wanted),selected=len(selected))),flush=True)
    for number,mid in enumerate(selected,1):
        try:
            files=index.get(mid,[])
            if len(files)!=1:
                raise ValueError('原件缺失或存在多个活动副本')
            media=files[0];found=record.media[mid];old=record.results[mid]
            if old['status'] not in {'downloaded','skipped','relocated'}:
                raise ValueError('原件没有已完成记录，不能仅凭本地文件改变结果')
            journal=guarded(paths['partials']/args.peer/f'{mid}.jsonl',(paths['partials'],))
            snapshot=guarded(paths['partials']/args.peer/f'{mid}.verified.jsonl',(paths['partials'],))
            references[journal]=sha(journal);references[snapshot]=sha(snapshot)
            baseline=read_snapshot(snapshot,strict=True,required=True)
            header=json.loads(journal.read_text(encoding='utf-8').splitlines()[0])
            name=MEDIA_NAME.match(media.name)
            if not name or name[1]!=mid or name[2]!=str(header['identity']['id']):
                raise ValueError('文件名身份与提交身份不符')
            size,digest=verified_completed_file(media,journal,peer=args.peer,mid=mid)
            if (size!=found.expected_size or baseline['size']!=size or baseline['sha256']!=digest
                    or baseline['identity']!=header['identity']):
                raise ValueError('大小、SHA-256 或验收身份不符')
            proposals.append(dict(mid=mid,path=str(media),sha256=digest,size=size,
                                  identity=header['identity'],snapshot=str(snapshot)))
            verified_bytes+=size
        except (OSError,ValueError,RuntimeError,KeyError) as exc:
            issues.append(dict(mid=mid,category='media',error_type=type(exc).__name__,error=str(exc)))
        if number%100==0 or number==len(selected):
            print(json.dumps(dict(checked=number,selected=len(selected),verified_bytes=verified_bytes,issues=len(issues))),flush=True)
    content_roots=(*roots.values(),paths['scan_records'].parent/'messages')
    for item in items:
        for part in item.parts:
            mid=part[0]
            if mid not in wanted:
                continue
            try:
                old=Path(record.content_files[mid]);target=old
                if old.is_relative_to(roots['staging']) and not old.is_file():
                    target=roots['output']/old.relative_to(roots['staging'])
                guarded(target,content_roots)
                if target.suffix.lower()=='.txt':
                    valid=target.read_bytes()==part[1].encode('utf-8')
                else:
                    valid=json.loads(target.read_text(encoding='utf-8'))==content_payload(item,part)
                if not valid:
                    raise ValueError('现有内容与原记录不符，保留手工编辑版本')
                if target!=old:
                    content_updates.append(dict(mid=mid,path=str(target)))
            except (OSError,ValueError,RuntimeError,KeyError) as exc:
                issues.append(dict(mid=mid,category='content',error_type=type(exc).__name__,error=str(exc)))
    _,after=inventory(list(roots.values()))
    stable=(after==stamps and sha(record.path)==before_hash and sha(config_file)==config_hash
            and all(sha(path)==digest for path,digest in references.items()))
    write_json(batch/'proposal.json',dict(media=proposals,content_updates=content_updates,issues=issues,source_stable=stable))
    if issues or not stable:
        write_json(batch/'summary.json',dict(applied=False,issues=len(issues),source_stable=stable))
        raise RuntimeError('存在未通过项或源状态变化，未写任何正式记录；详见 proposal.json')
    result_updates=[];snapshot_updates=0
    if args.apply:
        if args.max_items:
            raise ValueError('有界预览不能写入正式记录')
        shutil.copy2(record.path,batch/'scan-before.jsonl')
        for row in proposals:
            snapshot=Path(row['snapshot']);baseline=read_snapshot(snapshot,strict=True,required=True)
            media=Path(row['path']);stat=media.stat()
            stamp=dict(path=str(media.resolve()),size=stat.st_size,mtime_ns=stat.st_mtime_ns,dev=stat.st_dev,ino=stat.st_ino)
            if any(baseline.get(k)!=v for k,v in stamp.items()):
                backup=batch/'snapshots-before'/snapshot.name;backup.parent.mkdir(exist_ok=True)
                shutil.copy2(snapshot,backup)
                verified_digest(media,row['identity'],snapshot,sha,exact=True,known_digest=row['sha256'])
                if prefix_digest(snapshot,backup.stat().st_size)!=sha(backup):
                    raise RuntimeError('验收快照原字节前缀变化')
                snapshot_updates+=1
            old=record.results[row['mid']]
            if old.get('detail')!=row['path']:
                result_updates.append({**old,'detail':row['path'],'naming_revision':3})
        events=result_updates+[dict(kind='content_file',**row) for row in content_updates]
        record.append(events)
    fresh=ScanRecord(record.path)
    outside=set(original_results)-wanted
    checks=dict(config_unchanged=sha(config_file)==config_hash,
        original_scan_prefix_preserved=prefix_digest(record.path,before_size)==before_hash,
        excluded_and_other_results_unchanged=all(fresh.results[mid]==original_results[mid] for mid in outside),
        excluded_and_other_content_unchanged=all(fresh.content_files.get(mid)==value for mid,value in original_content.items() if mid not in wanted),
        media_and_text_files_unchanged=inventory(list(roots.values()))[1]==stamps)
    summary=dict(applied=args.apply,complete=not args.max_items,nonexcluded=len(wanted),verified_media=len(proposals),
        verified_bytes=verified_bytes,result_paths_updated=len(result_updates),content_paths_updated=len(content_updates) if args.apply else 0,
        snapshot_paths_updated=snapshot_updates,issues=0,protection=checks,batch=str(batch))
    write_json(batch/'summary.json',summary)
    if not all(checks.values()):
        raise RuntimeError('修复后保护核对未通过，保留当前记录与备份')
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--peer',required=True)
    parser.add_argument('--anchor',required=True)
    parser.add_argument('--exclude-mid',action='append',default=[])
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--max-items',type=int,default=0)
    args=parser.parse_args()
    if args.max_items<0 or (args.apply and args.max_items):
        parser.error('有界预览不能写入；调试数量不得为负数')
    execute(args)
