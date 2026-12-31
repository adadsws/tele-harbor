"""安装验收产物必须只改变 failed 项，已完成缺路径和未处理消息都不参与。"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telegg.failed_recovery import install_recovered
from telegg.layout import Message, destination
from telegg.resumable import PartialFile
from telegg.scan_record import ScanRecord, FoundMedia
from telegg.verification_manifest import verified_digest


class FailedRecoveryTests(unittest.TestCase):
    def fixture(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        paths = {key: base/key for key in ('output','staging','partials','scan_records','test_artifacts')}
        item = Message('101','',1700000000,1,(('101','',1700000000,True),),
                       (('101','document'),),album_id='7001',sender_id='fixture')
        record = ScanRecord(paths['scan_records']/'-1.jsonl')
        record.record_scan([item],reached_oldest=True)
        record.record_discovered('101',[FoundMedia('101',1,'101',4)])
        record.record_result('101','failed',detail='TargetClosedError')
        record.record_result('102','downloaded',detail=str(base/'user-moved'/'untouched.bin'),naming_revision=3)
        root = paths['staging']/'fixture [-1]'; root.mkdir(parents=True)
        identity = dict(peer='-1',mid='101',kind='document',id='1001',dc=4,thumb='')
        work = paths['test_artifacts']/'recovery'/'-1'
        source = work/'files'/'2023-11-15-m101_1_1001.bin'
        partial = PartialFile(work/'partials','101',identity,4)
        partial.open(); partial.append(b'data'); _,digest = partial.finalize(source)
        verified_digest(source,identity,work/'partials'/'101.verified.jsonl',
            lambda file:hashlib.sha256(file.read_bytes()).hexdigest(),known_digest=digest)
        receipt = paths['test_artifacts']/'results.json'
        receipt.write_text(json.dumps(dict(failures=[dict(peer='-1',mid='101',media_id='1001',size=4,
            path=str(source),sha256=digest,outcome='isolated_full_recovery_verified')])),encoding='utf-8')
        target = destination(root,item,[item],item)/source.name
        return paths,record,receipt,source,target

    def test_preview_and_apply_preserve_completed_missing_record_and_scan_prefix(self):
        paths,record,receipt,source,target = self.fixture();before = record.path.read_bytes()
        _,preview = install_recovered(paths,receipt)
        self.assertEqual(preview['jobs'][0]['outcome'],'ready')
        self.assertEqual(record.path.read_bytes(),before);self.assertFalse(target.exists())
        _,report = install_recovered(paths,receipt,apply=True)
        self.assertEqual(report['errors'],[])
        self.assertEqual(report['jobs'][0]['outcome'],'installed_verified')
        self.assertEqual(target.read_bytes(),b'data');self.assertEqual(source.read_bytes(),b'data')
        fresh = ScanRecord(record.path)
        self.assertEqual(fresh.results['102'],record.results['102'])
        self.assertTrue(record.path.read_bytes().startswith(before))
        self.assertEqual(fresh.results['101']['status'],'downloaded')
        _,again = install_recovered(paths,receipt,apply=True)
        self.assertEqual(again['jobs'],[]);self.assertEqual(len(again['skipped']),1)

    def test_already_completed_receipt_is_skipped_before_reading_payload(self):
        paths,record,receipt,source,target = self.fixture()
        record.record_result('101','skipped',detail=str(target))
        with patch('telegg.failed_recovery.verified_completed_file',side_effect=AssertionError('completed file read')):
            _,report = install_recovered(paths,receipt,apply=True)
        self.assertEqual(len(report['skipped']),1);self.assertFalse(target.exists())

    def test_corruption_and_existing_target_never_upgrade_or_overwrite(self):
        for conflict in (False,True):
            with self.subTest(conflict=conflict):
                paths,record,receipt,source,target = self.fixture();before = record.path.read_bytes()
                if conflict:
                    target.parent.mkdir(parents=True);target.write_bytes(b'user')
                else:source.write_bytes(b'evil')
                _,report = install_recovered(paths,receipt,apply=True)
                self.assertEqual(len(report['errors']),1)
                self.assertEqual(record.path.read_bytes(),before)
                if conflict:self.assertEqual(target.read_bytes(),b'user')


if __name__=='__main__':unittest.main()
