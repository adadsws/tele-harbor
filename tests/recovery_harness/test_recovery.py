"""真实错误结构对应的恢复边界；不读取本机群组或业务数据。"""
import asyncio
import hashlib
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from telegg.browser import save_media_with_recovery
from telegg.errors import LocalDataError, RemoteFileError


class TargetClosedError(RuntimeError):
    """复现 Playwright 报告的错误类型，不依赖其私有模块。"""


class RecoveryTests(unittest.TestCase):
    def test_publish_repaired_group_requires_all_members_and_preserves_output_conflict(self):
        from telegg.layout import Message,group_folder
        from telegg.scan_record import ScanRecord,FoundMedia
        from telegg.content_archive import save_group_manifest,save_message_content
        from telegg.resumable import PartialFile
        from telegg.verification_manifest import verified_digest
        from recovery_harness.restore import recorded_staging_folders
        from recovery_harness.publish import publish_batch
        base=Path(__file__).resolve().parents[2]/'~temp/tests'/('repair-publish-'+uuid.uuid4().hex)
        paths={key:base/key for key in ('staging','output','partials','scan_records')}
        group=paths['staging']/'fixture [-1]';group.mkdir(parents=True)
        record=ScanRecord(paths['scan_records']/'-1.jsonl')
        item=Message('42','',1794880800,2,parts=(('42','caption',1794880800,True),('43','',1794880800,True)),
                     content_types=(('42','document'),('43','document')),album_id='123',sender_id='7')
        record.record_scan([item],reached_oldest=True)
        record.record_discovered('42',[FoundMedia('42',1,'42',4),FoundMedia('42',2,'43',4)])
        folder=recorded_staging_folders(paths,[dict(peer='-1',mid='42')],{'-1':record})[('-1','42')]
        folder.mkdir(parents=True)
        save_group_manifest(folder.parent,[item])
        for index,part in enumerate(item.parts,1):
            mid=part[0];identity=dict(peer='-1',mid=mid,kind='document',id=str(index),dc=4,thumb='')
            partial=PartialFile(paths['partials']/'-1',mid,identity,4)
            partial.open();partial.append(b'data')
            media=folder/f'2026-11-17-m{mid}_{index}_{index}.bin'
            size,digest=partial.finalize(media)
            verified_digest(media,identity,paths['partials']/'-1'/f'{mid}.verified.jsonl',
                            lambda _path:digest,known_digest=digest)
            record.record_result(mid,'downloaded',detail=str(media))
            content_root=folder if part[1] else paths['scan_records'].parent/'messages'/group.name
            record.record_content_file(mid,save_message_content(content_root,item,part))
        record.record_result('43','failed',detail='TargetClosedError')
        with patch('telegg.browser.load_paths',return_value=paths):
            self.assertEqual(publish_batch(paths,record,item,[item],group)['reason'],'files_or_content_incomplete')
            record.record_result('43','downloaded',detail=str(media))
            central=record.content_files['43']
            outside=paths['output']/'manual-metadata.json';outside.parent.mkdir(parents=True,exist_ok=True)
            outside.write_bytes(b'private-edit-not-json')
            record.record_content_file('43',outside)
            self.assertEqual(publish_batch(paths,record,item,[item],group)['reason'],'content_outside_authorized_roots')
            self.assertEqual(outside.read_bytes(),b'private-edit-not-json')
            record.record_content_file('43',Path(central))
            target=paths['output']/group.name/group_folder(item)
            target.mkdir(parents=True)
            collision=target/folder.name/media.name;collision.parent.mkdir(parents=True)
            collision.write_bytes(b'untouched')
            self.assertEqual(publish_batch(paths,record,item,[item],group)['reason'],'files_or_content_incomplete')
            self.assertEqual(collision.read_bytes(),b'untouched')
            collision.rename(base/'preserved-collision.bin')
            manual=target/'manual.txt';manual.write_bytes(b'untouched')
            result=publish_batch(paths,record,item,[item],group)
        self.assertEqual(result['outcome'],'published')
        self.assertEqual(result['verified_media'],2)
        self.assertEqual(manual.read_bytes(),b'untouched')
        self.assertTrue(all(Path(value['detail']).is_relative_to(target) for value in record.results.values()))
        self.assertTrue(Path(record.content_files['43']).is_relative_to(paths['scan_records'].parent/'messages'))
        self.assertEqual((target/folder.name/media.name).read_bytes(),b'data')

    def test_recorded_staging_layout_handles_page_close_without_touching_output(self):
        from telegg.layout import Message
        from telegg.scan_record import ScanRecord
        from recovery_harness.restore import recorded_staging_folders,note_folders
        root=Path(__file__).resolve().parents[2]/'~temp/tests'/('failed-layout-'+uuid.uuid4().hex)
        staging=root/'staging';staging.mkdir(parents=True)
        group=staging/'fixture [-1]';group.mkdir()
        record=ScanRecord(root/'record.jsonl')
        item=Message('42','',1794880800,2,parts=(('42','',1794880800,True),('43','',1794880800,True)),
                     album_id='123',sender_id='7')
        record.record_scan([item],reached_oldest=False)
        from telegg.scan_record import FoundMedia
        record.record_discovered('42',[FoundMedia('42',1,'42',7),FoundMedia('42',2,'43',9)])
        paths=dict(staging=staging,output=root/'forbidden-output')
        rows=[dict(peer='-1',mid='43',excluded=False)]
        # output 不存在；若说明扫描访问它就会报错。
        self.assertEqual(note_folders(paths,rows,staging_only=True),{})
        result=recorded_staging_folders(paths,rows,{'-1':record})
        self.assertEqual(result[('-1','43')].parent.parent,group)
        self.assertEqual(result[('-1','43')].name,'2026-11-17-g123')
        (staging/'duplicate [-1]').mkdir()
        with self.assertRaises(LocalDataError):
            recorded_staging_folders(paths,rows,{'-1':record})

    def test_resume_budget_follows_committed_progress_and_cancels_idle_work(self):
        from recovery_harness.restore import wait_for_progress
        root=Path(__file__).resolve().parents[2]/'~temp/tests'/('idle-budget-'+uuid.uuid4().hex)
        root.mkdir(parents=True)
        journal=root/'neutral.jsonl'
        async def scenario():
            async def advancing():
                for _ in range(6):
                    with journal.open('ab') as stream:
                        stream.write(b'committed\n')
                    await asyncio.sleep(.02)
                return 'complete'
            self.assertEqual(await wait_for_progress(advancing(),journal,.08,interval=.005),'complete')
            cancelled=[]
            async def stalled():
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.append(True)
            with self.assertRaises(TimeoutError):
                await wait_for_progress(stalled(),journal,.02,interval=.005)
            self.assertEqual(cancelled,[True])
        asyncio.run(scenario())

    def test_original_catalog_identity_and_timezone(self):
        from recovery_harness.originals import match_identity, shanghai
        source = dict(size=7, identity={'id':'42','dc':4,'kind':'document'})
        meta = dict(size=7,id='42',dc=4,kind='document')
        self.assertTrue(match_identity(source, meta))
        for key, value in [('size',8),('id','43'),('dc',5),('kind','photo')]:
            self.assertFalse(match_identity(source, {**meta,key:value}))
        self.assertEqual(shanghai(0), '1970-01-01T08:00:00+08:00')

    def test_original_note_folder_is_unique_before_any_browser_or_data_write(self):
        from recovery_harness.restore import note_folders, prefix_digest
        from telegg.failure_notes import write_failure_note
        root = Path(__file__).resolve().parents[2] / '~temp/tests' / ('original-recheck-'+uuid.uuid4().hex)
        paths = {key:root/key for key in ('output','staging')}
        for path in paths.values():
            path.mkdir(parents=True)
        first = paths['staging']/'fixture [-1]'/'one'/'fixture.bin'
        write_failure_note(first, '42', 7, RemoteFileError(500,'UNKNOWN'))
        rows = [dict(peer='-1',mid='42',excluded=False)]
        self.assertEqual(note_folders(paths, rows), {('-1','42'):first.parent})
        other = paths['staging']/'fixture [-1]'/'two'/'fixture.bin'
        write_failure_note(other,'42',7,RemoteFileError(500,'UNKNOWN'))
        with self.assertRaises(LocalDataError):
            note_folders(paths,rows)
        ledger=root/'append-only.jsonl'
        ledger.write_bytes(b'original')
        before=hashlib.sha256(b'original').hexdigest()
        with ledger.open('ab') as stream:
            stream.write(b'new event')
        self.assertEqual(prefix_digest(ledger,8),before)
        with self.assertRaises(RuntimeError):
            prefix_digest(ledger,100)

    def pages(self):
        scan, download, replacement = (MagicMock() for _ in range(3))
        scan.is_closed.return_value = False
        scan.context.new_page = AsyncMock(return_value=replacement)
        download.close = AsyncMock()
        replacement.close = AsyncMock()
        return scan, download, replacement

    def test_server_error_refetches_source_and_forwards_exact_verification(self):
        # 预测：有效断点遇暂时 500；刷新后恢复，必须继续使用原校验模式和索引。
        for error in (RemoteFileError(500, 'UNKNOWN'),
                      RemoteFileError(400, 'FILE_REFERENCE_EXPIRED')):
            with self.subTest(code=error.code):
                scan, download, replacement = self.pages()
                task, index = MagicMock(media_mid='42'), {}
                with (patch('telegg.browser.open_group', new=AsyncMock()),
                      patch('telegg.browser.save_media', new=AsyncMock(side_effect=error)) as original,
                      patch('telegg.browser.save_media_server',
                            new=AsyncMock(return_value=('downloaded', None))) as refreshed):
                    result = asyncio.run(save_media_with_recovery(
                        scan, download, 'https://web.telegram.org/k/#-1', task, index,
                        exact_verify=True))
                self.assertEqual(result, ('downloaded', None, replacement))
                self.assertEqual(original.await_count, 1)
                refreshed.assert_awaited_once_with(replacement, 'https://web.telegram.org/k/#-1',
                                                  task, index, exact_verify=True)
                download.close.assert_awaited_once()
                replacement.close.assert_not_awaited()

    def test_persistent_500_is_not_hidden_or_retried_without_bound(self):
        scan, download, replacement = self.pages()
        error = RemoteFileError(500, 'UNKNOWN')
        with (patch('telegg.browser.open_group', new=AsyncMock()),
              patch('telegg.browser.save_media_server', new=AsyncMock(side_effect=error)) as save):
            with self.assertRaises(RemoteFileError) as failure:
                asyncio.run(save_media_with_recovery(
                    scan, download, 'https://web.telegram.org/k/#-1',
                    MagicMock(media_mid='42'), {}, server_mode=True))
        self.assertIs(failure.exception, error)
        self.assertEqual(save.await_count, 2)
        scan.context.new_page.assert_awaited_once()
        replacement.close.assert_awaited_once()
        download.close.assert_not_awaited()

    def test_download_page_can_recover_but_closed_scan_page_stops(self):
        for whole_session_closed in (False, True):
            with self.subTest(whole_session_closed=whole_session_closed):
                scan, download, replacement = self.pages()
                scan.is_closed.return_value = whole_session_closed
                with (patch('telegg.browser.open_group', new=AsyncMock()),
                      patch('telegg.browser.save_media', new=AsyncMock(side_effect=[
                          TargetClosedError('Target page, context or browser has been closed'),
                          ('downloaded', None)])) as save):
                    operation = save_media_with_recovery(
                        scan, download, 'https://web.telegram.org/k/#-1', MagicMock(media_mid='42'), {})
                    if whole_session_closed:
                        with self.assertRaises(TargetClosedError):
                            asyncio.run(operation)
                        scan.context.new_page.assert_not_awaited()
                        self.assertEqual(save.await_count, 1)
                    else:
                        self.assertEqual(asyncio.run(operation), ('downloaded', None, replacement))
                        self.assertEqual(save.await_count, 2)

    def test_identity_local_errors_and_rate_limits_do_not_enter_recovery(self):
        for error in (LocalDataError('哈希不一致'), RuntimeError('附件身份在下载期间变化'),
                      RemoteFileError(420, 'FLOOD_WAIT_30'), RemoteFileError(400, 'FILE_ID_INVALID')):
            with self.subTest(error=type(error).__name__, detail=str(error)):
                scan, download, _ = self.pages()
                with patch('telegg.browser.save_media', new=AsyncMock(side_effect=error)):
                    with self.assertRaises(type(error)):
                        asyncio.run(save_media_with_recovery(
                            scan, download, 'https://web.telegram.org/k/#-1',
                            MagicMock(media_mid='42'), {}))
                scan.context.new_page.assert_not_awaited()
