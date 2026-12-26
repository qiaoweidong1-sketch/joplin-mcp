"""Windows setup and maintenance. Run inside the project virtual environment."""

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import runtime_config as cfg

try:
    import tomllib
except ImportError:
    import tomli as tomllib

HERE = Path(__file__).resolve().parent
CFG = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
PY = Path(sys.executable).absolute()


def settings(write, lang="", port=None):
    port = cfg.get_port(port)
    if not re.fullmatch(r"[A-Za-z0-9_+.-]*", lang):
        raise ValueError("OCR 语言参数非法")
    return f'''[mcp_servers.joplin]
command = {json.dumps(str(PY), ensure_ascii=False)}
args = {json.dumps([str(HERE / "server.py"), "--write" if write else "--read-only"], ensure_ascii=False)}
enabled = true
startup_timeout_sec = 60
tool_timeout_sec = 360
env = {{ JOPLIN_ENABLE_WRITE = "{int(write)}", JOPLIN_OCR_LANG = "{lang}", JOPLIN_PORT = "{port}" }}
'''


def merge(raw, section):
    old = tomllib.loads(raw)
    lines = raw.splitlines(keepends=True)
    keep = []
    skip = False
    for line in lines:
        if re.match(r'^\s*\[\[?\s*["\'\w-]', line):
            skip = bool(re.match(r"^\s*\[\s*mcp_servers\s*\.\s*joplin\s*[.\]]", line))
        if not skip:
            keep.append(line)
    head = "".join(keep).rstrip()
    text = (head + "\n\n" if head else "") + section
    new = tomllib.loads(text)
    if new["mcp_servers"].pop("joplin") != tomllib.loads(section)["mcp_servers"]["joplin"]:
        raise ValueError("配置冲突")
    old.setdefault("mcp_servers", {}).pop("joplin", None)
    if old != new:
        raise ValueError("其他设置可能变化，已停止")
    return text


def install(write):
    os.environ["JOPLIN_ENABLE_WRITE"] = str(int(write))
    port = cfg.discover_port()
    os.environ[cfg.PORT_KEY] = str(port)
    import keyring

    import server

    j = server.j
    if not keyring.get_password("joplin_mcp", "token"):
        import getpass

        value = getpass.getpass("请在本机粘贴 Web Clipper Token（隐藏输入）：").strip()
        if not value:
            raise ValueError("未输入令牌")
        j.TOKEN = value
        try:
            j.paged("/folders", 1, "id", limit=1)
        except Exception:
            raise RuntimeError("验证失败，请复制这台电脑 Web Clipper 页中的令牌并重试。") from None
        keyring.set_password("joplin_mcp", "token", value)
    tools = asyncio.run(j.mcp.list_tools())
    if write:
        import tkinter

        root = tkinter.Tk()
        root.withdraw()
        root.destroy()
        if "apply_batch" not in [x.name for x in tools]:
            raise RuntimeError("写入工具未注册")
    status = asyncio.run(server.health_check())
    print("Tools:", len(tools), status)
    if not status["joplin"]:
        raise RuntimeError("请确认 Joplin 已开启，并检查凭据管理器中本机令牌是否有效")
    lang = ""
    exe = (
        shutil.which("tesseract")
        or Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Tesseract-OCR/tesseract.exe"
    )
    if Path(exe).is_file():
        try:
            langs = (
                subprocess.check_output([str(exe), "--list-langs"], timeout=6)
                .decode(errors="ignore")
                .split()
            )
            lang = "+".join(x for x in ("chi_sim", "eng") if x in langs)
        except Exception:
            pass
    os.environ["JOPLIN_OCR_LANG"] = lang
    subprocess.run([str(PY), str(HERE / "check.py"), "--installed"], check=True)
    section = settings(write, lang)
    (HERE / "manual-config.toml").write_text(section, encoding="utf8")
    update_config(CFG, section)
    print("已配置", CFG, "写入模式", write, "OCR", lang or "Joplin")
    print("请完全退出桌面端并重新打开本地会话。")


def update_config(path, section):
    """Validate before making a backup. Never replace a concurrently edited file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes() if path.exists() else b""
    result = merge(raw.decode("utf-8-sig"), section).encode("utf8")
    if raw == result:
        return
    if raw:
        bak = path.with_name(
            "config.toml.before-joplin-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        )
        shutil.copy2(path, bak)
        print("已备份", bak)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(result)
        tmp.flush()
        os.fsync(tmp.fileno())
    if (path.read_bytes() if path.exists() else b"") != raw:
        Path(tmp.name).unlink()
        raise ValueError("配置已变化，请重新运行")
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def indexing():
    if CFG.exists():
        opts = read_settings()
        for key in (cfg.OCR_KEY, cfg.PORT_KEY):
            if key in opts.get("env", {}):
                os.environ[key] = opts["env"][key]
    import knowledge as k

    books = k.j.list_notebooks()
    for i, x in enumerate(books, 1):
        print(i, x["path"])
    ids = [int(x) for x in input("选择笔记本编号，多个用空格分隔：").split()]
    if not ids or min(ids) < 1 or max(ids) > len(books):
        raise ValueError("编号无效")
    selected = {books[i - 1]["id"] for i in ids}
    subtree = input("包括子目录？[y/N] ").lower() == "y"
    vector = input("使用本地 Ollama bge-m3 向量？[y/N] ").lower() == "y"
    force = input("强制刷新已有 OCR？[y/N] ").lower() == "y"
    interval = int(input("每隔多少分钟重扫？直接回车为单次：") or 0)
    if interval < 0:
        raise ValueError()
    while True:
        folders = set(selected)
        books = k.j.list_notebooks()
        if subtree:
            while True:
                n = len(folders)
                folders.update(b["id"] for b in books if b["parent_id"] in folders)
                if n == len(folders):
                    break
        for folder in sorted(folders):
            try:
                print(k.j.path_for(folder))
                refresh = force
                while True:
                    stats = k.sync_index(folder, refresh_ocr=refresh)
                    refresh = False
                    print(stats)
                    if not stats["remaining"]:
                        break
                if vector:
                    while True:
                        pending = k.build_vectors(folder)["remaining"]
                        print("待处理向量", pending)
                        if not pending:
                            break
            except Exception as e:
                print("此目录未完成", type(e).__name__, "请检查服务、附件或模型")
        if not interval:
            break
        force = False
        print("等待下一次扫描，Ctrl+C 退出")
        time.sleep(interval * 60)


def read_settings():
    if not CFG.exists():
        return {}
    try:
        return (
            tomllib.loads(CFG.read_text(encoding="utf-8-sig"))
            .get("mcp_servers", {})
            .get("joplin", {})
        )
    except (ValueError, OSError, AttributeError):
        raise RuntimeError("无法读取 Codex TOML，未修改配置。") from None


def diagnose():
    opts = read_settings()
    args = opts.get("args", [])
    configured = (
        bool(args) and Path(args[0]) == HERE / "server.py" and Path(opts.get("command", "")) == PY
    )
    env = opts.get("env", {})
    if not configured:
        print("未配置本包或 Python 路径不同。以下仅检查当前目录，不运行其他配置中的程序。")
    if opts.get("enabled") is False:
        print("注意：Codex 中已禁用此 MCP。")
    flags = args[1:] if configured else ["--read-only"]
    write, source = cfg.write_mode(flags, env)
    for key in (cfg.WRITE_FLAG, cfg.PORT_KEY, cfg.OCR_KEY):
        if configured and key in env:
            os.environ[key] = env[key]
    os.environ[cfg.WRITE_FLAG] = str(int(write))
    import server

    server.j.WRITE_SOURCE = source
    info = asyncio.run(server.health_check())
    print("配置文件", CFG, "当前项目匹配", configured)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    if not configured or not info["joplin"] or opts.get("enabled") is False:
        raise RuntimeError("诊断尚未通过。请检查端口、令牌、配置路径及启用状态。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="安装和检查 Joplin MCP。默认只读。")
    parser.add_argument(
        "command", choices=("readonly", "write", "diagnose", "index"), nargs="?", default="readonly"
    )
    name = parser.parse_args(argv).command
    if name == "diagnose":
        diagnose()
    elif name == "index":
        indexing()
    else:
        install(name == "write")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        message = (
            str(e) if type(e) in (ValueError, RuntimeError) else "请检查依赖和配置，参见 README"
        )
        print("未完成", type(e).__name__, message)
        sys.exit(1)
