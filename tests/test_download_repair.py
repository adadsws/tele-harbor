"""暂存补发布、结果领先/落后和非文件消息的回归，使用中性本机样例。"""

import asyncio
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from telegg import browser
from telegg.content_archive import save_group_manifest, save_message_content, content_payload
from telegg.content_types import classify
from telegg.download_repair import repair_downloads
from telegg.layout import Message, group_folder, destination
from telegg.resumable import PartialFile
from telegg.scan_record import ScanRecord, FoundMedia
from telegg.verification_manifest import verified_digest


class DownloadRepairTests(unittest.TestCase):
    def test_linked_corruption_rejects_before_any_component_publish(self):
        from live_repair_entry import build
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        paths, record, files, completed, held = build(base / 'runtime', base / 'work', base / 'profile')
        held.rename(files['103'])
        files['103'].write_bytes(b'evil')
        record.record_result('103', 'downloaded', detail=str(files['103']), naming_revision=3)
        before = record.path.read_bytes()
        _, report = self.repair(paths, apply=True, exact=True)
        self.assertEqual(report['counts'], {'error': 3})
        self.assertTrue(files['102'].is_file())
        self.assertTrue(completed.is_file())
        self.assertEqual(record.path.read_bytes(), before)
        self.assertTrue(all(row['reason'] == 'linked_component_verification_failed' for row in report['staged']))

    def fixture(self, *, media=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        paths = {key: base / key for key in ('output', 'staging', 'partials', 'scan_records', 'test_artifacts')}
        item = Message('101', '', 1700000001, int(media), (('101', '', 1700000001, media),),
                       (('101', 'document' if media else 'text'),), album_id='7001' if media else '', sender_id='fixture')
        record = ScanRecord(paths['scan_records'] / '-1.jsonl')
        record.record_scan([item], reached_oldest=True)
        segment = paths['staging'] / 'fixture [-1]' / group_folder(item)
        content = save_message_content(paths['scan_records'].parent / 'messages', item, item.parts[0])
        record.record_content_file(item.mid, content)
        if media:
            identity = dict(peer='-1', mid='101', kind='document', id='1001', dc=4, thumb='')
            partial = PartialFile(paths['partials'] / '-1', '101', identity, 4)
            partial.open(); partial.append(b'data')
            file = destination(segment.parent, item, [item], item) / '2023-11-15-m101_1_1001.bin'
            _, sha = partial.finalize(file)
            verified_digest(file, identity, paths['partials'] / '-1' / '101.verified.jsonl',
                            lambda p: hashlib.sha256(p.read_bytes()).hexdigest(), known_digest=sha)
            record.record_discovered(item.mid, [FoundMedia(item.mid, 1, item.mid, 4)])
            record.record_result(item.mid, 'downloaded', detail=str(file), naming_revision=3)
        else:
            file = segment / 'payload.txt'
            segment.mkdir(parents=True); file.write_bytes(b'data')
            record.record_result(item.mid, 'saved_content', detail=str(content))
        save_group_manifest(segment, [item])
        return paths, record, item, segment, file

    def repair(self, paths, **kwargs):
        with (patch('telegg.browser.load_paths', return_value=paths),
              patch('telegg.file_moves.load_paths', return_value=paths), redirect_stdout(io.StringIO())):
            return repair_downloads(paths, **kwargs)

    def test_preview_verifies_without_changing_source_then_apply_and_rerun(self):
        paths, record, item, segment, file = self.fixture()
        before = record.path.read_bytes()
        _, report = self.repair(paths)
        self.assertEqual(report['counts'], {'ready': 1})
        self.assertTrue(file.is_file())
        self.assertEqual(record.path.read_bytes(), before)
        _, report = self.repair(paths, apply=True)
        self.assertEqual(report['counts'], {'published': 1})
        saved = Path(ScanRecord(record.path).results[item.mid]['detail'])
        self.assertTrue(saved.is_relative_to(paths['output']))
        self.assertEqual(saved.read_bytes(), b'data')
        self.assertTrue(record.path.read_bytes().startswith(before))
        _, report = self.repair(paths, apply=True)
        self.assertEqual(report['counts'], {})

    def test_corrupted_bytes_or_destination_conflict_never_overwrite(self):
        for mode in ('corruption', 'conflict'):
            with self.subTest(mode=mode):
                paths, record, item, segment, file = self.fixture()
                if mode == 'corruption':
                    file.write_bytes(b'evil')
                else:
                    target = paths['output'] / segment.relative_to(paths['staging']) / file.name
                    target.parent.mkdir(parents=True); target.write_bytes(b'user')
                before = record.path.read_bytes()
                _, report = self.repair(paths, apply=True)
                self.assertNotIn('published', report['counts'])
                self.assertTrue(file.is_file())
                self.assertEqual(record.path.read_bytes(), before)
                if mode == 'conflict':
                    self.assertEqual(target.read_bytes(), b'user')

    def test_unrecorded_staging_segment_and_unsupported_message_are_reported(self):
        paths, record, item, segment, file = self.fixture()
        unknown = segment.parent / '[From_2023-11-15-m999]'
        unknown.mkdir(); (unknown / 'keep.bin').write_bytes(b'keep')
        other = Message('102', '', 1700000002, 1, (('102', '', 1700000002, True),),
                        (('102', 'story'),), sender_id='other')
        record.record_scan([other], reached_oldest=False)
        _, report = self.repair(paths)
        self.assertTrue(any(row.get('reason') == 'segment_not_in_scan_record' for row in report['staged']))
        self.assertEqual(report['groups'][0]['unsupported'], [{'mid': '102', 'type': 'story'}])
        self.assertIn('102', report['groups'][0]['without_result'])

    def test_incomplete_or_wrong_success_status_stays_staged(self):
        paths, record, item, segment, file = self.fixture()
        record.record_result(item.mid, 'no_media')
        _, report = self.repair(paths, apply=True)
        self.assertEqual(report['staged'][0]['reason'], 'messages_files_or_content_incomplete')
        self.assertTrue(file.is_file())

    def test_interrupted_publication_repairs_paths_and_publishes_manifest_only(self):
        paths, record, item, segment, file = self.fixture()
        target = paths['output'] / file.relative_to(paths['staging'])
        target.parent.mkdir(parents=True); file.rename(target)
        before = record.path.read_bytes()
        _, preview = self.repair(paths)
        self.assertEqual(preview['groups'][0]['path_repairs'][0]['proof'], 'unchanged_file_identity_snapshot')
        self.assertEqual(preview['counts'], {'ready': 1})
        self.assertEqual(record.path.read_bytes(), before)
        _, result = self.repair(paths, apply=True)
        self.assertEqual(result['groups'][0]['path_updates_applied'], 1)
        self.assertEqual(result['counts'], {'published': 1})
        self.assertEqual(ScanRecord(record.path).results[item.mid]['detail'], str(target))
        self.assertEqual(target.read_bytes(), b'data')

    def test_exact_path_repair_rejects_same_stamp_corruption(self):
        import os
        paths, record, item, segment, file = self.fixture()
        stat = file.stat()
        target = paths['output'] / file.relative_to(paths['staging'])
        target.parent.mkdir(parents=True); file.rename(target)
        target.write_bytes(b'evil')
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        before = record.path.read_bytes()
        _, result = self.repair(paths, apply=True, exact=True)
        self.assertEqual(result['groups'][0]['path_repairs'][0]['outcome'], 'unresolved')
        self.assertEqual(record.path.read_bytes(), before)
        self.assertEqual(target.read_bytes(), b'evil')

    def test_dice_and_giveaways_preserve_metadata_and_reject_nonobject_details(self):
        for constructor, kind, detail in (
                ('messageMediaDice', 'dice', {'emoticon': '🎲', 'value': 4}),
                ('messageMediaGiveaway', 'giveaway', {'channels': [1], 'quantity': 2, 'until_date': 1700000000}),
                ('messageMediaGiveawayResults', 'giveaway_results', {'winners': [2, 3], 'winners_count': 2})):
            with self.subTest(kind=kind):
                self.assertEqual(classify(constructor), kind)
                item = Message('101', '', 1700000000, 1, (('101', '', 1700000000, True),),
                               (('101', kind),), (('101', json.dumps(detail)),))
                self.assertEqual(content_payload(item, item.parts[0])['media'], detail)
                invalid = Message('101', '', 1700000000, 1, item.parts, item.content_types, (('101', '[]'),))
                with self.assertRaisesRegex(RuntimeError, '不是对象'):
                    content_payload(invalid, invalid.parts[0])

    def test_any_interrupted_result_requires_complete_chunks(self):
        for state in ('missing', 'failed'):
            with self.subTest(state=state):
                paths, record, item, segment, file = self.fixture()
                if state == 'missing':
                    record.results.pop(item.mid)
                else:
                    record.record_result(item.mid, 'failed', detail='generic disk or process interruption')
                browser.recover_interrupted_result(item, file.parent, paths['partials'] / '-1', '-1', record, {item.mid: [file]})
                self.assertEqual(record.results[item.mid]['status'], 'skipped')
                self.assertEqual(record.results[item.mid]['naming_revision'], 3)
                file.write_bytes(b'evil')
                record.record_result(item.mid, 'failed', detail='interrupted')
                browser.recover_interrupted_result(item, file.parent, paths['partials'] / '-1', '-1', record, {item.mid: [file]})
                self.assertEqual(record.results[item.mid]['status'], 'failed')

    def test_nonfile_media_publishes_before_later_scan_failure(self):
        paths, _, _, _, _ = self.fixture()
        # 独立群：投票等有 media 对象，但没有要下载的附件。
        item = Message('103', 'neutral poll', 1700000900, 1,
                       (('103', 'neutral poll', 1700000900, True),), (('103', 'poll'),),
                       (('103', json.dumps({'poll': {'id': '1'}})),), sender_id='one')
        async def history(*args, **kwargs):
            yield item
            yield Message('102', 'older', 1700000500, 0, (('102', 'older', 1700000500, False),), (('102', 'text'),), sender_id='two')
            yield Message('101', 'oldest', 1700000000, 0, (('101', 'oldest', 1700000000, False),), (('101', 'text'),), sender_id='three')
            raise RuntimeError('later scan failed')
        page = MagicMock(); page.is_closed.return_value = False
        with (patch.object(browser, 'load_paths', return_value=paths),
              patch('telegg.file_moves.load_paths', return_value=paths),
              patch.object(browser, 'SCAN_RECORD_ROOT', paths['scan_records']),
              patch.object(browser, 'open_group', new=AsyncMock(return_value='metadata')),
              patch.object(browser, 'iter_history', side_effect=history),
              patch.object(browser, 'batch_contexts', new=AsyncMock(return_value={})),
              redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'later scan failed')):
            asyncio.run(browser.download_group(page, 'https://web.telegram.org/k/#-2', paths['output'], None, False))
        target = paths['output'] / 'metadata [-2]' / group_folder(item)
        self.assertTrue((target / '段内清单.json').is_file())
        self.assertFalse((paths['staging'] / 'metadata [-2]' / group_folder(item)).exists())


if __name__ == '__main__':
    unittest.main()
