"""用既有真实媒体基线运行 BAT，验证补缺成功/失败均不把成品搬回暂存。"""
import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from telegg.local_config import CONFIG_FILE,load_paths
from telegg.scan_record import ScanRecord
from live_test_policy import assert_live_test_allowed
from check_all_modes_evidence import check_journal
from matrix_harness.execution import run_bat
from matrix_harness.fixtures import hold,clear_completion
from matrix_harness.isolation import copy_case,configure,sync_code,sha,write_json,protected_state


HOOK='''
# TELEGG_NO_REVERSE_TEST_BEGIN
import os
import builtins,io,json
from pathlib import Path
from telegg.errors import RemoteFileError
from telegg.diagnostics import detail
mode=os.environ['TELEGG_DIRECTION_MODE']
target=os.environ['TELEGG_DIRECTION_MID']
paths=browser.load_paths()
formal=[Path(value) for value in json.loads(os.environ['TELEGG_DIRECTION_FORMAL'])]
def guarded_open(original):
    def opening(file,*args,**kwargs):
        mode=kwargs.get('mode',args[0] if args else 'r')
        if isinstance(file,(str,bytes,os.PathLike)) and any(c in str(mode) for c in 'wax+'):
            path=Path(os.fsdecode(file)).absolute()
            if any(path.is_relative_to(root) for root in formal):
                raise RuntimeError('FORMAL_WRITE_ATTEMPT')
        return original(file,*args,**kwargs)
    return opening
builtins.open=guarded_open(builtins.open)
io.open=guarded_open(io.open)
old_rename=os.rename
def guarded_rename(src,dst,*args,**kwargs):
    source=Path(src).absolute();dest=Path(dst).absolute()
    if any(source.is_relative_to(root) or dest.is_relative_to(root) for root in formal):
        raise RuntimeError('FORMAL_WRITE_ATTEMPT')
    if source.is_relative_to(paths['output']) and dest.is_relative_to(paths['staging']):
        detail('REVERSE_MOVE_ATTEMPT')
        raise RuntimeError('REVERSE_MOVE_ATTEMPT')
    return old_rename(src,dst,*args,**kwargs)
os.rename=guarded_rename
old_fetch=browser.fetch_resume_part
async def restricted_fetch(page,source,offset,limit):
    if source['mid']!=target:
        detail('UNEXPECTED_EXISTING_DOWNLOAD')
        raise RuntimeError('UNEXPECTED_EXISTING_DOWNLOAD')
    if mode=='persistent':
        detail('DIRECTION_SYNTHETIC_500')
        raise RemoteFileError(500,'SYNTHETIC_TEST')
    return await old_fetch(page,source,offset,limit)
browser.fetch_resume_part=restricted_fetch
print('DIRECTION_GUARDS_READY',flush=True)
# TELEGG_NO_REVERSE_TEST_END
'''


def execute(args):
    project=Path(__file__).resolve().parents[2];suite=args.suite.resolve()
    if not suite.is_relative_to((project/'~temp/live-matrix').resolve()):
        raise ValueError('必须使用项目内已验收的隔离基线')
    if not json.loads((suite/'baseline-result.json').read_text(encoding='utf-8'))['integrity_pass']:
        raise ValueError('基线没有完整性通过证据')
    baseline=suite/'baseline';runtime=suite/'runtime';sync_code(project,runtime)
    source_record=next((baseline/'scans').glob('*.jsonl'));peer=source_record.stem
    record=ScanRecord(source_record)
    originals={mid:Path(value['detail']) for mid,value in record.results.items()
               if value['status'] in {'downloaded','skipped','relocated'}}
    if len(originals)<2:raise ValueError('需要至少两个真实媒体')
    for mid in originals:assert_live_test_allowed(peer,mid)
    target=max(originals,key=lambda mid:originals[mid].stat().st_size)
    paths=load_paths();roots={'config':CONFIG_FILE,'scan_records':paths['scan_records']}
    protected=[CONFIG_FILE,*paths['scan_records'].glob('*.jsonl')]
    before=protected_state(roots,protected)
    batch=suite/('no-reverse-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'));batch.mkdir()
    write_json(batch/'source-before.json',before)
    hook=runtime/'src/sitecustomize.py';previous=hook.read_text(encoding='utf-8')
    if 'TELEGG_NO_REVERSE_TEST_BEGIN' in previous or 'DIRECTION_SYNTHETIC_500' in previous:
        raise ValueError('隔离注入尚未清理，拒绝重复叠加')
    (batch/'hook-before.py').write_text(previous,encoding='utf-8')
    hook.write_text(previous+HOOK,encoding='utf-8')
    old_env={key:os.environ.get(key) for key in ('TELEGG_DIRECTION_MODE','TELEGG_DIRECTION_MID','TELEGG_DIRECTION_FORMAL')};results=[]
    print(json.dumps(dict(batch=str(batch),files=len(originals))),flush=True)
    try:
        for mode in args.modes:
            for scenario in args.scenarios:
                work=batch/f'{mode}-{scenario}';copy_case(baseline,work,{})
                record_path=work/'scans'/source_record.name;current=ScanRecord(record_path)
                old_paths={mid:Path(current.results[mid]['detail']) for mid in originals}
                for path in (old_paths[target],work/'partials'/peer/f'{target}.jsonl',work/'partials'/peer/f'{target}.verified.jsonl'):
                    hold(work,path)
                clear_completion(record_path,target)
                current=ScanRecord(record_path);current.record_result(target,'failed',detail='isolated missing-file fixture')
                configured=configure(runtime,work,suite/'profile',peer)
                assert all(configured[key].is_relative_to(work.resolve()) for key in ('output','staging','partials','scan_records'))
                os.environ.update(TELEGG_DIRECTION_MODE=scenario,TELEGG_DIRECTION_MID=target)
                os.environ['TELEGG_DIRECTION_FORMAL']=json.dumps([str(paths[key]) for key in ('output','staging','partials','scan_records','chrome_profile')]+[str(CONFIG_FILE)])
                previous_logs=set((runtime/'~temp/logs').glob('telegg-*.log'))
                run=run_bat(runtime,batch/f'{mode}-{scenario}.log',peer,mode,{target},timeout=240)
                console=run.pop('_console');fresh=ScanRecord(record_path)
                diagnostics='\n'.join(p.read_text(encoding='utf-8') for p in set((runtime/'~temp/logs').glob('telegg-*.log'))-previous_logs)
                unchanged=all(old_paths[mid].is_file() and sha(old_paths[mid])==sha(originals[mid])
                    and fresh.results[mid]['detail']==str(old_paths[mid]) for mid in originals if mid!=target)
                if scenario=='success':
                    file=Path(fresh.results[target].get('detail',''))
                    outcome=file.is_relative_to(work/'output') and file.is_file() and sha(file)==sha(originals[target]) and check_journal(file,work/'partials'/peer/f'{target}.jsonl',target)
                    expected_exit=0
                else:
                    outcome=fresh.results[target]['status']=='failed' and not old_paths[target].exists()
                    expected_exit=1
                passed=bool(unchanged and outcome and run['exit']==expected_exit and run['stop'] is None
                    and run['normal_exit_logged'] and 'REVERSE_MOVE_ATTEMPT' not in diagnostics
                    and 'UNEXPECTED_EXISTING_DOWNLOAD' not in diagnostics
                    and 'FORMAL_WRITE_ATTEMPT' not in diagnostics and 'FORMAL_WRITE_ATTEMPT' not in console
                    and 'DIRECTION_GUARDS_READY' in console
                    and ('[下载] 新资源已开始' in console if scenario=='success' else diagnostics.count('DIRECTION_SYNTHETIC_500')==2))
                result=dict(mode=mode,scenario=scenario,run=run,existing_media_unchanged=unchanged,
                            target_behavior_pass=bool(outcome),passed=passed)
                results.append(result);write_json(batch/'results.json',results);print(json.dumps(result),flush=True)
                if not passed:break
            if results and not results[-1]['passed']:break
    finally:
        hook.write_text(previous,encoding='utf-8')
        for key,value in old_env.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value
        after=protected_state(roots,protected);write_json(batch/'source-after.json',after)
    protection=before==after;passed=len(results)==len(args.scenarios)*len(args.modes) and all(x['passed'] for x in results) and protection
    write_json(batch/'summary.json',dict(passed=passed,source_unchanged=protection,results=results))
    return 0 if passed else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite',type=Path,required=True)
    parser.add_argument('--modes',nargs='+',choices=('fast','exact'),default=['fast','exact'])
    parser.add_argument('--scenarios',nargs='+',choices=('success','persistent'),default=['success','persistent'])
    parser.add_argument('--run',action='store_true');args=parser.parse_args()
    if args.run:raise SystemExit(execute(args))
    parser.print_help()
