"""独立维护：核对生成清单后可恢复归档空壳，不接入下载入口或读取旧归档。"""
import argparse
import json
import os
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from album_audit.model import inventory
from matrix_harness.isolation import sha,write_json
from telegg.layout import grouped,group_folder
from telegg.local_config import CONFIG_FILE,load_paths
from telegg.scan_record import ScanRecord

SEGMENT=re.compile(r'^\[From_\d{4}-\d{2}-\d{2}-m\d+\]$')
PEER=re.compile(r' \[(-\d+)\]$')


def tree(root):
    nodes={};protected=set()
    if not root.exists():return nodes,{}
    def failed(error):raise error
    for current,dirs,names in os.walk(root,onerror=failed,followlinks=False):
        folder=Path(current)
        if any(name.casefold()=='~archive' for name in dirs):protected.add(folder)
        dirs[:]=[name for name in dirs if name.casefold()!='~archive']
        if any(p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction())
               for p in (folder,*(folder/name for name in dirs+names))):
            raise RuntimeError('当前数据树含链接，保留现场')
        nodes[folder]=(list(dirs),list(names))
    counts={}
    for folder,(dirs,names) in reversed(list(nodes.items())):
        counts[folder]=len(names)+sum(counts[folder/name] for name in dirs)+int(folder in protected)
    return nodes,counts


def known_manifests(scans):
    expected={}
    for path in scans.glob('*.jsonl'):
        record=ScanRecord(path)
        for anchor,batch in grouped(record.ordered_messages()):
            expected[(path.stem,group_folder(anchor))]={'items':[
                {'grouped_id':item.album_id or None,'message_ids':[part[0] for part in item.parts] or [item.mid]}
                for item in batch]}
    return expected


def shell_candidates(root,expected):
    nodes,counts=tree(root);plans=[];retained=[]
    for folder,(_dirs,names) in nodes.items():
        if not SEGMENT.fullmatch(folder.name) or names!=['段内清单.json'] or counts[folder]!=1:continue
        peer=next((m[1] for parent in folder.parents if (m:=PEER.search(parent.name))),None)
        manifest=folder/names[0]
        wanted=expected.get((peer,folder.name))
        encoded=(json.dumps(wanted,ensure_ascii=False,indent=2)+'\n').encode('utf-8') if wanted else None
        try:matches=manifest.read_bytes()==encoded
        except (ValueError,OSError):matches=False
        if not matches:retained.append(str(folder));continue
        plans.append(dict(source=str(folder),sha256=sha(manifest)))
    return plans,retained


def empty_trees(root):
    nodes,counts=tree(root)
    return [folder for folder in nodes if folder!=root and counts[folder]==0
            and (folder.parent==root or counts[folder.parent]>0)]


def execute(apply=False,*,paths=None,config_file=CONFIG_FILE):
    paths=paths or load_paths();roots={key:paths[key].resolve() for key in ('output','staging')}
    if roots['output']==roots['staging'] or any(a.is_relative_to(b) for a,b in ((roots['output'],roots['staging']),(roots['staging'],roots['output']))):
        raise ValueError('成品和暂存根必须独立')
    protected={str(p):sha(p) for p in (config_file,*paths['scan_records'].glob('*.jsonl'))}
    before={};plans=[];retained=[]
    expected=known_manifests(paths['scan_records'])
    for key,root in roots.items():
        files,errors,_=inventory(root) if root.exists() else ({},[],[])
        if errors:raise RuntimeError('数据盘点不完整，未执行归档')
        before.update(files)
        candidates,kept=shell_candidates(root,expected);retained.extend(kept)
        plans.extend(dict(row,root=key) for row in candidates)
    stamp=datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'-'+uuid4().hex[:8]
    report=Path(__file__).resolve().parents[1]/'~outputs-intermediate/segment-shell-cleanup'/stamp
    write_json(report/'plan.json',dict(plans=plans,retained_unconfirmed=retained,apply=apply))
    moved=[];empty_moved=[];removed=set();archive=roots['output'].parent/'~archive'/f'{stamp}-empty-segment-shells'
    if apply:
        for key,root in roots.items():
            current,errors,_=inventory(root) if root.exists() else ({},[],[])
            if errors or current!={p:stat for p,stat in before.items() if p.is_relative_to(root)}:
                raise RuntimeError('预检后目录内容发生变化，未执行归档')
        for row in plans:
            source=Path(row['source']);root=roots[row['root']]
            if not source.is_relative_to(root):raise RuntimeError('归档来源越界')
            _nodes,counts=tree(source);manifest=source/'段内清单.json'
            if counts[source]!=1 or sha(manifest)!=row['sha256']:raise RuntimeError('清单壳发生变化，已停止')
            dest=archive/'shells'/row['root']/source.relative_to(root)
            dest.parent.mkdir(parents=True,exist_ok=True)
            with (report/'moves.jsonl').open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(dict(source=str(source),destination=str(dest),sha256=row['sha256']),ensure_ascii=False)+'\n')
            source.rename(dest);removed.add(manifest);moved.append(dict(source=str(source),destination=str(dest)))
        for key,root in roots.items():
            for source in empty_trees(root):
                _nodes,counts=tree(source)
                if counts[source]:raise RuntimeError('空目录中出现新文件，已停止')
                dest=archive/'empty-trees'/key/source.relative_to(root);dest.parent.mkdir(parents=True,exist_ok=True)
                with (report/'moves.jsonl').open('a',encoding='utf-8') as stream:
                    stream.write(json.dumps(dict(source=str(source),destination=str(dest)),ensure_ascii=False)+'\n')
                source.rename(dest);empty_moved.append(dict(source=str(source),destination=str(dest)))
    after={}
    for root in roots.values():
        current,errors,_=inventory(root) if root.exists() else ({},[],[])
        if errors:raise RuntimeError('归档后盘点不完整')
        after.update(current)
    unchanged=after=={p:stat for p,stat in before.items() if p not in removed}
    records_unchanged=all(sha(Path(p))==digest for p,digest in protected.items())
    result=dict(report=str(report),apply=apply,planned_shells=len(plans),archived_shells=len(moved),
                archived_empty_trees=len(empty_moved),archive=str(archive) if moved or empty_moved else None,
                retained_unconfirmed=retained,other_files_unchanged=unchanged,records_config_unchanged=records_unchanged,
                moves=moved,empty_moves=empty_moved)
    write_json(report/'result.json',result);print(json.dumps(result,ensure_ascii=False),flush=True)
    if not unchanged or not records_unchanged:raise RuntimeError('原数据保护核对未通过，保留证据')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apply',action='store_true')
    args=parser.parse_args();execute(args.apply)
