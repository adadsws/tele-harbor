"""单向合并已验收的暂存成员；真实冲突不覆盖，重复辅助文件可恢复归档。"""
import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .errors import LocalDataError
from .extra_files import inventory
from .failure_notes import registered_notes,registry_files,validate_failure_notes,retire_failure_note
from .file_moves import move_files_only,require_forward_storage_move


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def resolved_notes(root,record,index):
    """只计划归档已有完整原件的脚本说明，不碰用户 TXT 或未解决说明。"""
    media=[];removed=set()
    if not root.is_dir():
        return media,removed
    for registry in registry_files(root):
        validate_failure_notes(root,registries=[registry])
        active=registered_notes(registry.parent);resolved=[]
        for entry in active.values():
            files=index.get(entry['mid'],[])
            if (record.results.get(entry['mid'],{}).get('status') in {'downloaded','skipped','relocated'}
                    and len(files)==1 and files[0].is_file()):
                found=record.media.get(entry['mid'])
                if found and found.expected_size and files[0].stat().st_size!=found.expected_size:
                    continue
                media.append(registry.parent/entry['media']);resolved.append(entry)
                removed.add(registry.parent/entry['note'])
        if resolved and len(resolved)==len(active):
            removed.add(registry)
    return media,removed


def merge_staged_group(source: Path,target: Path,record,index,archive_root: Path) -> int:
    """先验证全部冲突，再归档已解决说明/相同辅助副本，最后移动新成员。"""
    require_forward_storage_move(source,target)
    files,stamps=inventory([source])
    for path in (target,*target.parents,archive_root,*archive_root.parents):
        if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
            raise LocalDataError('发布或归档路径包含链接/目录联接')
    old_notes,old_removed=resolved_notes(target,record,index)
    new_notes,new_removed=resolved_notes(source,record,index)
    recorded_content={Path(value) for value in getattr(record,'content_files',{}).values()}
    duplicates=[]
    for path in files:
        if path in new_removed:
            continue
        final=target/path.relative_to(source)
        if not final.exists() or final in old_removed:
            continue
        generated=(path.name=='段内清单.json' or path in recorded_content)
        if (not generated or not final.is_file() or final.is_symlink()
                or digest(path)!=digest(final)):
            raise LocalDataError(f'成品已有不同或不可合并的同名文件，未覆盖：{final}')
        duplicates.append((path,final,digest(path)))
    if inventory([source])[1]!=stamps:
        raise LocalDataError('发布前暂存文件发生变化，保留原位')
    for media in (*old_notes,*new_notes):
        retire_failure_note(media,archive_root)
    retired=archive_root/(datetime.now().strftime('duplicate-publish-%Y%m%d-%H%M%S-')+uuid4().hex)
    for path,final,expected in duplicates:
        if digest(path)!=expected or digest(final)!=expected:
            raise LocalDataError('发布前重复辅助文件变化，未覆盖')
        destination=retired/path.relative_to(source)
        destination.parent.mkdir(parents=True,exist_ok=True)
        with destination.with_name(destination.name+'.archive.json').open('x',encoding='utf-8') as stream:
            json.dump(dict(source=str(path),archive=str(destination),sha256=expected),stream,ensure_ascii=False)
        path.rename(destination)
    return move_files_only(source,target)
