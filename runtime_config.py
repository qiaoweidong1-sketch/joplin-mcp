"""Shared settings for the installer, diagnostics and the stdio process."""

import os
from pathlib import Path

import httpx

VERSION = "1.5.0"
CONFIRM_KEY = "JOPLIN_CONFIRM_SECONDS"


def confirmation_seconds(env=None):
    value = int((os.environ if env is None else env).get(CONFIRM_KEY, "150"))
    if not 30 <= value <= 300:
        raise ValueError("确认窗口时限为 30–300 秒")
    return value


DEFAULT_PORT = 41184
CLIPPER_PORTS = range(DEFAULT_PORT, 41195)
WRITE_FLAG = "JOPLIN_ENABLE_WRITE"
PORT_KEY = "JOPLIN_PORT"
OCR_KEY = "JOPLIN_OCR_LANG"
MODEL = "bge-m3"
OLLAMA = "http://127.0.0.1:11434"


def get_port(value=None):
    raw = str(value if value is not None else os.getenv(PORT_KEY, DEFAULT_PORT))
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 5 or not 1 <= int(raw) <= 65535:
        raise ValueError("JOPLIN_PORT 应为 1 到 65535 的端口号")
    return int(raw)


def base_url(port):
    return f"http://127.0.0.1:{get_port(port)}"


def probe_clipper(port, timeout=2):
    # Never include credentials in discovery requests.
    try:
        response = httpx.get(
            base_url(port) + "/ping", timeout=timeout, trust_env=False, follow_redirects=False
        )
        return response.status_code == 200 and response.text.strip() == "JoplinClipperServer"
    except httpx.HTTPError:
        return False


def discover_port():
    """Only the installer discovers ports. Live sessions never switch profiles."""
    candidates = [get_port()] if PORT_KEY in os.environ else CLIPPER_PORTS
    found = [p for p in candidates if probe_clipper(p, timeout=0.75)]
    if not found:
        raise RuntimeError("未检测到本机 Joplin。开启 Web Clipper，必要时指定 JOPLIN_PORT 后重试。")
    if len(found) > 1:
        raise RuntimeError("检测到多个 Joplin 服务，请先用 JOPLIN_PORT 指定当前配置的端口。")
    return found[0]


def write_mode(args, env):
    """The command-line switch always wins. Only an explicit 1 enables legacy writes."""
    if list(args) == ["--write"]:
        return True, "argument"
    if list(args) == ["--read-only"]:
        return False, "argument"
    if args:
        raise ValueError("启动参数只能为 --write 或 --read-only")
    return env.get(WRITE_FLAG) == "1", "environment" if WRITE_FLAG in env else "default"


def ollama_status():
    """GET metadata only. Never start, pull or contact a model for diagnosis."""
    try:
        r = httpx.get(OLLAMA + "/api/tags", timeout=1.5, trust_env=False, follow_redirects=False)
        r.raise_for_status()
        names = {item.get("name") or item.get("model") for item in r.json()["models"]}
        return {
            "reachable": True,
            "model": MODEL,
            "installed": bool({MODEL, MODEL + ":latest"} & names),
        }
    except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
        return {"reachable": False, "model": MODEL, "installed": None}


def local_data_dir():
    value = os.environ.get("JOPLIN_DATA_DIR")
    if value:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("JOPLIN_DATA_DIR 必须是绝对路径")
        return path
    return Path(os.getenv("LOCALAPPDATA") or Path.home()) / "JoplinMCP5"
