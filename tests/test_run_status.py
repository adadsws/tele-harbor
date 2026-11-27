"""真实反馈及反例：旧 TXT 移位、新内容未保存、分类汇总与 CMD 列宽。"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from telegg.progress import display_width, group_line
from telegg.run_status import IssueCounts, incomplete_messages, summary_lines


class RunStatusTests(unittest.TestCase):
    def record(self):
        return SimpleNamespace(source_messages={'101': {'content_type': 'text'}},
                               results={'101': {'status': 'saved_content'}},
                               content_files={'101': 'fixture/old-location.txt'})

    def test_fast_keeps_existing_completed_content_without_touching_old_path(self):
        record = self.record()
        with patch('telegg.run_status.Path.is_file', side_effect=AssertionError('fast path stat')):
            self.assertEqual(incomplete_messages([('101', 'fixture', 1, False)], record,
                                                dict(record.content_files)), {})

    def test_exact_or_changed_content_path_remains_unfinished(self):
        record = self.record()
        for trusted in ({}, {'101': 'fixture/another-version.txt'}):
            with self.subTest(trusted=trusted), patch('telegg.run_status.Path.is_file', return_value=False):
                self.assertEqual(incomplete_messages([('101', 'fixture', 1, False)], record, trusted),
                                 {'101': '登记内容路径不存在'})

    def test_new_message_and_missing_result_are_not_hidden_by_fast_trust(self):
        record = self.record()
        record.results.clear()
        self.assertEqual(incomplete_messages([('101', 'fixture', 1, False)], record, record.content_files),
                         {'101': '缺少处理结果'})
        self.assertEqual(incomplete_messages([('102', '', 1, True)], record, record.content_files),
                         {'102': '缺少原消息记录'})

    def test_existing_failed_record_does_not_make_missing_content_trusted(self):
        record = self.record();record.results['101']['status'] = 'failed'
        with patch('telegg.run_status.Path.is_file', return_value=False):
            self.assertIn('101', incomplete_messages([('101', 'fixture', 1, False)], record, record.content_files))

    def test_actual_five_problem_feedback_is_classified_without_five_failed_files(self):
        lines = summary_lines('本次总计', 6675, 0, 6626, 5, IssueCounts(1, 4), 81)
        self.assertIn('失败 1', lines[1]);self.assertIn('消息未完成 4 条', lines[2])
        self.assertNotIn('失败 5', '\n'.join(lines))
        self.assertTrue(all(display_width(line) <= 80 for line in lines))
        self.assertIn('已处理 910/910', group_line(910, 910))

    def test_unclassified_runtime_failures_stay_visible(self):
        self.assertIn('其他异常 1 项', summary_lines('群组 1/1 未完成', 0, 0, 0, 1, IssueCounts(), 1)[2])

    def test_same_original_is_not_counted_twice_by_download_and_final_verification(self):
        counts=IssueCounts()
        self.assertEqual(counts.add('101',attachment=True),1)
        self.assertEqual(counts.add('101',attachment=False),0)
        self.assertEqual(counts.add('102',attachment=False),1)
        self.assertEqual((counts.attachments,counts.verification),(1,1))
