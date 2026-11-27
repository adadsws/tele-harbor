"""构造只读文件/记录模型；归档、链接不进入有效文件集合。"""
import os
import re
from collections import defaultdict
from pathlib import Path

from telegg.layout import grouped,destination
from telegg.reply_groups import linked_group_names,parent_for
from telegg.scan_record import ScanRecord
from telegg.content_types import DOWNLOADABLE

UNIT=re.compile(r'^\d{4}-\d{2}-\d{2}-(?:g\d+(?:后)?|首个group前)$')
ANCHOR=re.compile(r'^\[From_\d{4}-\d{2}-\d{2}-m(\d+)\]$')
PEER=re.compile(r' \[(-\d+)\]$')
COMPLETE={'downloaded','skipped','relocated'}


def inventory(root):
    """在进入目录前排除归档和链接，只返回元数据，未知文件不读正文。"""
    files={};issues=[];skipped=[]
    def failed(error):issues.append(dict(path=str(error.filename),type='inventory_error',error_type=type(error).__name__))
    for folder,dirs,names in os.walk(root,followlinks=False,onerror=failed):
        parent=Path(folder);kept=[]
        for name in dirs:
            path=parent/name
            if name.casefold()=='~archive':skipped.append(str(path));continue
            if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
                issues.append(dict(path=str(path),type='directory_link_skipped'));continue
            kept.append(name)
        dirs[:]=kept
        for name in names:
            path=parent/name
            try:
                if path.is_symlink():issues.append(dict(path=str(path),type='file_link_skipped'));continue
                stat=path.stat()
                if not path.is_file():issues.append(dict(path=str(path),type='not_regular'));continue
                files[path]=(stat.st_size,stat.st_mtime_ns,stat.st_dev,stat.st_ino)
            except OSError as error:failed(error)
    return files,issues,skipped


def location(path,root):
    peer=anchor=unit=''
    for parent in path.parents:
        if not parent.is_relative_to(root):break
        if not unit and UNIT.fullmatch(parent.name):unit=parent.name
        match=ANCHOR.fullmatch(parent.name)
        if not anchor and match:anchor=match[1]
        match=PEER.search(parent.name)
        if not peer and match:peer=match[1]
        if not peer and parent.name.startswith('-') and parent.name[1:].isdigit():peer=parent.name
    return peer,anchor,unit


def expected(paths):
    records={};media={};texts={};groups={};by_mid=defaultdict(list)
    for file in sorted(paths['scan_records'].glob('*.jsonl')):
        record=ScanRecord(file);peer=file.stem;records[peer]=record
        links=linked_group_names(record)
        for anchor,batch in grouped(record.ordered_messages()):
            for item in batch:
                context=record.standalone_contexts.get(item.mid)
                folder=destination(parent_for(Path('/virtual'),anchor,links),anchor,batch,item,standalone=context)
                key=(peer,anchor.mid,folder.name)
                group=groups.setdefault(key,dict(peer=peer,anchor=anchor.mid,unit=folder.name,expected_sources=0,unprocessed_other=0,failed_other=0))
                types=dict(item.content_types)
                for part in item.parts:
                    mid=part[0];status=record.results.get(mid,{}).get('status','no_result')
                    entry=dict(peer=peer,mid=mid,key=key,status=status,result=record.results.get(mid,{}),part=part,item=item)
                    kind=types.get(mid)
                    group['expected_sources']+=1
                    if kind not in DOWNLOADABLE and mid not in record.media:
                        group['unprocessed_other']+=status=='no_result';group['failed_other']+=status=='failed'
                    if kind in DOWNLOADABLE or mid in record.media:
                        found=record.media.get(mid)
                        media[(peer,mid)]={**entry,'expected_size':found.expected_size if found else None,'index':found.index if found else None}
                        by_mid[mid].append(peer)
                    value=record.content_files.get(mid)
                    if value and Path(value).suffix.lower()=='.txt':texts[(peer,mid)]={**entry,'path':Path(value)}
    return records,media,texts,groups,by_mid
