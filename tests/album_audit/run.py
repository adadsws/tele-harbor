"""只读相册单位核对：当前两根/散落文件、记录、原验收证据及独立报告。"""
import csv
import hashlib
import json
import re
from collections import Counter,defaultdict
from datetime import datetime
from pathlib import Path

from telegg.extra_files import MEDIA_NAME,TEXT_NAME
from telegg.failure_notes import REGISTRY,LEGACY_REGISTRY,registered_notes
from telegg.local_config import CONFIG_FILE,load_paths
from telegg.resumable import verified_completed_file
from telegg.verification_manifest import read_snapshot
from matrix_harness.isolation import sha,write_json
from .model import COMPLETE,inventory,location,expected


def dump_csv(path,rows,fields):
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(rows)


def audit(root,max_files=0,*,paths=None,config_file=CONFIG_FILE):
    paths=paths or load_paths();root=root.resolve()
    batch=Path(__file__).resolve().parents[2]/'~outputs-intermediate/album-audit'/datetime.now().strftime('%Y%m%d-%H%M%S-%f');batch.mkdir(parents=True)
    protected={str(p):sha(p) for p in (config_file,*paths['scan_records'].glob('*.jsonl'))}
    records,media,texts,groups,by_mid=expected(paths)
    physical,issues,skipped=inventory(root);baseline_cache={};actual=defaultdict(list);text_actual=defaultdict(list)
    file_rows=[];counters=Counter();notes={};limited=0;processed=0
    by_size=defaultdict(list)
    for origin,entry in media.items():
        if entry['expected_size']:by_size[entry['expected_size']].append(origin)
    def issue(kind,path='',key=None,mid='',**extra):
        row=dict(type=kind,path=str(path),mid=mid,**extra)
        if key:row.update(peer=key[0],anchor=key[1],unit=key[2])
        issues.append(row)
    def baseline(key):
        if key not in baseline_cache:
            path=paths['partials']/key[0]/f'{key[1]}.verified.jsonl'
            # 只读取本轮已列举的安全参考文件，不沿引用进入归档或链接。
            try:baseline_cache[key]=read_snapshot(path,strict=True,required=True) if path in physical else None
            except RuntimeError:baseline_cache[key]=None
        return baseline_cache[key]
    for path in physical:
        if path.name in (REGISTRY,LEGACY_REGISTRY):
            try:
                for name,row in registered_notes(path.parent).items():notes[path.parent/name]=row
            except RuntimeError as error:issue('invalid_failure_registry',path,error_type=type(error).__name__)
    print(json.dumps(dict(batch=str(batch),physical_files=len(physical),expected_media=len(media),expected_units=len(groups),excluded_archives=len(skipped))),flush=True)
    for path,stamp in sorted(physical.items(),key=lambda item:str(item[0])):
        peer,anchor,unit=location(path,root);key=None;mid='';role='other';state='inventoried';digest=''
        if path in notes:
            note=notes[path];mid=note['mid'];role='failure_note'
            entry=media.get((peer,mid));key=entry['key'] if entry else (peer,anchor,unit)
            if sha(path)!=note['sha256']:issue('edited_failure_note',path,key,mid)
            counters['failure_notes']+=1
        elif path.name in (REGISTRY,LEGACY_REGISTRY) or path.name in ('段内清单.json','关联清单.json') or re.fullmatch(r'(?:段内清单|关联清单)\.v\d+\.json',path.name):
            role='helper';counters['helpers']+=1
            if path.suffix=='.json':
                try:json.loads(path.read_text(encoding='utf-8'))
                except (ValueError,OSError):issue('invalid_helper_json',path,(peer,anchor,unit))
        elif re.fullmatch(r'\d+(?:\.v\d+)?\.(?:part|(?:verified\.)?jsonl(?:\.torn-[0-9a-f]+)?)',path.name):
            role='partial_or_verification';counters['partial_and_reference_files']+=1
            mid=path.name.split('.',1)[0];entry=media.get((peer,mid));key=entry['key'] if entry else None
            if path.suffix=='.part':counters['partial_payloads']+=1
        else:
            name=MEDIA_NAME.match(path.name);text=TEXT_NAME.fullmatch(path.name)
            if name:
                mid=name[1]
                if not peer and len(by_mid.get(mid,[]))==1:peer=by_mid[mid][0]
                entry=media.get((peer,mid))
                if entry:
                    role='media';key=entry['key'];actual[(peer,mid)].append(path)
                    if max_files and processed>=max_files:state='not_checked_debug_limit';limited+=1
                    else:
                        processed+=1;snapshot=baseline((peer,mid));state='unverified'
                        if entry['expected_size'] and stamp[0]!=entry['expected_size']:
                            state='size_mismatch';issue(state,path,key,mid)
                        elif snapshot:
                            identity=snapshot['identity']
                            good_identity=str(identity.get('peer'))==peer and str(identity.get('mid'))==mid
                            if not good_identity:issue('snapshot_identity_mismatch',path,key,mid)
                            cached=good_identity and all(snapshot.get(k)==v for k,v in zip(('size','mtime_ns','dev','ino'),stamp))
                            if cached:state='cache_verified';digest=snapshot['sha256']
                            else:
                                digest=sha(path);counters['rehash_bytes']+=stamp[0]
                                state='sha_verified' if good_identity and digest==snapshot['sha256'] else 'sha_mismatch'
                                if state=='sha_mismatch':issue(state,path,key,mid)
                            if str(identity.get('id'))!=name[2]:issue('filename_identity_mismatch',path,key,mid)
                        else:
                            journal=paths['partials']/peer/f'{mid}.jsonl'
                            if journal in physical:
                                try:
                                    _,digest=verified_completed_file(path,journal,peer=peer,mid=mid)
                                    state='journal_verified';counters['rehash_bytes']+=stamp[0]
                                except (RuntimeError,ValueError,OSError):issue('journal_verification_failed',path,key,mid)
                            if state=='unverified':issue('no_valid_verification_evidence',path,key,mid)
                        counters[state]+=1
                        if Path(entry['result'].get('detail',''))!=path:issue('stale_result_path',path,key,mid,registered_path=entry['result'].get('detail',''))
                        if unit!=key[2] or anchor!=key[1] or peer!=key[0]:issue('layout_differs_from_record',path,key,mid,actual_anchor=anchor,actual_unit=unit)
                        if processed%500==0:
                            print(json.dumps(dict(media_checked=processed,cache_verified=counters['cache_verified'],rehash_bytes=counters['rehash_bytes'],issues=len(issues))),flush=True)
                elif not text or (peer,mid) not in texts:
                    role='unrecorded_media';issue(role,path,(peer,anchor,unit),mid)
            if role=='other' and text:
                mid=text[1];entry=texts.get((peer,mid))
                if entry:
                    role='text';key=entry['key'];text_actual[(peer,mid)].append(path)
                    digest=sha(path);expected_digest=hashlib.sha256(entry['part'][1].encode('utf-8')).hexdigest()
                    state='text_verified' if digest==expected_digest else 'text_modified'
                    if state=='text_modified':issue(state,path,key,mid)
                    if entry['path']!=path:issue('stale_content_path',path,key,mid,registered_path=str(entry['path']))
                    if unit!=key[2] or anchor!=key[1]:issue('text_layout_differs_from_record',path,key,mid,actual_anchor=anchor,actual_unit=unit)
                    counters[state]+=1
            if role=='other' and path.suffix=='.json' and '.messages' in path.parts:
                role='message_metadata';counters['message_metadata_files']+=1
            if role=='other' and unit and (not max_files or processed<max_files):
                candidates=[origin for origin in by_size.get(stamp[0],[]) if not peer or origin[0]==peer]
                if candidates:
                    digest=sha(path);matches=[];counters['rehash_bytes']+=stamp[0]
                    for origin in candidates:
                        snap=baseline(origin)
                        if snap and snap['sha256']==digest and str(snap['identity'].get('peer'))==origin[0] and str(snap['identity'].get('mid'))==origin[1]:matches.append(origin)
                    if len(matches)==1:
                        peer,mid=matches[0];entry=media[(peer,mid)];key=entry['key'];role='media';state='sha_verified_renamed'
                        actual[(peer,mid)].append(path);processed+=1;counters[state]+=1
                        issue('renamed_media_file',path,key,mid)
                        if Path(entry['result'].get('detail',''))!=path:issue('stale_result_path',path,key,mid,registered_path=entry['result'].get('detail',''))
                        if unit!=key[2] or anchor!=key[1]:issue('layout_differs_from_record',path,key,mid,actual_anchor=anchor,actual_unit=unit)
                    elif len(matches)>1:issue('ambiguous_original_identity',path,(peer,anchor,unit))
            if role=='other':issue('unrecognized_file',path,(peer,anchor,unit))
        if not key:key=(peer,anchor,unit)
        file_rows.append(dict(path=str(path),peer=peer,anchor=key[1],unit=key[2],mid=mid,role=role,state=state,size=stamp[0],sha256=digest))
    unit_rows={key:{**row,**dict(expected_media=0,record_completed=0,record_failed=0,record_unprocessed=0,actual_unique_media=0,
                    completed_missing=0,duplicates=0,text_expected=0,text_missing=0,issues=0)} for key,row in groups.items()}
    for (peer,mid),entry in media.items():
        row=unit_rows[entry['key']];row['expected_media']+=1;found=actual.get((peer,mid),[])
        row['record_completed']+=entry['status'] in COMPLETE;row['record_failed']+=entry['status']=='failed';row['record_unprocessed']+=entry['status']=='no_result'
        row['actual_unique_media']+=bool(found);row['duplicates']+=len(found)>1
        if len(found)>1:issue('duplicate_original',found[0],entry['key'],mid,copies=list(map(str,found)))
        if not found and entry['status'] in COMPLETE:
            row['completed_missing']+=1;issue('completed_original_missing',entry['result'].get('detail',''),entry['key'],mid)
    for key,entry in texts.items():
        row=unit_rows[entry['key']];row['text_expected']+=1
        if not text_actual.get(key):row['text_missing']+=1;issue('recorded_text_missing',entry['path'],entry['key'],entry['mid'])
    after,after_errors,_=inventory(root);issues.extend(after_errors)
    changed={path for path in physical.keys()|after.keys() if physical.get(path)!=after.get(path)}
    for path in changed:issue('changed_during_audit',path,location(path,root))
    issue_counts=Counter(row['type'] for row in issues)
    for row in issues:
        key=(row.get('peer',''),row.get('anchor',''),row.get('unit',''))
        if key not in unit_rows:unit_rows[key]=dict(peer=key[0],anchor=key[1],unit=key[2],expected_media=0,issues=0)
        unit_rows[key]['issues']+=1
    for key,row in unit_rows.items():
        if row.get('completed_missing') or row.get('text_missing') or row.get('duplicates') or row['issues']:row['status']='needs_review'
        elif row.get('record_failed') or row.get('record_unprocessed') or row.get('unprocessed_other') or row.get('failed_other'):row['status']='unfinished'
        else:row['status']='complete'
        if row.get('completed_missing') or row.get('text_missing'):row['content_status']='missing'
        elif row.get('record_failed') or row.get('record_unprocessed') or row.get('unprocessed_other') or row.get('failed_other'):row['content_status']='unfinished'
        else:row['content_status']='complete'
    location_only={'stale_result_path','stale_content_path','layout_differs_from_record','text_layout_differs_from_record','renamed_media_file'}
    for row in issues:
        key=(row.get('peer',''),row.get('anchor',''),row.get('unit',''))
        if row['type'] not in location_only and key in unit_rows and unit_rows[key]['content_status']=='complete':
            unit_rows[key]['content_status']='needs_review'
    records_unchanged=all(sha(Path(path))==digest for path,digest in protected.items())
    summary=dict(root=str(root),limited=bool(max_files),checked_media=processed,unchecked_debug_limit=limited,
        files=len(physical),units=len(unit_rows),unit_states=dict(Counter(x['status'] for x in unit_rows.values())),
        unit_content_states=dict(Counter(x['content_status'] for x in unit_rows.values())),
        physical_bytes=sum(stamp[0] for stamp in physical.values()),
        media_records=dict(total=len(media),completed=sum(x['status'] in COMPLETE for x in media.values()),
                           failed=sum(x['status']=='failed' for x in media.values()),
                           no_result=sum(x['status']=='no_result' for x in media.values())),
        units_with_physical_content=len({(row['peer'],row['anchor'],row['unit']) for row in file_rows if row['role'] in {'media','text','failure_note'}}),
        file_checks=dict(counters),issues=dict(issue_counts),archive_excluded=True,excluded_archive_roots=len(skipped),
        data_snapshot_unchanged=not changed,records_config_unchanged=records_unchanged,batch=str(batch))
    write_json(batch/'summary.json',summary);write_json(batch/'issues.json',issues);write_json(batch/'files.json',file_rows)
    fields=['peer','anchor','unit','status','content_status','expected_sources','expected_media','record_completed','record_failed','record_unprocessed','unprocessed_other','failed_other','actual_unique_media','completed_missing','duplicates','text_expected','text_missing','issues']
    dump_csv(batch/'逐单元检查.csv',unit_rows.values(),fields)
    dump_csv(batch/'逐文件检查.csv',file_rows,['path','peer','anchor','unit','mid','role','state','size','sha256'])
    dump_csv(batch/'问题清单.csv',issues,['type','path','peer','anchor','unit','mid','registered_path','actual_anchor','actual_unit'])
    dump_csv(batch/'已完成记录但当前缺件.csv',(x for x in issues if x['type']=='completed_original_missing'),['peer','anchor','unit','mid','path'])
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return summary
