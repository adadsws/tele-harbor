"""两根修复的真实风险夹具：排除原件、手改内容和损坏媒体均不得误写记录。"""
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from matrix_harness.isolation import sha
from telegg.content_archive import save_message_content,save_text_file
from telegg.layout import Message,destination,group_folder
from telegg.resumable import PartialFile
from telegg.scan_record import ScanRecord,FoundMedia
from telegg.verification_manifest import verified_digest
from recovery_harness.reconcile import execute


class ReconcileTests(unittest.TestCase):
    def fixture(self):
        root=Path(__file__).resolve().parents[2]/'~temp/tests'/('split-reconcile-'+uuid.uuid4().hex)
        paths={key:root/key for key in ('output','staging','partials','scan_records')}
        config=root/'config.json';root.mkdir(parents=True);config.write_text('{}',encoding='utf-8')
        item=Message('42','',1700000000,3,
            parts=(('42','caption',1700000000,True),('43','',1700000000,True),('44','',1700000000,True)),
            content_types=(('42','document'),('43','document'),('44','document')),album_id='123',sender_id='7')
        record=ScanRecord(paths['scan_records']/'-1.jsonl');record.record_scan([item],reached_oldest=True)
        record.record_discovered('42',[FoundMedia('42',i,mid,4) for i,mid in enumerate(('42','43','44'),1)])
        folders={key:destination(paths[key]/'fixture [-1]',item,[item],item) for key in ('staging','output')}
        for folder in folders.values():folder.mkdir(parents=True)
        for i,part in enumerate(item.parts[:2],1):
            mid=part[0];identity=dict(peer='-1',mid=mid,kind='document',id=str(i),dc=4,thumb='')
            old=folders['staging']/f'2023-11-15-m{mid}_{i}_{i}.bin'
            partial=PartialFile(paths['partials']/'-1',mid,identity,4);partial.open();partial.append(b'data')
            size,digest=partial.finalize(old)
            verified_digest(old,identity,paths['partials']/'-1'/f'{mid}.verified.jsonl',sha,known_digest=digest)
            record.record_result(mid,'downloaded',detail=str(old),naming_revision=3)
            old.rename(folders['output']/old.name)
            content_root=folders['staging'] if part[1] else paths['scan_records'].parent/'messages'/'fixture'
            text=save_text_file(content_root,part) if part[1] else save_message_content(content_root,item,part)
            record.record_content_file(mid,text)
            if part[1]:text.rename(folders['output']/text.name)
        record.record_result('44','failed',detail='500 UNKNOWN')
        record.record_content_file('44',save_message_content(paths['scan_records'].parent/'messages'/'fixture',item,item.parts[2]))
        record.record_result('99','failed',detail='unrelated')
        args=SimpleNamespace(peer='-1',anchor='42',exclude_mid=['44'],apply=True,max_items=0)
        return paths,config,record,folders,args

    def test_verified_existing_files_repair_paths_and_preserve_excluded(self):
        paths,config,record,folders,args=self.fixture();old=dict(record.results)
        before={p:sha(p) for p in folders['output'].iterdir()}
        summary=execute(args,paths=paths,config_file=config)
        self.assertEqual((summary['verified_media'],summary['result_paths_updated'],summary['content_paths_updated'],summary['snapshot_paths_updated']),(2,2,1,2))
        fresh=ScanRecord(record.path)
        self.assertEqual(fresh.results['44'],old['44']);self.assertEqual(fresh.results['99'],old['99'])
        self.assertTrue(all(Path(fresh.results[mid]['detail']).is_relative_to(folders['output']) for mid in ('42','43')))
        self.assertEqual(before,{p:sha(p) for p in folders['output'].iterdir()})
        self.assertTrue(all(summary['protection'].values()))

    def test_modified_or_missing_files_never_change_records_or_overwrite_manual_data(self):
        for mode in ('text','media','missing'):
            with self.subTest(mode=mode):
                paths,config,record,folders,args=self.fixture();before=sha(record.path)
                if mode=='text':target=next(folders['output'].glob('*.txt'));target.write_bytes(b'manual edit')
                else:
                    target=next(folders['output'].glob('*m43*.bin'))
                    if mode=='media':target.write_bytes(b'edit')
                    else:target.rename(config.parent/'preserved.bin')
                with self.assertRaises(RuntimeError):execute(args,paths=paths,config_file=config)
                self.assertEqual(sha(record.path),before)
                if mode in ('text','media'):self.assertEqual(target.read_bytes(),b'manual edit' if mode=='text' else b'edit')

    def test_bounded_preview_cannot_be_mistaken_for_complete_repair(self):
        paths,config,record,folders,args=self.fixture();before=sha(record.path)
        args.apply=False;args.max_items=1
        summary=execute(args,paths=paths,config_file=config)
        self.assertFalse(summary['complete']);self.assertFalse(summary['applied'])
        self.assertEqual(summary['verified_media'],1);self.assertEqual(sha(record.path),before)
