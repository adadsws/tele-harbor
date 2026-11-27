"""以真实已移动 TXT 的隔离副本验证快速模式；不改用户记录或整理目录。"""
import argparse
import hashlib
import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from telegg.extra_files import TEXT_NAME
from telegg.local_config import CONFIG_FILE,load_paths
from telegg.scan_record import ScanRecord
from live_test_policy import assert_live_test_allowed
from matrix_harness.execution import run_bat
from matrix_harness.isolation import sha,sync_code,write_json
from .actual_500_bat import HOOK,walk


def execute(args):
    project=Path(__file__).resolve().parents[2];paths=load_paths();manager=paths['output'].parent
    runtime=args.runtime.resolve()
    if not runtime.is_relative_to(project/'~temp'):raise ValueError('需要项目内隔离运行副本')
    hook=runtime/'src/sitecustomize.py';previous=hook.read_text(encoding='utf-8')
    if 'ACTUAL500_GUARDS_READY' in previous:raise ValueError('有运行中或残留的注入，不叠加')
    record=ScanRecord(paths['scan_records']/f'{args.peer}.jsonl');source=record.source_messages[args.mid]
    if source['content_type']!='text' or source['has_media']:raise ValueError('只验证纯文字消息')
    assert_live_test_allowed(args.peer,args.mid)
    old=Path(record.content_files[args.mid])
    if old.exists() or record.results[args.mid]['status']!='saved_content':raise ValueError('需要旧路径失效的完成记录')
    expected=hashlib.sha256(source['text'].encode('utf-8')).hexdigest();matches=[]
    for folder,names in walk(manager):
        if not any(parent.name.endswith(f' [{args.peer}]') for parent in (folder,*folder.parents)):continue
        for name in names:
            match=TEXT_NAME.fullmatch(name);file=folder/name
            if match and match[1]==args.mid and sha(file)==expected:matches.append(file)
    if len(matches)!=1:raise ValueError('实际已移动 TXT 未唯一匹配，不运行')
    actual=matches[0];before={str(p):sha(p) for p in (CONFIG_FILE,record.path,actual)}
    batch=project/'~outputs-intermediate/cmd-summary-text'/datetime.now().strftime('%Y%m%d-%H%M%S-%f');batch.mkdir(parents=True)
    work=batch/'case';work.mkdir()
    def remap(path):
        if path.is_relative_to(manager):return work/'tele'/path.relative_to(manager)
        state=paths['scan_records'].parent
        if path.is_relative_to(state):return work/'state'/path.relative_to(state)
        return path
    dest=remap(actual);dest.parent.mkdir(parents=True);shutil.copy2(actual,dest)
    scan=work/'scans'/record.path.name;scan.parent.mkdir();rows=[]
    for line in record.path.read_text(encoding='utf-8').splitlines():
        row=json.loads(line);field='detail' if row['kind']=='result' else 'path';value=row.get(field)
        if isinstance(value,str) and Path(value).is_absolute():row[field]=str(remap(Path(value)))
        rows.append(row)
    scan.write_text(''.join(json.dumps(row,ensure_ascii=False)+'\n' for row in rows),encoding='utf-8')
    config={key:str(work/'tele'/paths[key].relative_to(manager)) for key in ('output','staging','partials')}
    config.update(scan_records=str(scan.parent),chrome_profile=str(args.profile.resolve()),test_artifacts=str(work/'tests'),groups=[args.peer])
    sync_code(project,runtime);write_json(runtime/'config/config.local.json',config)
    env=dict(TELEGG_ACTUAL_MID=args.mid,TELEGG_ACTUAL_PEER=args.peer,TELEGG_ACTUAL_UPPER=args.mid,
             TELEGG_ACTUAL_FORMAL=json.dumps([str(paths[key]) for key in ('output','staging','partials','chrome_profile')]+[str(paths['scan_records'].parent),str(CONFIG_FILE)]))
    previous_env={key:os.environ.get(key) for key in env}
    try:
        os.environ.update(env);hook.write_text(HOOK,encoding='utf-8')
        run=run_bat(runtime,batch/'bat.log',args.peer,'fast',set(),timeout=180)
    finally:
        hook.write_text(previous,encoding='utf-8')
        for key,value in previous_env.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value
    console=run.pop('_console');formal_unchanged=all(sha(Path(p))==digest for p,digest in before.items())
    segment_shells=[];empty_dirs=[]
    for folder,names in walk(work/'tele'):
        if not any(folder.iterdir()):empty_dirs.append(str(folder))
        if folder.name.startswith('[From_'):
            content=[file for child,child_names in walk(folder) for name in child_names
                     if (file:=child/name).parent!=folder or file.name!='段内清单.json']
            if not content:segment_shells.append(str(folder))
    result=dict(batch=str(batch),run=run,formal_unchanged=formal_unchanged,
                moved_text_unchanged=dest.is_file() and sha(dest)==expected,
                old_path_still_missing=not remap(old).exists(),
                no_transfer='[传输]' not in console,
                no_false_verification_failure='[消息核验未完成]' not in console,
                zero_issues='消息未完成 0 条' in console and '其他异常 0 项' in console,
                guards_ready='ACTUAL500_GUARDS_READY' in console)
    result.update(no_segment_shells=not segment_shells,no_empty_dirs=not empty_dirs,
                  segment_shells=segment_shells,empty_dirs=empty_dirs)
    result['passed']=all(result[key] for key in ('formal_unchanged','moved_text_unchanged','old_path_still_missing','no_transfer','no_false_verification_failure','zero_issues','guards_ready','no_segment_shells','no_empty_dirs')) and run['exit']==0 and run['stop'] is None
    write_json(batch/'result.json',result);print(json.dumps(result,ensure_ascii=False),flush=True)
    return 0 if result['passed'] else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,required=True);parser.add_argument('--profile',type=Path,required=True)
    parser.add_argument('--peer',required=True);parser.add_argument('--mid',required=True);parser.add_argument('--run',action='store_true')
    args=parser.parse_args()
    if args.run:raise SystemExit(execute(args))
    parser.print_help()
