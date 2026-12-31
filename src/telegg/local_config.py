"""读取项目本地配置中的运行数据目录。"""

import json
from pathlib import Path
from urllib.parse import urlsplit

CONFIG_FILE = Path(__file__).resolve().parents[2] / 'config' / 'config.local.json'


def checked_proxy(value: str) -> str:
    """明确配置浏览器代理，不修改 Windows 的系统代理。"""
    try:
        url = urlsplit(value)
        valid = (url.scheme in {'http', 'https', 'socks5'} and url.hostname and url.port
                 and not url.username and not url.password and url.path in ('', '/')
                 and not url.query and not url.fragment)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ValueError('代理地址须为 http://主机:端口、https://主机:端口 或 socks5://主机:端口')
    return value.rstrip('/')


def load_proxy() -> str | None:
    config = json.loads(CONFIG_FILE.read_text(encoding='utf-8-sig'))
    value = config.get('proxy')
    return checked_proxy(value) if value is not None else None


def load_paths() -> dict[str, Path]:
    config = json.loads(CONFIG_FILE.read_text(encoding='utf-8-sig'))
    if not isinstance(config, dict):
        raise ValueError('本地配置必须是 JSON 对象')
    paths = {}
    for key in ('output', 'staging', 'partials', 'chrome_profile', 'scan_records', 'test_artifacts'):
        value = config.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'本地配置缺少有效的 {key}：{CONFIG_FILE}')
        paths[key] = checked_path(value, key)
    return paths


def checked_path(value: str | Path, label: str) -> Path:
    """禁止配置和输出覆盖参数重新引入已停用的目录。"""
    path = Path(value)
    if any(part.casefold() == '~local' for part in path.parts):
        raise ValueError(f'{label} 指向已停用的本机目录；请先迁移该目录并更新配置')
    resolved = path.resolve()
    if any(part.casefold() == '~local' for part in resolved.parts):
        raise ValueError(f'{label} 解析到已停用的本机目录；请更新路径或目录链接')
    return resolved
