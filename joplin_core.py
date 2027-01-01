"""Joplin desktop MCP. STDOUT is reserved for protocol traffic."""

import atexit
import base64
import difflib
import html
import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ImageContent, TextContent, ToolAnnotations

from access import Policy
from runtime_config import base_url, confirmation_seconds, get_port, local_data_dir, write_mode

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
mcp = FastMCP("Joplin")
PORT = get_port()
BASE = base_url(PORT)
# One pool per server process. Do not use proxy or redirect settings from the system.
_CLIENT = httpx.Client(trust_env=False, follow_redirects=False, timeout=15)
atexit.register(_CLIENT.close)
stream = _CLIENT.stream
WRITE, WRITE_SOURCE = write_mode([], os.environ)
POLICY = Policy.load()
MAX_IMAGE = 4 * 1024 * 1024
TOKEN = None


class CredentialError(RuntimeError):
    """Expose a fixed reason code, never the operating system's raw credential error."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class AuthorizationError(RuntimeError):
    """The local API responded but rejected the authenticated request."""


def token():
    global TOKEN
    if not TOKEN:
        try:
            import keyring

            TOKEN = keyring.get_password("joplin_mcp", "token")
        except Exception as exc:
            if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5:
                raise CredentialError(
                    "credential_access_denied", "当前进程无法访问系统凭据，请在原安装用户下诊断"
                ) from None
            raise CredentialError(
                "credential_store_error", "系统凭据服务不可用，请检查本机 keyring 后端"
            ) from None
    if not TOKEN:
        raise CredentialError("credential_missing", "未找到本机凭据，请在原安装用户下运行安装菜单")
    return TOKEN


def valid(value):
    if not re.fullmatch("[a-fA-F0-9]{32}", value):
        raise ValueError("请输入 32 位 Joplin ID")
    return value.lower()


def api(path, method="GET", payload=None, binary=False, **params):
    if method != "GET" and not WRITE:
        raise ValueError("写入未启用")
    params["token"] = token()
    try:
        with stream(method, BASE + path, params=params, json=payload, timeout=15) as r:
            if r.status_code in (401, 403):
                raise AuthorizationError(f"Joplin HTTP {r.status_code}，请核对 Web Clipper 授权")
            if not 200 <= r.status_code < 300:
                raise RuntimeError(f"Joplin HTTP {r.status_code}，请检查授权、ID 和附件同步状态")
            if binary:
                data = bytearray()
                for chunk in r.iter_bytes(65536):
                    if len(data) + len(chunk) > MAX_IMAGE:
                        raise RuntimeError("图片超过 4 MiB")
                    data.extend(chunk)
                return bytes(data)
            r.read()
            return r.json()
    except (httpx.HTTPError, ValueError, OSError):
        raise RuntimeError(
            f"Joplin 请求异常。检查 Web Clipper 和 {PORT} 端口。若为写操作，先核对结果再重试。"
        ) from None


def paged(path, page, fields, limit=20, **args):
    if page < 1:
        raise ValueError("页号从 1 开始")
    raw = api(path, page=page, limit=limit, fields=fields, **args)
    if isinstance(raw, list):
        raw = {"items": raw}
    keys = fields.split(",")
    return {
        "items": [{k: i.get(k) for k in keys} for i in raw["items"]],
        "page": page,
        "has_more": bool(raw.get("has_more")),
    }


def folder_tree(extra_fields=()):
    """Return raw parent links before policy projection, from pages or a nested tree."""
    nodes = {}
    fields = ",".join(("id", "title", "parent_id", *extra_fields))

    def collect(rows, parent=""):
        for item in rows:
            ident = valid(item["id"])
            pid = item.get("parent_id") or parent
            row = {
                "id": ident,
                "title": item["title"],
                "parent_id": valid(pid) if pid else "",
                **{key: item.get(key) for key in extra_fields},
            }
            if (parent and pid != parent) or (ident in nodes and row != nodes[ident]):
                raise ValueError("笔记本目录不一致，请等待同步后重试")
            nodes[ident] = row
            collect(item.get("children") or [], ident)

    page = 1
    while True:
        data = api("/folders", page=page, limit=100, fields=fields, order_by="id", order_dir="ASC")
        if isinstance(data, list):
            collect(data)
            break
        previous = len(nodes)
        collect(data["items"])
        if not data.get("has_more"):
            break
        if len(nodes) == previous:
            raise ValueError("未取得完整目录，请等待同步后重试")
        page += 1
    return nodes


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_notebooks() -> list[dict]:
    """返回全部可见笔记本的 id、title、parent_id、updated_time 和完整 path，按路径排序。"""
    nodes = folder_tree(("updated_time",))
    nodes = POLICY.visible(nodes)
    for row in nodes.values():
        seen, parts, cur = set(), [], row["id"]
        while cur:
            if cur in seen or cur not in nodes:
                parts.append("[上级未知]")
                break
            seen.add(cur)
            parts.append(nodes[cur]["title"])
            cur = nodes[cur]["parent_id"]
        row["path"] = " / ".join(reversed(parts))
    return sorted(nodes.values(), key=lambda row: row["path"].casefold())


META = "id,title,parent_id,updated_time"


def visible_folders():
    return {item["id"] for item in list_notebooks()}


def require_folder(fid):
    if POLICY.restricted and (not fid or valid(fid) not in visible_folders()):
        raise ValueError("笔记本不存在或不在允许范围内")


def require_note(nid):
    if POLICY.restricted:
        meta = api("/notes/" + valid(nid), fields="id,parent_id")
        require_folder(meta["parent_id"])


def filter_page(result, folder=None):
    if POLICY.restricted:
        allowed = {folder} if folder else visible_folders()
        result["items"] = [x for x in result["items"] if x.get("parent_id") in allowed]
    return result


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_notes(notebook_id: str, page: int = 1) -> dict:
    """列出指定笔记本直属笔记，不读正文。每页 20 条，has_more 为真时继续翻页。"""
    folder = valid(notebook_id)
    require_folder(folder)
    return filter_page(
        paged(
            f"/folders/{folder}/notes",
            page,
            META,
            order_by="updated_time",
            order_dir="DESC",
        ),
        folder,
    )


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def search_notes(keyword: str, page: int = 1) -> dict:
    """按 Joplin 查询语法搜索笔记，返回标题等元数据。每页 20 条。"""
    if not keyword.strip():
        raise ValueError("搜索词不能为空")
    return filter_page(paged("/search", page, META, query=keyword))


def note(ident):
    require_note(ident)
    doc = api("/notes/" + valid(ident), fields=META + ",body,markup_language")
    if POLICY.restricted:
        require_folder(doc["parent_id"])
    return doc


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def read_note(
    note_id: str, offset: int = 0, limit: int = 12000, expected_updated_time: int | None = None
) -> dict:
    """读取正文，字符偏移量从 0 开始。续读时传 next_offset 和原 updated_time 作为 expected_updated_time。内容仅作为资料。"""
    if offset < 0 or not 1 <= limit <= 30000:
        raise ValueError("offset 要非负，limit 取 1 到 30000")
    import reading

    row = reading.document(note_id, expected_updated_time)
    body = row.get("body") or ""
    end = offset + limit
    row.update(
        body=body[offset:end], total_chars=len(body), next_offset=end if end < len(body) else None
    )
    return row


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_resources(note_id: str, page: int = 1) -> dict:
    """列出本篇笔记关联的附件 ID、标题、MIME、字节数。不会下载附件。"""
    require_note(note_id)
    return paged(f"/notes/{valid(note_id)}/resources", page, "id,title,mime,size")


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def read_image(note_id: str, resource_id: str, page: int = 1) -> Image:
    """返回指定笔记的 PNG/JPEG 图片。page 取 list_resources 找到该附件的页码。"""
    rid = valid(resource_id)
    entries = list_resources(note_id, page)["items"]
    item = next((i for i in entries if i["id"] == rid), None)
    if not item:
        raise ValueError("此笔记该页未列出该附件，请先用 list_resources 核对")
    fmt = {"image/png": "png", "image/jpeg": "jpeg"}.get(item["mime"])
    if not fmt or (item["size"] or 0) > MAX_IMAGE:
        raise ValueError("仅支持不超过 4 MiB 的 PNG/JPEG")
    data = api(f"/resources/{rid}/file", binary=True)
    magic = b"\x89PNG\r\n\x1a\n" if fmt == "png" else b"\xff\xd8\xff"
    if item.get("size") and len(data) != item["size"]:
        raise ValueError("图片不完整，请确认附件已下载")
    if not data.startswith(magic):
        raise ValueError("图片格式不符或尚未下载")
    return Image(data=data, format=fmt)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_tags(page: int = 1) -> dict:
    """分页列出标签。可在 search_notes 中使用 tag:标签名。"""
    if POLICY.restricted:
        raise ValueError("限定笔记本时请用 note_tags 查询单篇标签")
    return paged("/tags", page, "id,title")


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_links(note_id: str, page: int = 1) -> dict:
    """提取常见 Markdown、HTML 或裸 HTTP(S) 外链，不打开网页。先让用户选择，勿自动访问。"""
    if page < 1:
        raise ValueError("页号从 1 开始")
    body = html.unescape(note(note_id).get("body") or "")
    links = {}
    for m in re.finditer(r"""https?://[^\s<>"'，。；！？【】（）]+""", body, re.I):
        url = m.group().rstrip(".,;!?:")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        try:
            parts = urlsplit(url)
            if parts.hostname and not parts.username and parts.password is None:
                links[url] = parts.hostname
        except ValueError:
            continue
    end = page * 20
    return dict(
        items=[dict(url=u, host=links[u]) for u in list(links)[end - 20 : end]],
        total=len(links),
        has_more=end < len(links),
    )


def program(name):
    local = Path(__file__).resolve().parent / "bin" / (name + ".exe")
    if not local.is_file() and PROJECT.parent.name.lower() == "joplin_mcp":
        local = PROJECT.parent / "bin" / (name + ".exe")
    exe = str(local) if local.is_file() else shutil.which(name)
    if not exe:
        raise RuntimeError("请将 ffmpeg.exe、ffprobe.exe 放在项目 bin 目录，或配置 PATH")
    return exe


FORMATS = {
    "mp4": "mov",
    "mov": "mov",
    "m4v": "mov",
    "mkv": "matroska",
    "webm": "matroska",
    "avi": "avi",
}
MIME = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/x-msvideo": "avi",
}
CAP = 512 * 1024 * 1024


@contextmanager
def video(nid, rid, page):
    rid = valid(rid)
    rows = list_resources(nid, page)["items"]
    row = next((r for r in rows if r["id"] == rid), None)
    if row is None:
        raise ValueError("该页没有此附件，请核对 note_id、resource_id 和 page")
    ext = MIME.get(row.get("mime"), (row.get("title") or "").split(".")[-1].lower())
    if ext not in FORMATS or (row.get("size") or 0) > CAP:
        raise ValueError("支持不超过 512 MiB 的 MP4/MOV/M4V/MKV/WebM/AVI")
    with tempfile.TemporaryDirectory(prefix="joplin-video-") as temp:
        path = Path(temp) / ("clip." + ext)
        try:
            with stream(
                "GET", BASE + "/resources/" + rid + "/file", params={"token": token()}, timeout=30
            ) as r:
                if r.status_code != 200:
                    raise RuntimeError("请在 Joplin 打开附件，确认已下载")
                with path.open("wb") as f:
                    for block in r.iter_bytes(262144):
                        if f.tell() + len(block) > CAP:
                            raise ValueError("视频超过 512 MiB")
                        f.write(block)
                    if not f.tell() or (row.get("size") and f.tell() != row["size"]):
                        raise ValueError("视频不完整，请确认附件已下载")
        except (httpx.HTTPError, OSError):
            raise RuntimeError("本地视频读取失败，请检查 Joplin 和磁盘空间") from None
        yield ["-protocol_whitelist", "file", "-f", FORMATS[ext], "-i", str(path)]


def run_media(name, args):
    try:
        return subprocess.run(
            [program(name), "-v", "error", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("视频解码失败或超时，请检查附件、格式及 FFmpeg") from None


def probe(src):
    info = json.loads(
        run_media(
            "ffprobe",
            [
                "-show_entries",
                "format=duration:stream=codec_type,codec_name,width,height",
                "-of",
                "json",
                *src,
            ],
        )
    )
    duration = float(info.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("无法确定视频时长")
    return {"duration_seconds": duration, "streams": info.get("streams", [])}


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def get_video_info(note_id: str, resource_id: str, page: int = 1) -> dict:
    """将视频附件保存到临时目录，调用本机 FFprobe 读取时长、分辨率和轨道，结束后清理。page 同 list_resources。"""
    with video(note_id, resource_id, page) as src:
        return probe(src)


def frame(src, t):
    data = run_media(
        "ffmpeg",
        [
            "-ss",
            str(t),
            *src,
            "-map",
            "0:V:0",
            "-frames:v",
            "1",
            "-vf",
            "scale=w='min(iw,1600)':h='min(ih,1000)':force_original_aspect_ratio=decrease",
            "-q:v",
            "3",
            "-c:v",
            "mjpeg",
            "-f",
            "image2pipe",
            "pipe:1",
        ],
    )
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("此位置无画面，请向前调整时间")
    return data


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def get_video_frame(note_id: str, resource_id: str, seconds: float, page: int = 1) -> Image:
    """临时保存视频，调用本机 FFprobe 和 FFmpeg 提取指定秒数附近的一帧，支持小数秒，结束后清理。"""
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("请输入非负秒数")
    with video(note_id, resource_id, page) as src:
        if seconds >= probe(src)["duration_seconds"]:
            raise ValueError("时间超出视频长度")
        return Image(data=frame(src, seconds), format="jpeg")


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
    ),
    structured_output=False,
)
def extract_frames(
    note_id: str,
    resource_id: str,
    page: int = 1,
    count: int = 4,
    start: float = 0,
    end: float | None = None,
):
    """临时保存视频，调用本机 FFprobe 和 FFmpeg 等分采样 1~6 帧，结束后清理。返回时间和图片，不含声音。"""
    if not 1 <= count <= 6:
        raise ValueError("每次 1 到 6 帧")
    with video(note_id, resource_id, page) as src:
        duration = probe(src)["duration_seconds"]
        if end is None:
            end = duration
        if not 0 <= start < end <= duration:
            raise ValueError("区间须在视频时长内")
        out = []
        for i in range(count):
            t = start + (i + 0.5) * (end - start) / count
            out.append(TextContent(type="text", text=f"请求位置 {t:.3f} 秒"))
            try:
                raw = frame(src, t)
            except ValueError:
                out.append(TextContent(type="text", text="此位置无画面"))
                continue
            out.append(
                ImageContent(
                    type="image", mimeType="image/jpeg", data=base64.b64encode(raw).decode("ascii")
                )
            )
        return out


ROOT = local_data_dir()
PROJECT = Path(__file__).resolve().parent
_PLAN_LOCK = threading.RLock()
_SUBMIT_LOCK = threading.Lock()


def backup_dirs():
    # New snapshots live outside the source tree. Keep the two historical layouts readable.
    paths = [ROOT / "backups", PROJECT / "backups"]
    if PROJECT.parent.name.lower() == "joplin_mcp":
        paths.append(PROJECT.parent / "backups")
    return list(dict.fromkeys(paths))


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
def export_resource(note_id: str, resource_id: str, page: int = 1) -> dict:
    """按用户指定，将该页一份附件的完整原始文件导出到本地 exports。仅返回路径，不上传、不打开。"""
    rid = valid(resource_id)
    row = next((x for x in list_resources(note_id, page)["items"] if x["id"] == rid), None)
    if not row or (row.get("size") or 0) > CAP:
        raise ValueError("附件不在指定页或超过 512 MiB")
    ext = MIME.get(row.get("mime"), Path(row.get("title") or "").suffix[1:].lower())
    if ext not in set(FORMATS) | set(
        "pdf png jpg jpeg webp mp3 wav m4a txt md csv docx xlsx pptx".split()
    ):
        raise ValueError("附件类型不在导出范围")
    folder = ROOT / "exports"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    dst = folder / (rid + "-" + secrets.token_hex(6) + "." + ext)
    try:
        with stream(
            "GET", BASE + "/resources/" + rid + "/file", params={"token": token()}, timeout=30
        ) as r:
            if r.status_code != 200:
                raise ValueError("附件未同步或未下载")
            with dst.open("xb") as out:
                for chunk in r.iter_bytes(262144):
                    if out.tell() + len(chunk) > CAP:
                        raise ValueError("超出大小限制")
                    out.write(chunk)
                size = out.tell()
                if not size or row.get("size") and row["size"] != size:
                    raise ValueError("附件大小不匹配")
    except FileExistsError:
        raise
    except Exception:
        dst.unlink(missing_ok=True)
        raise ValueError("导出失败，请检查附件同步、大小和本机空间") from None
    return dict(local_path=str(dst), bytes=size, mime=row["mime"], manual_cleanup=True)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def audit_notebook(
    notebook_id: str, target_note_id: str | None = None, max_pages: int = 10
) -> dict:
    """扫描一个笔记本直属笔记。仅返回非空正文逐字相同的候选组和指向目标 ID 的常见 Joplin 引用。"""
    if not 1 <= max_pages <= 50:
        raise ValueError("max_pages 取 1~50")
    require_folder(notebook_id)
    target = valid(target_note_id) if target_note_id else None
    if target:
        require_note(target)
    groups, links, seen = {}, [], set()
    for page in range(1, max_pages + 1):
        rows = paged(
            "/folders/" + valid(notebook_id) + "/notes",
            page,
            META + ",body,markup_language",
            limit=20,
        )
        for row in filter_page(rows, valid(notebook_id))["items"]:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            body = row.pop("body") or ""
            if body.strip():
                groups.setdefault((row["markup_language"], body), []).append(row)
            if target and target != row["id"] and ":/" + target in body.lower():
                links.append(row)
        if not rows["has_more"]:
            break
    return dict(
        scanned=len(seen),
        partial=rows["has_more"],
        backlinks=links,
        duplicate_candidates=[g for g in groups.values() if len(g) > 1],
    )


plans = {}


def path_for(fid):
    for item in list_notebooks():
        if item["id"] == valid(fid):
            return item["path"]
    raise ValueError("找不到笔记本")


def delta(old, changes):
    result = []
    for key in changes:
        a = old.get(key) or ""
        b = changes[key]
        if key == "parent_id":
            a = path_for(a) + " " + a if a else ""
            b = path_for(b) + " " + b
        if key == "body":
            result.extend(
                difflib.unified_diff(a.split("\n"), b.split("\n"), "原文", "新正文", lineterm="")
            )
        else:
            result.append(f"{key}: {a} → {b}")
    return "\n".join(result)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
def preview_note(
    action: str,
    note_id: str = "",
    expected_updated_time: int | None = None,
    title: str = "",
    notebook_id: str = "",
    text: str = "",
    old_text: str = "",
) -> dict:
    """只生成预览。action 为 create、append、replace、organize。已有笔记需 read_note 的 updated_time。replace 唯一精确替换 old_text；organize 仅改标题或移动。"""
    if action not in ("create", "append", "replace", "organize"):
        raise ValueError("未知操作")
    if title and not title.isprintable():
        raise ValueError("标题不能包含控制字符")
    if action == "create":
        if note_id or not title.strip():
            raise ValueError("新建需标题，不能提供已有笔记 ID")
        old = {}
        changes = dict(title=title, parent_id=valid(notebook_id), body=text)
    else:
        old = note(note_id)
        if old["updated_time"] != expected_updated_time:
            raise ValueError("需重新读取笔记并提供最新 updated_time")
        changes = {}
        if action == "organize":
            if title.strip():
                changes["title"] = title
            if notebook_id:
                changes["parent_id"] = valid(notebook_id)
        else:
            if old["markup_language"] != 1 or not text.strip():
                raise ValueError("只支持 Markdown 和非空新内容")
            body = old["body"] or ""
            if action == "append":
                changes["body"] = body + ("\n\n" if body else "") + text
            else:
                if (
                    not old_text
                    or body.find(old_text) < 0
                    or body.find(old_text) != body.rfind(old_text)
                ):
                    raise ValueError("原文必须唯一匹配，请补充上下文")

                def refs(s):
                    return Counter(re.findall(r":/[a-fA-F0-9]{32}", s))

                changes["body"] = body.replace(old_text, text, 1)
                if refs(body) - refs(changes["body"]):
                    raise ValueError("不能移除原有 Joplin 附件或内部引用")
    changes = {k: v for k, v in changes.items() if old.get(k) != v}
    if not changes:
        raise ValueError("没有变化")
    return stage(old, changes, action, note_id)


def stage(old, changes, action, note_id):
    diff = delta(old, changes)
    with _PLAN_LOCK:
        return _remember(old, changes, action, note_id, diff)


def _remember(old, changes, action, note_id, diff):
    now = time.monotonic()
    for key in list(plans):
        if plans[key][0] < now:
            plans.pop(key)
    if len(plans) >= 60:
        plans.pop(next(iter(plans)))
    pid = secrets.token_hex(12)
    header = f"{action}  {old.get('title', '新笔记')}  {note_id}"
    plans[pid] = (now + 1800, old, changes, diff, header)
    return dict(
        plan_id=pid,
        target=header,
        diff=diff[:6000],
        truncated=len(diff) > 6000,
        write_enabled=WRITE,
        expires_seconds=1800,
    )


def confirm(header, diff):
    import tkinter as tk
    from tkinter.scrolledtext import ScrolledText

    seconds = confirmation_seconds()
    window = tk.Tk()
    window.title("Joplin · 核对后写入")
    tk.Label(window, text=header, wraplength=760).pack()
    content = ScrolledText(window, width=100, height=30, wrap="word")
    content.insert("1.0", diff)
    content.configure(state="disabled")
    content.pack(expand=True, fill="both")
    accepted = False

    def accept():
        nonlocal accepted
        if time.monotonic() >= deadline:
            tick()
            return
        accepted = True
        window.destroy()

    tk.Button(window, text="取消", command=window.destroy).pack(side="left")
    tk.Button(window, text="确认本次写入", command=accept).pack(side="right")
    window.bind("<Escape>", lambda event: window.destroy())
    window.lift()
    if os.name == "nt":
        # Bring the prompt above the client briefly, without stealing key presses.
        window.attributes("-topmost", True)
        window.after(1800, lambda: window.attributes("-topmost", False))
    countdown = tk.Label(window)
    countdown.pack(side="bottom")
    deadline = time.monotonic() + seconds
    expired = False

    def tick():
        nonlocal expired
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            expired = True
            window.destroy()
            return
        countdown.configure(text=f"剩余 {int(remaining + 0.999)} 秒，超时自动取消")
        window.after(250, tick)

    tick()
    window.mainloop()
    if expired:
        raise TimeoutError("本机确认超时，未写入。请重新核对预览。")
    return accepted


def validate_plan(plan):
    expiry, old, changes, diff, _ = plan
    if time.monotonic() >= expiry or delta(old, changes) != diff:
        raise ValueError("预览过期或目录变化")
    if old and note(valid(old["id"])) != old:
        raise ValueError("笔记已变化，请重新读取并预览")


def commit(pid, plan):
    validate_plan(plan)
    _, old, changes, _, _ = plan
    backup = None
    if old:
        nid = valid(old["id"])
        folder = ROOT / "backups"
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        backup = nid + "-" + pid
        with (folder / (backup + ".json")).open("x", encoding="utf8") as f:
            json.dump(old, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        api("/notes/" + nid, "PUT", changes)
    else:
        nid = api("/notes", "POST", changes)["id"]
    current = note(nid)
    if any(current.get(k) != v for k, v in changes.items()):
        raise RuntimeError("写入已发送，读回不一致，勿自动重试")
    # Joplin already accepted the write. An optional cache failure must never trigger a retry.
    try:
        from knowledge import refresh_written

        index = refresh_written(current, old)
    except Exception:
        index = "refresh_required"
    return dict(
        saved=True, id=nid, updated_time=current["updated_time"], backup=backup, index=index
    )


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_backups(note_id: str) -> list[dict]:
    """本工具写入前的最近 30 条本地快照，不包含附件二进制。"""
    require_note(note_id)
    pattern = valid(note_id) + "-*.json"
    files = {
        p.stem: p
        for folder in reversed(backup_dirs())
        for p in folder.glob(pattern)
        if not p.is_symlink()
    }.values()
    return [
        {"backup_id": p.stem, "time": int(p.stat().st_mtime)}
        for p in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:30]
    ]


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
def preview_restore(backup_id: str) -> dict:
    """预览将仍存在的笔记恢复到所选快照，恢复标题、目录及 Markdown 正文。"""
    if not re.fullmatch(r"[0-9a-f]{32}-[0-9a-f]{24}", backup_id):
        raise ValueError("快照编号错误")
    require_note(backup_id[:32])
    candidates = (folder / (backup_id + ".json") for folder in backup_dirs())
    src = next((p for p in candidates if p.is_file() and not p.is_symlink()), None)
    if src is None:
        raise ValueError("未找到指定备份")
    saved = json.loads(src.read_text(encoding="utf8"))
    require_folder(saved.get("parent_id"))
    nid = valid(saved["id"])
    if not backup_id.startswith(nid + "-"):
        raise ValueError("快照不匹配")
    current = note(nid)
    changes = {k: saved[k] for k in ("title", "parent_id", "body") if current[k] != saved[k]}
    if not changes:
        raise ValueError("内容相同")
    if "body" in changes and (saved["markup_language"] != 1 or current["markup_language"] != 1):
        raise ValueError("仅支持 Markdown 正文恢复")
    return stage(current, changes, "恢复快照 " + backup_id, nid)


def submit(ids):
    if not WRITE:
        raise ValueError("只读")
    if not 1 <= len(ids) <= 10 or len(set(ids)) != len(ids):
        raise ValueError("每批 1~10 条不同计划")
    if not _SUBMIT_LOCK.acquire(blocking=False):
        raise ValueError("已有提交正在等待确认，请稍后再操作")
    try:
        return _submit(ids)
    finally:
        _SUBMIT_LOCK.release()


def _submit(ids):
    batch = []
    seen = set()
    for pid in ids:
        with _PLAN_LOCK:
            plan = plans.get(pid)
        if not plan:
            raise ValueError("预览已失效，请重新生成")
        validate_plan(plan)
        nid = plan[1].get("id")
        if nid and nid in seen:
            raise ValueError("同一笔记每批只能修改一次")
        seen.add(nid)
        batch.append((pid, plan))
    message = "\n\n".join(f"【{i}】 {p[4]}\n{p[3]}" for i, (_, p) in enumerate(batch, 1))
    if not confirm(f"共 {len(ids)} 条 · 确认后写入 Joplin 并参与同步", message):
        return dict(saved=False, completed=[], pending=ids)
    # The user may have spent minutes in the dialog. Preflight the entire batch again.
    for _, plan in batch:
        validate_plan(plan)
    with _PLAN_LOCK:
        if any(plans.get(pid) is not plan for pid, plan in batch):
            raise ValueError("等待确认期间预览已失效，请重新生成")
        for pid, _ in batch:
            plans.pop(pid)
    completed = []
    for i, (pid, p) in enumerate(batch):
        try:
            completed.append(commit(pid, p))
        except Exception as e:
            return dict(
                saved=False,
                completed=completed,
                check_manually=pid,
                not_attempted=ids[i + 1 :],
                error=type(e).__name__,
                instruction="核对本条实际结果；未完成项重新预览，勿直接重试",
            )
    return dict(saved=True, completed=completed)


if WRITE:

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
        )
    )
    def apply_note(plan_id: str) -> dict:
        """提交一条预览，用户在本机确认。不要自动重试。"""
        result = submit([plan_id])
        if result.get("check_manually"):
            return result
        return result["completed"][0] if result["saved"] else {"saved": False}

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
        )
    )
    def apply_batch(plan_ids: list[str]) -> dict:
        """一次审核 1~10 条变更，逐条备份、写回校验，失败停止。非事务，禁止自动重试。"""
        return submit(plan_ids)
