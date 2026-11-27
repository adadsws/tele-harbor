"""已有注入表示隔离环境被占用；必须在同步源码或改配置前拒绝。"""
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from .moved_text_bat import execute


class MovedTextGuardTests(unittest.TestCase):
    def test_busy_runtime_does_not_change_config_or_sync_code(self):
        runtime=Path(__file__).resolve().parents[2]/'~temp/tests'/('cmd-busy-'+uuid.uuid4().hex)
        hook=runtime/'src/sitecustomize.py';hook.parent.mkdir(parents=True)
        hook.write_text('ACTUAL500_GUARDS_READY',encoding='utf-8')
        config=runtime/'config/config.local.json';config.parent.mkdir();config.write_bytes(b'{}')
        with (patch('recovery_harness.moved_text_bat.load_paths',return_value={'output':runtime/'tele/downloaded'}),
              patch('recovery_harness.moved_text_bat.sync_code') as sync,
              self.assertRaisesRegex(ValueError,'运行中')):
            execute(SimpleNamespace(runtime=runtime))
        sync.assert_not_called()
        self.assertEqual(config.read_bytes(),b'{}')
        self.assertEqual(hook.read_text(encoding='utf-8'),'ACTUAL500_GUARDS_READY')
