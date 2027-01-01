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

import tomlkit

import runtime_config as cfg
import updates
from access import ALLOW, DENY, Policy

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


EXTRA_KEYS = (
    cfg.CONFIRM_KEY,
    "JOPLIN_DATA_DIR",
    ALLOW,
    DENY,
    "JOPLIN_AUTO_INDEX",
    "JOPLIN_INDEX_MINUTES",
)


def merge(raw, section):
    """Update only the fields owned by setup, even with quoted keys or a nested env table."""
    before = tomllib.loads(raw)
    incoming = tomllib.loads(section)["mcp_servers"]["joplin"]
    old = before.get("mcp_servers", {}).get("joplin")
    if old is None:
        text = (raw.rstrip() + "\n\n" if raw.strip() else "") + section
        expected = incoming
    else:
        if "url" in old:
            raise ValueError("已存在同名 HTTP 服务，请先核对配置。")
        from copy import deepcopy

        expected = deepcopy(old)
        doc = tomlkit.parse(raw)
        dest = doc["mcp_servers"]["joplin"]
        for key, val in incoming.items():
            if key == "env":
                if key not in dest:
                    dest[key] = tomlkit.inline_table()
                for name, value in val.items():
                    if dest[key].get(name) != value:
                        dest[key][name] = value
                expected.setdefault("env", {}).update(val)
            elif key in ("command", "args") or key not in old:
                if dest.get(key) != val:
                    dest[key] = val
                expected[key] = val
        text = tomlkit.dumps(doc)
    before.setdefault("mcp_servers", {})["joplin"] = expected
    if tomllib.loads(text) != before:
        raise ValueError("检测到其他设置可能变化，已停止")
    return text


def apply_environment(opts):
    for key in (cfg.PORT_KEY, cfg.OCR_KEY, *EXTRA_KEYS):
        if key in opts.get("env", {}):
            os.environ[key] = opts["env"][key]
    Policy.load()
    cfg.local_data_dir()


def rollback():
    """Switch only the entry point to the previous locally installed version."""
    current = read_settings()
    if not current or not current.get("args"):
        raise ValueError("没有可回退的本机配置。")
    apply_environment(current)
    restricted = Policy.load().restricted
    for path in sorted(CFG.parent.glob("config.toml.before-joplin-*"), reverse=True):
        if path.is_symlink() or not path.is_file():
            continue
        old = (
            tomllib.loads(path.read_text(encoding="utf-8-sig"))
            .get("mcp_servers", {})
            .get("joplin", {})
        )
        if not old.get("args") or not old.get("command"):
            continue
        script = Path(old["args"][0])
        exe = Path(old["command"])
        if script == Path(current["args"][0]) or script.name != "server.py":
            continue
        if (
            not script.is_absolute()
            or not exe.is_absolute()
            or not script.is_file()
            or not exe.is_file()
        ):
            continue
        expected = (
            script.parent / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        )
        if exe != expected or not (script.parent / "joplin_core.py").is_file():
            continue
        if restricted and not (script.parent / "access.py").is_file():
            raise ValueError("旧版不支持笔记本访问限制，已停止回退。")
        print("将改为", script, "并恢复为只读。备份与笔记不会改变。")
        if input("确认该旧版本可信并回退？[y/N] ").strip().lower() != "y":
            print("已取消")
            return
        if read_settings() != current:
            raise ValueError("配置已变化，请重新核对")
        section = tomlkit.parse(settings(False, os.environ.get(cfg.OCR_KEY, "")))
        entry = section["mcp_servers"]["joplin"]
        entry["command"] = str(exe)
        entry["args"] = [str(script), "--read-only"]
        update_config(CFG, tomlkit.dumps(section))
        print("已回退，请重启 Codex。")
        return
    raise ValueError("未找到仍在本机的其他已安装版本。请保留旧目录与配置备份。")


def inherited_write_mode(previous):
    """Keep an explicitly enabled local mode. Fresh or unrecognized setups stay read-only."""
    args = previous.get("args", [])
    return (
        previous.get("enabled", True) is True
        and isinstance(args, list)
        and len(args) == 2
        and Path(args[0]).name == "server.py"
        and args[1] == "--write"
        and not previous.get("url")
    )


def install(write):
    pinned = os.environ.get(cfg.PORT_KEY)
    previous = read_settings()
    if write is None:
        # Never infer permission from the ambient environment on an unattended upgrade.
        write = inherited_write_mode(previous)
        print("沿用本机已开启的写入模式，每次写入仍需本人确认。" if write else "默认只读模式。")
    apply_environment(previous)
    # Keep the configured profile pinned on upgrades, unless explicitly overridden.

    os.environ["JOPLIN_ENABLE_WRITE"] = str(int(write))
    if pinned is not None:
        os.environ[cfg.PORT_KEY] = pinned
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
        if not {"apply_batch", "apply_notebook_changes"} <= {x.name for x in tools}:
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
    lang = previous.get("env", {}).get(cfg.OCR_KEY, "") or lang
    os.environ["JOPLIN_OCR_LANG"] = lang
    subprocess.run([str(PY), str(HERE / "check.py"), "--installed"], check=True)
    if read_settings() != previous:
        raise ValueError("检查期间配置已变更，请重新核对")
    doc = tomlkit.parse(settings(write, lang))
    for key in EXTRA_KEYS:
        if key in os.environ:
            doc["mcp_servers"]["joplin"]["env"][key] = os.environ[key]
    section = tomlkit.dumps(doc)
    (HERE / "manual-config.toml").write_text(section, encoding="utf8")
    update_config(CFG, section)
    print("已配置", CFG, "写入模式", write, "OCR", lang or "Joplin")
    if previous.get("enabled") is False:
        print("已保留 enabled=false，需手动启用此服务。")
    print("请完全退出桌面端并重新打开本地会话。")


def update_config(path, section, *, expected=None):
    """Validate before making a backup. Never replace a concurrently edited file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes() if path.exists() else b""
    if expected is not None and raw != expected:
        raise ValueError("配置文件已改变，请重新打开管理器")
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
        apply_environment(read_settings())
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


def configure_auto():
    from index_worker import INTERVAL, MODE
    from index_worker import settings as parse

    opts = read_settings()
    if opts.get("command") != str(PY) or (opts.get("args") or [""])[0] != str(HERE / "server.py"):
        raise ValueError("请先安装当前版本")
    print("开启后会在本机缓存可访问的笔记正文及 OCR 文本。不会写回笔记或生成向量。")
    mode = (
        input("0 关闭，all 全部，或输入笔记本 ID（含子目录，多个用英文逗号分隔）：").strip().lower()
    )
    interval = (input("刷新间隔（分钟，默认 30）：").strip() or "30") if mode != "0" else "30"
    env = {MODE: mode, INTERVAL: interval}
    parse(env)
    if input("输入 YES 保存到 Codex 配置：").strip() != "YES":
        return
    if opts != read_settings():
        raise ValueError("配置已变化")
    update_config(CFG, tomlkit.dumps({"mcp_servers": {"joplin": {"env": env}}}))
    print("已保存。请完全退出并重新启动 Codex。")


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
    if configured:
        apply_environment(opts)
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
        "command",
        choices=(
            "readonly",
            "write",
            "upgrade",
            "diagnose",
            "index",
            "auto-index",
            "check-update",
            "rollback",
        ),
        nargs="?",
        default="readonly",
    )
    name = parser.parse_args(argv).command
    if name == "check-update":
        updates.check()
    elif name == "rollback":
        rollback()
    elif name == "upgrade":
        install(None)
    elif name == "diagnose":
        diagnose()
    elif name == "auto-index":
        configure_auto()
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
