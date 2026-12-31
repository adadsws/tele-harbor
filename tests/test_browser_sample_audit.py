"""独立页面对照器的漏件、重复及观察窗口边界反例；均为中性虚构输入。"""

import unittest
from types import SimpleNamespace

from telegg.layout import Message
from browser_sample_audit import compare_capture, compare_server


class BrowserSampleAuditTests(unittest.TestCase):
    def setUp(self):
        self.item = Message('11', '', 100, 2,
            parts=(('11', '', 100, True), ('12', '', 101, True)),
            content_types=(('11', 'document'), ('12', 'document')), album_id='7')
        self.record = SimpleNamespace(ordered_messages=lambda: [self.item],
            results={'11': {}, '12': {}}, source_messages={'11': {}, '12': {}})
        self.bubble = dict(id='11', peer='-1', members=['11', '12'], timestamp='99',
            first=True, last=True, replies=0, structures=[['document'], ['document']])

    def check_capture(self, bubbles):
        return compare_capture(dict(group=1, bubbles=bubbles), '-1', self.record,
                               {'11': 'segment', '12': 'segment'}, {('11', '12')})

    def test_dom_timestamp_is_diagnostic(self):
        self.assertTrue(self.check_capture([self.bubble])['dom_passed'])

    def test_missing_attachment_is_not_album_success(self):
        bubble = {**self.bubble, 'structures': [['document']]}
        self.assertIn('document_attachment_count', [i['type'] for i in self.check_capture([bubble])['issues']])

    def test_duplicate_is_not_counted_as_complete(self):
        self.assertFalse(self.check_capture([self.bubble, self.bubble])['dom_passed'])

    def test_new_unprocessed_album_is_not_in_scope(self):
        bubble = {**self.bubble, 'id': '13', 'members': ['13']}
        result = self.check_capture([bubble])
        self.assertFalse(result['dom_passed'])
        self.assertEqual(result['messages'], 0)

    def test_server_missing_member_remains_failure(self):
        self.assertEqual(compare_server([], ['11'], self.record), [{'type': 'server_missing', 'mid': '11'}])


if __name__ == '__main__':
    unittest.main()
