"""将运行细节写入本机日志，CMD 只显示用户进度。"""

from __future__ import annotations

import logging
import asyncio
import time
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path

LOGGER = logging.getLogger('telegg')
LOG_PATH: Path | None = None


def start_log() -> Path:
    global LOG_PATH
    root = Path(__file__).resolve().parents[2] / '~temp' / 'logs'
    root.mkdir(parents=True, exist_ok=True)
    path = root / f'telegg-{datetime.now():%Y%m%d-%H%M%S-%f}.log'
    handler = logging.FileHandler(path, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)
    LOG_PATH = path
    return path


def detail(message: str) -> None:
    LOGGER.info(message)


def failure(message: str) -> None:
    LOGGER.exception(message)


def log_location() -> str:
    return str(LOG_PATH) if LOG_PATH else '本机诊断日志'


async def startup_step(label, operation, *, interval=5.0):
    """等待真实启动操作并显示心跳；取消时一并停止操作，不重试或掩盖错误。"""
    started = time.monotonic()
    detail(f'STARTUP_BEGIN step={label}')
    print(f'[准备] {label}...', flush=True)
    task = asyncio.ensure_future(operation)
    try:
        while not task.done():
            completed, _ = await asyncio.wait((task,), timeout=interval)
            if not completed:
                print(f'[准备] {label}，已等待 {time.monotonic() - started:.0f} 秒...', flush=True)
        result = task.result()
    except BaseException:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        detail(f'STARTUP_FAILED step={label} seconds={time.monotonic() - started:.2f}')
        raise
    detail(f'STARTUP_READY step={label} seconds={time.monotonic() - started:.2f}')
    return result


@asynccontextmanager
async def startup_context(label, manager):
    """仅计量资源的进入阶段，完整保留原上下文的退出清理。"""
    async with AsyncExitStack() as stack:
        yield await startup_step(label, stack.enter_async_context(manager))
