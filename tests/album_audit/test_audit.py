"""相册审计反例：跨根/改名不误报丢失、重复和错位不遗漏、不读取归档。"""
import io
import json
import os
import shutil
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from telegg.content_archive import save_message_content,save_text_file
from telegg.failure_notes import write_failure_note
from telegg.errors import RemoteFileError
from telegg.layout import Message,destination
from telegg.resumable import PartialFile
from telegg.scan_record import ScanRecord,FoundMedia
from telegg.verification_manifest import verified_digest
from matrix_harness.isolation import sha
from .run import audit


class AlbumAuditTests(unittest.TestCase):
    def fixture(self):
        base=Path(__file__).resolve().parents[2]/'~temp/tests'/('album-audit-'+uuid.uuid4().hex);root=base/'tele'
        paths=dict(output=root/'downloaded',staging=root/'downloading/groups',partials=root/'downloading/partials',scan_records=base/'state/scans')
        config=base/'config.json';base.mkdir(parents=True);config.write_text('{}',encoding='utf-8')
        item=Message('101','',1700000000,2,(('101','',1700000000,True),('102','',1700000001,True)),
                     (('101','document'),('102','document')),album_id='700',sender_id='7')
        record=ScanRecord(paths['scan_records']/'-1.jsonl');record.record_scan([item],reached_oldest=True)
        record.record_discovered('101',[FoundMedia('101',1,'101',4),FoundMedia('101',2,'102',4)])
        folders={key:destination(paths[key]/'fixture [-1]',item,[item],item) for key in ('output','staging')}
        for f in folders.values():f.mkdir(parents=True)
        old=folders['staging']/'2023-11-15-m101_1_1001.bin'
        identity=dict(peer='-1',mid='101',kind='document',id='1001',dc=4,thumb='')
        partial=PartialFile(paths['partials']/'-1','101',identity,4);partial.open();partial.append(b'data');_,digest=partial.finalize(old)
        verified_digest(old,identity,paths['partials']/'-1'/'101.verified.jsonl',sha,known_digest=digest)
        record.record_result('101','downloaded',detail=str(old),naming_revision=3)
        record.record_result('102','failed',detail='500 UNKNOWN')
        for part in item.parts:record.record_content_file(part[0],save_message_content(base/'state/messages',item,part))
        moved=folders['output']/old.name;old.rename(moved)
        write_failure_note(folders['staging']/'2023-11-15-m102_2_1002.bin','102',4,RemoteFileError(500,'UNKNOWN'))
        excluded=root/'~archive'/'must-not-open.bin';excluded.parent.mkdir();excluded.write_bytes(b'data')
        return base,root,paths,config,record,folders,moved

    def run_audit(self,root,paths,config):
        with redirect_stdout(io.StringIO()):return audit(root,paths=paths,config_file=config)

    def test_moved_complete_file_and_failure_note_are_distinct_and_archive_is_not_read(self):
        base,root,paths,config,record,folders,moved=self.fixture();before=sha(record.path)
        real_open=io.open
        def guarded(file,*args,**kwargs):
            if isinstance(file,(str,Path)) and Path(file).is_relative_to(root/'~archive'):raise AssertionError('archive read')
            return real_open(file,*args,**kwargs)
        with patch('io.open',side_effect=guarded):summary=self.run_audit(root,paths,config)
        self.assertEqual(summary['file_checks']['cache_verified'],1)
        self.assertEqual(summary['file_checks']['failure_notes'],1)
        self.assertEqual(summary['issues'].get('completed_original_missing',0),0)
        self.assertEqual(summary['issues']['stale_result_path'],1)
        self.assertEqual(sha(record.path),before);self.assertTrue(summary['archive_excluded'])

    def test_duplicate_and_actual_missing_are_reported_without_repair(self):
        base,root,paths,config,record,folders,moved=self.fixture()
        shutil.copy2(moved,folders['staging']/moved.name)
        summary=self.run_audit(root,paths,config)
        self.assertEqual(summary['issues']['duplicate_original'],1)
        (folders['staging']/moved.name).rename(base/'preserved-duplicate.bin');moved.rename(base/'preserved-original.bin')
        summary=self.run_audit(root,paths,config)
        self.assertEqual(summary['issues']['completed_original_missing'],1)

    def test_renamed_member_matches_by_sha_but_is_not_silently_normalized(self):
        base,root,paths,config,record,folders,moved=self.fixture()
        renamed=moved.with_name('manually-renamed.bin');moved.rename(renamed)
        summary=self.run_audit(root,paths,config)
        self.assertEqual(summary['issues']['renamed_media_file'],1)
        self.assertEqual(summary['issues'].get('completed_original_missing',0),0)
        self.assertEqual(renamed.read_bytes(),b'data')

    def test_standalone_unit_difference_and_edited_text_are_reported(self):
        base,root,paths,config,record,folders,moved=self.fixture()
        item=Message('103','fixture text',1700000002,0,(('103','fixture text',1700000002,False),),
                     (('103','text'),),sender_id='7')
        record.record_scan([item],reached_oldest=True)
        record.append([dict(kind='standalone_context',mid='103',context=dict(album_id='700',day='2023-11-15'))])
        folder=folders['staging'].with_name('2023-11-15-g700'+chr(21518))
        text=save_text_file(folder,item.parts[0]);record.record_content_file('103',text)
        record.record_result('103','saved_content',detail=str(text))
        changed=folders['staging']/text.name;text.rename(changed);changed.write_text('manual edit',encoding='utf-8')
        before=sha(changed);summary=self.run_audit(root,paths,config)
        self.assertEqual(summary['issues']['text_modified'],1)
        self.assertEqual(summary['issues']['text_layout_differs_from_record'],1)
        self.assertEqual(summary['issues'].get('recorded_text_missing',0),0)
        self.assertEqual(sha(changed),before)
        rows=json.loads((Path(summary['batch'])/'issues.json').read_text(encoding='utf-8'))
        self.assertTrue(any(row.get('unit','').endswith(chr(21518)) for row in rows))

    def test_modified_media_fails_hash_without_being_counted_as_missing(self):
        base,root,paths,config,record,folders,moved=self.fixture()
        previous=moved.stat()
        moved.write_bytes(b'edit')
        # 快照缓存本来就信任相同状态；明确制造时间变化，避免 Windows 连续写入同一时间刻度。
        os.utime(moved,ns=(previous.st_atime_ns,previous.st_mtime_ns+100_000_000))
        before=sha(moved)
        summary=self.run_audit(root,paths,config)
        self.assertEqual(summary['issues']['sha_mismatch'],1)
        self.assertEqual(summary['issues'].get('completed_original_missing',0),0)
        self.assertEqual(sha(moved),before)
