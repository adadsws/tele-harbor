"""测量真实 BAT 到可见 Chrome 窗口出现的时间；只观察窗口类名和进程归属。"""
import argparse
import ctypes
import json
import os
import subprocess
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path


class ProcessEntry(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD),
                ('pid', wintypes.DWORD), ('heap', ctypes.c_size_t),
                ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                ('parent', wintypes.DWORD), ('priority', wintypes.LONG),
                ('flags', wintypes.DWORD), ('exe', wintypes.WCHAR * 260)]


def process_parents():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    entry = ProcessEntry()
    entry.size = ctypes.sizeof(entry)
    result = {}
    try:
        valid = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while valid:
            result[entry.pid] = entry.parent
            valid = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return result


def chrome_windows():
    """不读取窗口标题、无障碍正文或截图。"""
    user = ctypes.WinDLL('user32', use_last_error=True)
    result = {}
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    @callback_type
    def visit(window, _):
        if user.IsWindowVisible(window):
            name = ctypes.create_unicode_buffer(128)
            user.GetClassNameW(window, name, len(name))
            if name.value == 'Chrome_WidgetWin_1':
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(window, ctypes.byref(pid))
                result[int(window)] = pid.value
        return True
    user.EnumWindows(visit, 0)
    return result


def owned(pid, parent, parents):
    for _ in range(10):
        if pid == parent:
            return True
        pid = parents.get(pid, 0)
        if not pid:
            break
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', help='明确允许本次显示 Chrome')
    parser.add_argument('--timeout', type=int, default=120)
    parser.add_argument('--runtime', type=Path, help='项目内已准备的隔离 BAT 运行副本')
    args = parser.parse_args()
    if not args.run:
        parser.print_help()
        return
    if os.name != 'nt':
        raise RuntimeError('本入口仅用于 Windows 可见窗口计时')
    project = Path(__file__).resolve().parents[1]
    root = args.runtime.resolve() if args.runtime else project
    if not root.is_relative_to(project) or not (root / 'download.bat').is_file():
        raise ValueError('运行目录必须是项目内包含 download.bat 的目录')
    suite = project / '~temp/tests' / datetime.now().strftime('bat-visible-%Y%m%d-%H%M%S-%f')
    suite.mkdir(parents=True)
    old_logs = set((root / '~temp/logs').glob('telegg-*.log'))
    baseline = chrome_windows()
    started = time.monotonic()
    window_seconds = window_pid = None
    phases = {}
    timed_out = False
    with (suite / 'console.log').open('wb') as output:
        process = subprocess.Popen(['cmd', '/d', '/c', 'download.bat', '--debug-window', 'visible'],
                                   cwd=root, stdin=subprocess.PIPE, stdout=output,
                                   stderr=subprocess.STDOUT)
        process.stdin.write(b'q\n\n')
        process.stdin.close()
        while process.poll() is None:
            elapsed = time.monotonic() - started
            windows = chrome_windows()
            if window_seconds is None:
                parents = process_parents()
                for handle, pid in windows.items():
                    if handle not in baseline and owned(pid, process.pid, parents):
                        window_seconds, window_pid = round(elapsed, 3), pid
                        print(json.dumps({'chrome_window_visible_seconds': window_seconds,
                                          'chrome_pid': pid}), flush=True)
                        break
            console = (suite / 'console.log').read_text(encoding='utf-8', errors='replace')
            for label in ('运行环境就绪', '启动浏览器驱动...', '启动 Chrome...',
                          '连接 Telegram 网页...', '检查 Telegram 登录...',
                          'Telegram 已登录', '请输入数字选择'):
                if label in console and label not in phases:
                    phases[label] = round(elapsed, 3)
            if elapsed > args.timeout:
                timed_out = True
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                break
            time.sleep(.1)
        code = process.wait()
    new_logs = set((root / '~temp/logs').glob('telegg-*.log')) - old_logs
    stage_lines = [line for p in sorted(new_logs) for line in p.read_text(encoding='utf-8').splitlines()
                   if 'STARTUP_' in line or 'RUN_EXIT' in line]
    result = dict(exit=code, seconds=round(time.monotonic() - started, 3),
                  timed_out=timed_out, chrome_window_visible_seconds=window_seconds,
                  chrome_pid=window_pid, phases=phases, stages=stage_lines)
    result['passed'] = window_seconds is not None and code == 0 and not timed_out
    (suite / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'suite': str(suite), **result}, ensure_ascii=False), flush=True)
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
