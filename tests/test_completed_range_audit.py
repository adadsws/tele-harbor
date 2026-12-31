"""已处理范围包含错误；未处理消息和 .part 字节不得混入检查。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from completed_range_audit import local_check, observed_type
from telegg.content_archive import save_message_content
from telegg.layout import Message
from telegg.scan_record import ScanRecord


class CompletedRangeTests(unittest.TestCase):
    def test_failed_and_skipped_are_included_but_unprocessed_and_partial_bytes_are_excluded(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp); record = ScanRecord(base / 'scan.jsonl')
            items = [Message(str(mid), '', 1700000000 + mid, 1,
                     ((str(mid), '', 1700000000 + mid, True),), ((str(mid), 'document'),))
                     for mid in (101, 102, 103)]
            record.record_scan(items, reached_oldest=False)
            for item in items[:2]:
                content = save_message_content(base / 'messages', item, item.parts[0])
                record.record_content_file(item.mid, content)
            file = base / 'data.bin'; file.write_bytes(b'data')
            record.record_result('101', 'skipped', detail=str(file), naming_revision=3)
            record.record_result('102', 'failed', detail='RemoteFileError: 500 UNKNOWN')
            partial = base / '103.part'; partial.write_bytes(b'private partial')
            original_read = Path.read_bytes
            def guarded(path):
                if path.suffix == '.part': raise AssertionError('partial payload must not be read')
                return original_read(path)
            with patch.object(Path, 'read_bytes', guarded):
                rows = local_check(record)
            self.assertEqual({row['mid'] for row in rows}, {'101', '102'})
            self.assertEqual({row['status'] for row in rows}, {'skipped', 'failed'})
            self.assertTrue(all(not row['issues'] for row in rows))

    def test_native_observer_distinguishes_voice_video_notes_and_unknown_media(self):
        row = dict(media='messageMediaDocument', attrs=['documentAttributeAudio'], voice=True, round=False)
        self.assertEqual(observed_type(row), 'voice')
        row.update(attrs=['documentAttributeVideo'], voice=False, round=True)
        self.assertEqual(observed_type(row), 'video_note')
        row.update(media='messageMediaFuture')
        self.assertEqual(observed_type(row), 'unsupported')


if __name__ == '__main__':
    unittest.main()
