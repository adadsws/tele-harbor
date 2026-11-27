"""生成空壳的真实反馈反例，以及可恢复归档的保护边界。"""
import io
import json
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path

from telegg.content_archive import save_group_manifest,has_segment_payload
from telegg.layout import Message,group_folder
from telegg.scan_record import ScanRecord
from segment_shell_cleanup import execute,shell_candidates,empty_trees


class SegmentShellTests(unittest.TestCase):
    def fixture(self):
        base=Path(__file__).resolve().parents[1]/'~temp/tests'/('segment-shell-'+uuid.uuid4().hex)
        paths=dict(output=base/'tele/downloaded',staging=base/'tele/downloading/groups',scan_records=base/'state/scans')
        item=Message('101','fixture',1700000000,0,(('101','fixture',1700000000,False),),(('101','text'),),sender_id='7')
        record=ScanRecord(paths['scan_records']/'-1.jsonl');record.record_scan([item],reached_oldest=True)
        config=base/'config.json';config.write_text('{}',encoding='utf-8')
        folder=paths['staging']/'fixture [-1]'/group_folder(item)
        return base,paths,item,config,folder

    def test_manifest_preflight_does_not_create_or_update_folder(self):
        base,paths,item,config,folder=self.fixture()
        save_group_manifest(folder,[item],create=False);self.assertFalse(folder.exists())
        save_group_manifest(folder,[item]);before=(folder/'段内清单.json').read_bytes()
        second=Message('102','',1700000001,0)
        save_group_manifest(folder,[item,second],create=False)
        self.assertEqual((folder/'段内清单.json').read_bytes(),before)
        with self.assertRaisesRegex(RuntimeError,'缩小'):
            save_group_manifest(folder,[second],create=False)

    def test_manifest_and_empty_subdirs_do_not_count_as_payload(self):
        base,paths,item,config,folder=self.fixture();save_group_manifest(folder,[item])
        (folder/'empty').mkdir();self.assertFalse(has_segment_payload(folder))
        (folder/'empty'/'note.txt').write_text('failure or original text',encoding='utf-8')
        self.assertTrue(has_segment_payload(folder))

    def test_shell_and_empty_tree_archive_preserve_real_files_and_records(self):
        base,paths,item,config,folder=self.fixture();save_group_manifest(folder,[item])
        payload=paths['output']/'fixture [-1]'/'manual.txt';payload.parent.mkdir(parents=True);payload.write_bytes(b'user data')
        (paths['output']/'empty'/'nested').mkdir(parents=True)
        old_archive=base/'tele/~archive';old_archive.mkdir();(old_archive/'keep.bin').write_bytes(b'old archive')
        before=(paths['scan_records']/'-1.jsonl').read_bytes()
        with redirect_stdout(io.StringIO()):result=execute(True,paths=paths,config_file=config)
        self.assertEqual(result['archived_shells'],1);self.assertGreater(result['archived_empty_trees'],0)
        self.assertFalse(folder.exists());self.assertEqual(payload.read_bytes(),b'user data')
        self.assertEqual((paths['scan_records']/'-1.jsonl').read_bytes(),before)
        self.assertTrue((Path(result['moves'][0]['destination'])/'段内清单.json').is_file())
        self.assertTrue(result['other_files_unchanged'])

    def test_modified_or_unknown_manifest_is_retained(self):
        base,paths,item,config,folder=self.fixture();save_group_manifest(folder,[item])
        file=folder/'段内清单.json';file.write_text(json.dumps({'items':[]}),encoding='utf-8')
        candidates,retained=shell_candidates(paths['staging'],{})
        self.assertEqual(candidates,[]);self.assertEqual(retained,[str(folder)])

    def test_excluded_nested_archive_prevents_parent_from_being_called_empty(self):
        base,paths,item,config,folder=self.fixture()
        archived=paths['output']/'manual'/'~archive'/'keep.bin'
        archived.parent.mkdir(parents=True);archived.write_bytes(b'protected')
        self.assertEqual(empty_trees(paths['output']),[])

    def test_missing_storage_roots_are_not_created_by_preview(self):
        base,paths,item,config,folder=self.fixture()
        with redirect_stdout(io.StringIO()):result=execute(False,paths=paths,config_file=config)
        self.assertEqual(result['planned_shells'],0)
        self.assertFalse(paths['output'].exists());self.assertFalse(paths['staging'].exists())
