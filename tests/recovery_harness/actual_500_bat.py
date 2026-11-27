"""真实失败原件的隔离 BAT 观察；不合成错误、不写正式根，只限定历史窗口。"""
import argparse
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from telegg.local_config import CONFIG_FILE,load_paths
from telegg.scan_record import ScanRecord
from telegg.layout import album_folder
from telegg.failure_notes import REGISTRY,LEGACY_REGISTRY,registered_notes
from live_test_policy import assert_live_test_allowed
from check_all_modes_evidence import check_journal
from matrix_harness.execution import run_bat
from matrix_harness.isolation import sha,sync_code,write_json


HOOK='''
import os,json,io,builtins
from pathlib import Path
import telegg.browser as browser
from telegg.diagnostics import detail
from telegg.errors import RemoteFileError
target=os.environ['TELEGG_ACTUAL_MID'];peer=int(os.environ['TELEGG_ACTUAL_PEER'])
upper=int(os.environ['TELEGG_ACTUAL_UPPER'])
formal=[Path(x) for x in json.loads(os.environ['TELEGG_ACTUAL_FORMAL'])]
case=browser.load_paths()
native_batch=browser.server_older_batch
async def bounded(page,p,offset):
    return await native_batch(page,p,upper+1 if p==peer and offset==(1<<32) else offset)
browser.server_older_batch=bounded
browser.resume_endpoint=lambda *_:upper
async def isolated_prefix(*_args,**_kwargs):
    # 仅限定样本选择，仍由生产迭代器读取真实相册及头像段边界。
    # 不把未复制的其他历史成员记为已复用，也不替换任何原件响应。
    return upper,0,0
browser.verify_resume_prefix=isolated_prefix
async def native_discover(page,url,item):
    return await browser.discover_media_server(page,int(browser.group_id(url)),item)
browser.discover_media=native_discover;browser.save_media=browser.save_media_server
native_fetch=browser.fetch_resume_part
async def observed(page,source,offset,limit):
    if source['mid']!=target:
        detail('ACTUAL500_UNEXPECTED_TRANSFER')
        raise RuntimeError('ACTUAL500_UNEXPECTED_TRANSFER')
    detail(f"ACTUAL500_PART_ATTEMPT mid={source['mid']} offset={offset}")
    try:return await native_fetch(page,source,offset,limit)
    except RemoteFileError as error:
        detail(f'ACTUAL500_REMOTE_ERROR code={error.code} type={error.error_type}')
        raise
browser.fetch_resume_part=observed
native_rename=os.rename
def guarded_rename(src,dst,*args,**kwargs):
    a,b=Path(src).absolute(),Path(dst).absolute()
    if any(a.is_relative_to(x) or b.is_relative_to(x) for x in formal):raise RuntimeError('ACTUAL500_FORMAL_WRITE')
    if a.is_relative_to(case['output']) and b.is_relative_to(case['staging']):raise RuntimeError('ACTUAL500_REVERSE_MOVE')
    return native_rename(src,dst,*args,**kwargs)
os.rename=guarded_rename
def wrap_open(native):
    def opening(file,*args,**kwargs):
        mode=kwargs.get('mode',args[0] if args else 'r')
        if isinstance(file,(str,bytes,os.PathLike)) and any(x in str(mode) for x in 'wax+'):
            path=Path(os.fsdecode(file)).absolute()
            if any(path.is_relative_to(x) for x in formal):raise RuntimeError('ACTUAL500_FORMAL_WRITE')
        return native(file,*args,**kwargs)
    return opening
builtins.open=wrap_open(builtins.open);io.open=wrap_open(io.open)
print('ACTUAL500_GUARDS_READY',flush=True)
'''


def walk(root):
    for folder,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=[d for d in dirs if d.casefold()!='~archive' and not (Path(folder)/d).is_symlink()
                 and not (hasattr(Path(folder)/d,'is_junction') and (Path(folder)/d).is_junction())]
        yield Path(folder),names


def failure_evidence(work,peer,mid):
    """按原件身份核对说明和断点，说明副本数不代表失败原件数。"""
    notes=[]
    for folder,names in walk(work/'tele'):
        if not any(name in names for name in (REGISTRY,LEGACY_REGISTRY)):continue
        for name,row in registered_notes(folder).items():
            if row['mid']==mid:
                file=folder/name
                notes.append(dict(path=str(file),sha_matches=file.is_file() and sha(file)==row['sha256'],
                                  root='downloaded' if file.is_relative_to(work/'tele/downloaded') else 'staging'))
    part=work/'tele/downloading/partials'/peer/f'{mid}.part';journal=part.with_suffix('.jsonl')
    rows=[json.loads(line) for line in journal.read_text(encoding='utf-8').splitlines()]
    return dict(notes=notes,part_bytes=part.stat().st_size,
                committed_chunks=sum(row['kind']=='chunk' for row in rows),expected_bytes=rows[0]['size'])


def execute(args):
    project=Path(__file__).resolve().parents[2];paths=load_paths();manager=paths['output'].parent
    runtime=args.runtime.resolve()
    if not runtime.is_relative_to(project/'~temp') or not (runtime/'.venv-browser/Scripts/python.exe').is_file():
        raise ValueError('需要已有项目隔离运行副本及 Python 环境')
    hook=runtime/'src/sitecustomize.py';previous=hook.read_text(encoding='utf-8')
    if 'ACTUAL500_GUARDS_READY' in previous or 'TELEGG_NO_REVERSE_TEST_BEGIN' in previous:raise ValueError('隔离注入有残留或正在运行，未叠加')
    sync_code(project,runtime)
    batch=project/'~outputs-intermediate/actual-500-bat'/datetime.now().strftime('%Y%m%d-%H%M%S-%f');batch.mkdir(parents=True)
    before={str(x):sha(x) for x in (CONFIG_FILE,*paths['scan_records'].glob('*.jsonl'))}
    targets=[]
    for file in paths['scan_records'].glob('*.jsonl'):
        record=ScanRecord(file)
        for mid,value in record.results.items():
            if value['status']=='failed' and '500' in value.get('detail','') and 'UNKNOWN' in value.get('detail',''):
                assert_live_test_allowed(file.stem,mid)
                found=record.media[mid];item=record.messages[found.source_mid]
                targets.append((record,mid,item))
    if len(targets)!=2:raise ValueError('当前持续 500 目标数不等于预期两件，未启动')
    if getattr(args,'target_mid',None):
        targets=[target for target in targets if target[1]==args.target_mid]
        if len(targets)!=1:raise ValueError('定向实测身份未唯一匹配，未启动')
    folders={}
    for folder,names in walk(manager):
        for record,mid,item in targets:
            if folder.name==album_folder(item) and any(p.name.endswith(f' [{record.path.stem}]') for p in folder.parents):
                folders.setdefault((record.path.stem,mid),[]).append(folder)
    (batch/'hook-before.py').write_text(previous,encoding='utf-8')
    previous_env={key:os.environ.get(key) for key in ('TELEGG_ACTUAL_MID','TELEGG_ACTUAL_PEER','TELEGG_ACTUAL_FORMAL','TELEGG_ACTUAL_UPPER')}
    results=[];print(json.dumps(dict(batch=str(batch),targets=len(targets))),flush=True)
    try:
        for number,(record,mid,item) in enumerate(targets,1):
            work=batch/f'case-{number}';work.mkdir();peer=record.path.stem
            def remap(path):
                if path.is_relative_to(manager):return work/'tele'/path.relative_to(manager)
                state=paths['scan_records'].parent
                if path.is_relative_to(state/'messages'):return work/'messages'/path.relative_to(state/'messages')
                return path
            references={};segments=set()
            for folder in folders.get((peer,mid),[]):
                for source in folder.rglob('*'):
                    if source.is_symlink() or (hasattr(source,'is_junction') and source.is_junction()):raise ValueError('目标相册含链接')
                    if source.is_file():
                        dest=remap(source);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,dest)
                segments.add(folder.parent)
            for segment in segments:
                for source in (segment/'段内清单.json',segment.parent/'关联清单.json'):
                    if source.is_file():dest=remap(source);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,dest)
            for part in item.parts:
                member=part[0]
                for suffix in ('jsonl','verified.jsonl','part'):
                    source=paths['partials']/peer/f'{member}.{suffix}'
                    if source.is_file():dest=remap(source);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,dest)
                content=record.content_files.get(member)
                if content and Path(content).is_file():
                    source=Path(content);dest=remap(source)
                    if dest==source:raise ValueError('内容路径不在授权配置根内')
                    dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,dest)
                value=record.results.get(member,{})
                if member!=mid and value.get('status') in {'downloaded','skipped','relocated'}:
                    source=Path(value['detail']);dest=remap(source)
                    if not dest.is_file():raise ValueError('相册完成成员位置已变化，需先按独立检查结果确认')
                    references[member]=(dest,sha(dest))
            scan=work/'scans'/record.path.name;scan.parent.mkdir()
            rows=[]
            for line in record.path.read_text(encoding='utf-8').splitlines():
                row=json.loads(line);field='detail' if row['kind']=='result' else 'path'
                value=row.get(field)
                if isinstance(value,str) and Path(value).is_absolute():row[field]=str(remap(Path(value)))
                rows.append(row)
            scan.write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in rows),encoding='utf-8')
            config={key:str(work/'tele'/paths[key].relative_to(manager)) for key in ('output','staging','partials')}
            config.update(scan_records=str(scan.parent),chrome_profile=str(args.profile.resolve()),test_artifacts=str(work/'tests'),groups=[peer])
            write_json(runtime/'config/config.local.json',config)
            assert all(Path(config[key]).is_relative_to(work) for key in ('output','staging','partials','scan_records'))
            os.environ.update(TELEGG_ACTUAL_MID=mid,TELEGG_ACTUAL_PEER=peer,
                TELEGG_ACTUAL_UPPER=str(max(int(part[0]) for part in item.parts)),
                TELEGG_ACTUAL_FORMAL=json.dumps([str(paths[key]) for key in ('output','staging','partials','scan_records','chrome_profile')]+[str(CONFIG_FILE)]))
            hook.write_text(HOOK,encoding='utf-8');old_logs=set((runtime/'~temp/logs').glob('telegg-*.log'))
            run=run_bat(runtime,batch/f'case-{number}.log',peer,'fast',{mid},timeout=240)
            console=run.pop('_console');fresh=ScanRecord(scan)
            diagnostics='\n'.join(f.read_text(encoding='utf-8') for f in set((runtime/'~temp/logs').glob('telegg-*.log'))-old_logs)
            controls=all(file.is_file() and sha(file)==digest and fresh.results[key]['detail']==str(file) for key,(file,digest) in references.items())
            errors=re.findall(r'ACTUAL500_REMOTE_ERROR code=(\d+) type=([A-Z0-9_]+)',diagnostics)
            recovered=False
            if fresh.results[mid]['status'] in {'downloaded','skipped','relocated'}:
                recovered=check_journal(Path(fresh.results[mid]['detail']),Path(config['partials'])/peer/f'{mid}.jsonl',mid)
            result=dict(case=number,peer=peer,mid=mid,run=run,actual_part_attempts=diagnostics.count('ACTUAL500_PART_ATTEMPT'),
                remote_errors=errors,final_status=fresh.results[mid]['status'],completed_controls=len(references),controls_unchanged=controls,
                reverse_move='ACTUAL500_REVERSE_MOVE' in diagnostics,unexpected_transfer='ACTUAL500_UNEXPECTED_TRANSFER' in diagnostics,
                formal_write='ACTUAL500_FORMAL_WRITE' in diagnostics or 'ACTUAL500_FORMAL_WRITE' in console,
                recovered_in_isolated_case=recovered,
                observed=bool('ACTUAL500_GUARDS_READY' in console and (errors or recovered) and controls and run['stop'] is None))
            if fresh.results[mid]['status']=='failed':result['failure_evidence']=failure_evidence(work,peer,mid)
            results.append(result);write_json(batch/'results.json',results);print(json.dumps(result),flush=True)
    finally:
        hook.write_text(previous,encoding='utf-8')
        for key,value in previous_env.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value
    protection=all(sha(Path(path))==digest for path,digest in before.items())
    summary=dict(cases=len(results),expected_cases=len(targets),formal_config_records_unchanged=protection,results=results)
    write_json(batch/'summary.json',summary)
    return 0 if protection and len(results)==len(targets) and all(x['observed'] and not x['formal_write'] and not x['reverse_move'] and not x['unexpected_transfer'] for x in results) else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,required=True);parser.add_argument('--profile',type=Path,required=True)
    parser.add_argument('--target-mid',help='只复测当前两个持续 500 身份中的指定一件')
    parser.add_argument('--run',action='store_true');args=parser.parse_args()
    if args.run:raise SystemExit(execute(args))
    parser.print_help()
