"""只读核对记录与暂存/断点；成品根仅作字符串排除，不访问其目录或文件。"""
import argparse
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from telegg.extra_files import inventory, MEDIA_NAME
from telegg.content_types import DOWNLOADABLE
from telegg.failure_notes import REGISTRY, LEGACY_REGISTRY, validate_failure_notes
from telegg.local_config import load_paths
from telegg.resumable import PartialFile, verified_completed_file
from telegg.scan_record import ScanRecord
from telegg.verification_manifest import read_snapshot
from matrix_harness.isolation import write_json


def failure_category(detail):
    if '500' in detail and 'UNKNOWN' in detail:
        return '500 UNKNOWN'
    if 'TargetClosed' in detail:
        return 'TargetClosed'
    if any(word in detail for word in ('Timeout', '超时', '预算', '停止增长')):
        return 'timeout'
    return 'other'


def attachment_rows(record, peer):
    """每个原始附件一行；相册泡泡、重复 result、文字保存不增加文件数。"""
    mids=set(record.media)|{mid for mid,value in record.source_messages.items()
                           if value.get('content_type') in DOWNLOADABLE}
    rows=[]
    for mid in sorted(mids,key=int):
        result=record.results.get(mid,{})
        raw=result.get('status','no_result')
        state=('completed' if raw in {'downloaded','skipped','relocated'} else
               'failed' if raw=='failed' else 'not_processed' if raw=='no_result' else 'unclassified')
        rows.append(dict(peer=peer,mid=mid,state=state,record_status=raw,
            category=failure_category(result.get('detail','')) if raw=='failed' else '',
            attachment_discovered=mid in record.media))
    return rows


def records_only():
    """只读扫描记录；不盘点、stat 或读取任何下载数据文件。"""
    paths=load_paths()
    batch=Path(__file__).resolve().parents[1]/'~outputs-intermediate/local-state-audit'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    batch.mkdir(parents=True)
    rows=[]
    for file in sorted(paths['scan_records'].glob('*.jsonl')):
        rows.extend(attachment_rows(ScanRecord(file),file.stem))
    counts=Counter(row['state'] for row in rows)
    summary=dict(unit='original_attachment_per_peer_and_mid',total=len(rows),states=dict(counts),
        binary=dict(downloaded=counts['completed'],not_downloaded=len(rows)-counts['completed']),
        failed_categories=dict(Counter(row['category'] for row in rows if row['state']=='failed')),
        local_download_files_inspected=False,batch=str(batch))
    write_json(batch/'attachment-summary.json',summary)
    with (batch/'attachment-states.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=['peer','mid','state','record_status','category','attachment_discovered'])
        writer.writeheader();writer.writerows(rows)
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return summary


def run(max_files=0):
    paths=load_paths()
    # 配置沿用路径规范化；成品根不参与枚举或文件读取，盘点不跟随链接。
    output=paths['output'].absolute()
    roots=[paths[key].absolute() for key in ('staging','partials')]
    if any(root.is_relative_to(output) or output.is_relative_to(root) for root in roots):
        raise ValueError('检查根与排除的成品根存在包含关系')
    batch=Path(__file__).resolve().parents[1]/'~outputs-intermediate/local-state-audit'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    batch.mkdir(parents=True)
    records={}; summaries=[]; registered={}; failed=[]
    for file in sorted(paths['scan_records'].glob('*.jsonl')):
        record=ScanRecord(file); records[file.stem]=record
        summaries.append(dict(peer=file.stem,source_messages=len(record.source_messages),
            media_discovered=len(record.media),statuses=dict(Counter(v['status'] for v in record.results.values())),
            source_without_result=len(record.source_messages.keys()-record.results.keys()),
            media_without_result=len(record.media.keys()-record.results.keys())))
        for mid,value in record.results.items():
            if value['status']=='failed':
                failed.append(dict(peer=file.stem,mid=mid,category=failure_category(value.get('detail',''))))
            if value['status'] in {'downloaded','skipped','relocated'} and value.get('detail'):
                path=Path(value['detail']).absolute()
                if path.is_relative_to(roots[0]):
                    registered[path]=(file.stem,mid)
    write_json(batch/'records.json',dict(groups=summaries,failed=failed))
    files,before=inventory(roots)
    counters=Counter(files=len(files),bytes=sum(stamp[0] for stamp in before.values()))
    missing=[str(path) for path in registered if path not in before]
    rows=[]; checked=0
    for path in files:
        relative=path.relative_to(roots[0] if path.is_relative_to(roots[0]) else roots[1])
        row=dict(path=str(path),bytes=before[path][0])
        operation=None
        if path in registered:
            peer,mid=registered[path]
            def complete(path=path,peer=peer,mid=mid):
                journal=roots[1]/peer/f'{mid}.jsonl'
                size,digest=verified_completed_file(path,journal,peer=peer,mid=mid)
                snapshot=read_snapshot(roots[1]/peer/f'{mid}.verified.jsonl',strict=True,required=True)
                if snapshot['identity'].get('mid')!=mid or str(snapshot['identity'].get('peer'))!=peer or snapshot['size']!=size or snapshot['sha256']!=digest:
                    raise ValueError('文件与独立验收快照不符')
                row.update(sha256=digest)
            operation=complete; row['kind']='registered_media'
        elif path.suffix=='.part' and path.is_relative_to(roots[1]):
            def partial(path=path):
                header=json.loads(path.with_suffix('.jsonl').read_text(encoding='utf-8').splitlines()[0])
                item=PartialFile(path.parent,path.stem,header['identity'],header['size'])
                row['committed']=item.open(readonly=True)
                row['uncommitted_tail']=path.stat().st_size-row['committed']
            operation=partial; row['kind']='partial'
        elif path.name in (REGISTRY,LEGACY_REGISTRY) and path.is_relative_to(roots[0]):
            operation=lambda path=path:validate_failure_notes(path.parent,registries=[path])
            row['kind']='failure_notes'
        elif path.is_relative_to(roots[0]):
            if MEDIA_NAME.match(path.name) and path.suffix.lower()!='.txt':
                row.update(kind='unregistered_media',status='no_registered_path_baseline')
            else:
                row.update(kind='text_or_helper',status='inventoried_only')
        else:
            counters['metadata_files']+=1
            continue
        if operation:
            if max_files and checked>=max_files:
                row['status']='debug_limit'
            else:
                try:
                    operation(); row['status']='verified'
                except Exception as exc:
                    row.update(status='issue',error_type=type(exc).__name__,error=str(exc))
                checked+=1
        rows.append(row)
        if checked and checked%250==0:
            print(json.dumps(dict(checked=checked,total_bytes=counters['bytes'])),flush=True)
    _,after=inventory(roots)
    for row in rows:
        path=Path(row['path'])
        if before.get(path)!=after.get(path):
            row['status']='changed_during_check'
    counters.update(row['status'] for row in rows)
    result=dict(records_only=True,excluded_root=str(output),checked_roots=list(map(str,roots)),
        groups=summaries,failed_categories=dict(Counter(v['category'] for v in failed)),
        file_results=dict(counters),registered_paths_missing_in_staging=len(missing),
        directory_snapshot_unchanged=before==after,limited=bool(max_files),
        server_check='not_run',record_snapshot='taken_before_file_check',batch=str(batch))
    write_json(batch/'files.json',rows)
    write_json(batch/'missing-staging-paths.json',missing)
    write_json(batch/'summary.json',result)
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true')
    parser.add_argument('--max-files',type=int,default=0)
    parser.add_argument('--records-only',action='store_true',help='按原始附件逐文件统计，不访问下载数据文件')
    args=parser.parse_args()
    if args.max_files<0:
        parser.error('调试数量不得为负数')
    if args.run:
        records_only() if args.records_only else run(args.max_files)
    else:
        parser.print_help()
