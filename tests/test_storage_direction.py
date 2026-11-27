"""禁止成品回流的输入/过程/结果反例；夹具保留在项目临时目录。"""
import asyncio
import hashlib
import io
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch,AsyncMock

from telegg import browser
from telegg.content_archive import save_group_manifest,save_text_file,save_message_content
from telegg.errors import LocalDataError,RemoteFileError
from telegg.failure_notes import write_failure_note
from telegg.file_moves import move_files_only
from telegg.layout import Message,destination,group_root
from telegg.resumable import PartialFile
from telegg.scan_record import ScanRecord,FoundMedia
from telegg.verification_manifest import verified_digest
from telegg.publication import merge_staged_group


class StorageDirectionTests(unittest.TestCase):
    def fixture(self):
        base=Path(__file__).resolve().parents[1]/'~temp/tests'/('storage-direction-'+uuid.uuid4().hex)
        paths={key:base/key for key in ('output','staging','partials','scan_records')}
        item=Message('101','caption',1700000000,2,
            (('101','caption',1700000000,True),('102','',1700000001,True)),
            (('101','document'),('102','document')),album_id='700',sender_id='7')
        root=group_root(paths['output'],'fixture','-1')
        stage=paths['staging']/root.name
        folder=destination(root,item,[item],item);folder.mkdir(parents=True)
        old=folder/'2023-11-15-m101_1_1001.bin';old.write_bytes(b'old-data')
        record=ScanRecord(paths['scan_records']/'-1.jsonl');record.record_scan([item],reached_oldest=True)
        record.record_discovered('101',[FoundMedia('101',1,'101',8),FoundMedia('101',2,'102',8)])
        record.record_result('101','downloaded',detail=str(old),naming_revision=3)
        record.record_result('102','failed',detail='500 TEST')
        record.record_content_file('101',save_text_file(folder,item.parts[0]))
        record.record_content_file('102',save_message_content(base/'messages',item,item.parts[1]))
        save_group_manifest(folder.parent,[item])
        write_failure_note(folder/'2023-11-15-m102_2_1002.bin','102',8,RemoteFileError(500,'TEST'))
        return base,paths,item,root,stage,old,record

    def test_forward_merge_archives_identical_helpers_and_resolved_notes(self):
        base,paths,item,root,stage,old,record=self.fixture()
        new=destination(stage,item,[item],item)/'2023-11-15-m102_2_1002.bin'
        new.parent.mkdir(parents=True);new.write_bytes(b'new-data')
        pending=new.parent.parent;published=old.parent.parent
        original_manifest=(published/'段内清单.json').read_bytes()
        (pending/'段内清单.json').write_bytes(original_manifest)
        record.record_result('102','downloaded',detail=str(new),naming_revision=3)
        with patch('telegg.file_moves.load_paths',return_value=paths):
            count=merge_staged_group(pending,published,record,{'101':[old],'102':[new]},base/'~archive')
        self.assertEqual(count,1);self.assertEqual(old.read_bytes(),b'old-data')
        self.assertEqual((old.parent/new.name).read_bytes(),b'new-data')
        self.assertEqual((published/'段内清单.json').read_bytes(),original_manifest)
        self.assertTrue(list((base/'~archive').rglob('段内清单.json')))
        self.assertFalse((old.parent/'下载异常说明.jsonl').exists())

    def test_forward_merge_rejects_real_collision_before_archiving_or_moving(self):
        base,paths,item,root,stage,old,record=self.fixture()
        new=destination(stage,item,[item],item)/'2023-11-15-m102_2_1002.bin'
        new.parent.mkdir(parents=True);new.write_bytes(b'new-data')
        counterpart=old.parent/new.name;counterpart.write_bytes(b'old-edit')
        record.record_result('102','downloaded',detail=str(new),naming_revision=3)
        with self.assertRaises(LocalDataError):
            merge_staged_group(new.parent.parent,old.parent.parent,record,{'101':[old],'102':[new]},base/'~archive')
        self.assertEqual(new.read_bytes(),b'new-data');self.assertEqual(counterpart.read_bytes(),b'old-edit')
        self.assertFalse((base/'~archive').exists())

    def test_group_move_guard_rejects_reverse_before_mutation(self):
        base,paths,item,root,stage,old,record=self.fixture()
        with patch('telegg.file_moves.load_paths',return_value=paths):
            with self.assertRaises(LocalDataError):move_files_only(root,stage)
        self.assertEqual(old.read_bytes(),b'old-data');self.assertFalse(stage.exists())

    def test_linked_members_publish_in_one_pass_with_refreshed_combined_index(self):
        base=Path(__file__).resolve().parents[1]/'~temp/tests'/('linked-forward-'+uuid.uuid4().hex)
        root,stage=base/'output',base/'staging';record=ScanRecord(base/'record.jsonl')
        items=[Message(str(mid),'',1700000000+mid,1,((str(mid),'',1700000000+mid,True),),
                       ((str(mid),'document'),),reply_targets=((str(mid),str(mid-1)),) if mid>101 else (),
                       sender_id=str(mid)) for mid in (101,102,103)]
        record.record_scan(items,reached_oldest=True)
        for number,item in enumerate(items):
            folder=(root if number==0 else stage)/browser.group_folder(item);folder.mkdir(parents=True)
            media=folder/f'2023-11-15-m{item.mid}_1_{item.mid}.bin';media.write_bytes(b'data')
            record.record_discovered(item.mid,[FoundMedia(item.mid,1,item.mid,4)])
            record.record_result(item.mid,'downloaded',detail=str(media),naming_revision=3)
            content=base/f'content-{item.mid}.json';content.write_text('{}',encoding='utf-8')
            record.record_content_file(item.mid,content);save_group_manifest(folder,[item])
        paths=dict(output=root,staging=stage)
        with (patch.object(browser,'load_paths',return_value=paths),
              patch('telegg.file_moves.load_paths',return_value=paths)):
            self.assertEqual(browser.publish_ready_staged_groups(root,stage,record),2)
        self.assertTrue(all(Path(value['detail']).is_relative_to(root) and Path(value['detail']).read_bytes()==b'data' for value in record.results.values()))

    def test_single_file_guard_rejects_reverse_even_if_called_directly(self):
        base,paths,item,root,stage,old,record=self.fixture()
        identity=dict(peer='-1',mid='101',kind='document',id='1001',dc=4,thumb='')
        partial=PartialFile(paths['partials']/'-1','101',identity,8);partial.open();partial.append(b'old-data')
        # 为现有文件提供有效原身份；不借缺失快照掩盖反向移动保护。
        verified_digest(old,identity,paths['partials']/'-1'/'101.verified.jsonl',
                        lambda p:hashlib.sha256(p.read_bytes()).hexdigest())
        target=destination(stage,item,[item],item)
        task=browser.MediaTask(item,1,'101',target,8,paths['partials']/'-1',published_root=root,staging_root=stage)
        source={**identity,'size':8,'name':'1001.bin','original_name':''}
        with self.assertRaises(LocalDataError):
            asyncio.run(browser.save_one(None,None,task,{'101':[old]},server_source=source))
        self.assertEqual(old.read_bytes(),b'old-data');self.assertFalse(target.exists())

    def test_new_remote_version_stages_while_old_version_stays_in_published_root(self):
        base,paths,item,root,stage,old,record=self.fixture()
        identity=dict(peer='-1',mid='101',kind='document',id='1001',dc=4,thumb='')
        partial=PartialFile(paths['partials']/'-1','101',identity,8);partial.open();partial.append(b'old-data')
        verified_digest(old,identity,paths['partials']/'-1'/'101.verified.jsonl',
                        lambda p:hashlib.sha256(p.read_bytes()).hexdigest())
        task=browser.MediaTask(item,1,'101',old.parent,8,paths['partials']/'-1',published_root=root,staging_root=stage)
        source={**identity,'id':'1002','size':8,'name':'1002.bin','original_name':''}
        with patch.object(browser,'fetch_resume_part',new=AsyncMock(return_value=b'new-data')):
            result=asyncio.run(browser.save_one(None,None,task,{'101':[old]},server_source=source))
        self.assertTrue(result[1].is_relative_to(stage));self.assertEqual(result[1].read_bytes(),b'new-data')
        preserved=old.with_name(old.stem+'.v1'+old.suffix)
        self.assertEqual(preserved.read_bytes(),b'old-data');self.assertTrue(preserved.is_relative_to(root))

    def test_missing_member_downloads_in_staging_without_touching_published_members(self):
        for failure in (False,True):
            with self.subTest(persistent_500=failure):
                base,paths,item,root,stage,old,record=self.fixture();calls=[]
                async def history(*args,**kwargs):yield item
                async def save(scan,page,url,task,index,**kwargs):
                    calls.append(task.media_mid)
                    self.assertEqual(task.media_mid,'102')
                    self.assertTrue(task.folder.is_relative_to(stage))
                    file=task.folder/'2023-11-15-m102_2_1002.bin'
                    if failure:
                        write_failure_note(file,'102',8,RemoteFileError(500,'TEST'))
                        raise RemoteFileError(500,'TEST')
                    file.parent.mkdir(parents=True,exist_ok=True);file.write_bytes(b'new-data')
                    index['102']=[file]
                    return 'downloaded',None,page
                with (patch.object(browser,'load_paths',return_value=paths),
                      patch.object(browser,'SCAN_RECORD_ROOT',paths['scan_records']),
                      patch.object(browser,'open_group',new=AsyncMock(return_value='fixture')),
                      patch.object(browser,'iter_history',side_effect=history),
                      patch.object(browser,'resume_endpoint',return_value=None),
                      patch.object(browser,'save_media_with_recovery',side_effect=save),
                      redirect_stdout(io.StringIO())):
                    result=asyncio.run(browser.download_group(None,'https://web.telegram.org/k/#-1',paths['output'],1,False,coarse_skip=True))
                fresh=ScanRecord(record.path)
                self.assertEqual(calls,['102']);self.assertEqual(old.read_bytes(),b'old-data')
                self.assertEqual(fresh.results['101']['detail'],str(old))
                if failure:
                    self.assertEqual(result[3],1);self.assertEqual(fresh.results['102']['status'],'failed')
                else:
                    new=Path(fresh.results['102']['detail'])
                    self.assertTrue(new.is_relative_to(root));self.assertEqual(new.read_bytes(),b'new-data')
                    self.assertEqual(result[3],0)
