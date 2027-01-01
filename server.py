"""Stable entry point. Never log Joplin URLs."""

import asyncio
import io
import os
import sys
import zipfile
from importlib.util import find_spec
from pathlib import Path

import runtime_config as cfg

if __name__ == "__main__":
    try:
        enabled, source = cfg.write_mode(sys.argv[1:], os.environ)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    os.environ[cfg.WRITE_FLAG] = str(int(enabled))

import httpx
from mcp.types import ToolAnnotations

import index_worker as iw
import joplin_core as j
import knowledge as k
import notebook_changes  # noqa: F401  Registers notebook tools after selecting the access mode.
import reading
from joplin_core import mcp, valid

if __name__ == "__main__":
    j.WRITE_SOURCE = source


def diagnostics():
    features = {}
    for name in ["ffmpeg", "ffprobe"]:
        try:
            j.program(name)
            features[name] = True
        except RuntimeError:
            features[name] = False
    reachable = cfg.probe_clipper(j.PORT)
    status = "clipper_unavailable"
    detail = None
    if reachable:
        status = "credential_or_api_error"
        try:
            j.paged("/folders", 1, "id", limit=1)
            status = "ok"
        except j.CredentialError as error:
            detail = error.code
        except j.AuthorizationError:
            detail = "authorization_rejected"
        except Exception:
            detail = "api_error"
    backups = (
        set()
        if j.POLICY.restricted
        else {p.stem for folder in j.backup_dirs() for p in folder.glob("*.json")}
    )
    return dict(
        build="JoplinHome",
        version=cfg.VERSION,
        auto_index=iw.worker.snapshot(),
        joplin=status == "ok",
        connection=status,
        connection_detail=detail,
        port=j.PORT,
        write=j.WRITE,
        write_source=j.WRITE_SOURCE,
        restricted=j.POLICY.restricted,
        backup_count=None if j.POLICY.restricted else len(backups),
        documents=all(find_spec(x) for x in ("pypdf", "docx", "openpyxl", "pypdfium2")),
        tesseract_languages=k.OCR_LANG,
        ollama=cfg.ollama_status(),
        **features,
    )


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
async def health_check() -> dict[str, object]:
    """只读检查连接、失败原因、端口、工具数量、写入模式及来源、Ollama 模型与附件能力。不会尝试写入，也不返回凭据或笔记。"""
    result = await asyncio.to_thread(diagnostics)
    result["tool_count"] = len(await mcp.list_tools())
    return result


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def note_tags(note_id: str) -> list[dict]:
    """查看笔记已有标签。"""
    j.require_note(note_id)
    return list(k.rows("/notes/" + valid(note_id) + "/tags", "id,title"))


if j.WRITE:

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
        )
    )
    def create_notebook(title: str, parent_id: str = "") -> dict:
        """本机确认后在已有目录下新建子笔记本。parent_id 留空表示顶级。"""
        title = title.strip()
        if not title or not title.isprintable():
            raise ValueError("名称无效")
        j.require_folder(parent_id)
        prefix = j.path_for(parent_id) if parent_id else "根目录"
        if any(r["title"] == title and r["parent_id"] == parent_id for r in j.list_notebooks()):
            raise ValueError("已有同名目录")
        if not j.confirm("新建笔记本", prefix + " / " + title):
            return {"saved": False}
        j.require_folder(parent_id)
        data = {"title": title}
        if parent_id:
            data["parent_id"] = valid(parent_id)
        item = j.api("/folders", "POST", data)
        return {"created": item["id"], "path": j.path_for(item["id"])}

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
        )
    )
    def add_tag(note_id: str, title: str) -> dict:
        """本地审核后将一个标签加到笔记，必要时创建新标签。不会移除原标签。"""
        if j.POLICY.restricted:
            raise ValueError("限定笔记本时不修改全局标签")
        nid = valid(note_id)
        title = title.strip()
        if not title or not title.isprintable():
            raise ValueError("无效标签")
        if any(x["title"].casefold() == title.casefold() for x in note_tags(nid)):
            return {"already_present": True}
        old = j.note(nid)
        tag = next(
            (x for x in k.rows("/tags", "id,title") if x["title"].casefold() == title.casefold()),
            None,
        )
        if not j.confirm(
            "添加标签" if tag else "创建并添加标签", old["title"] + " [" + nid + "] → " + title
        ):
            return {"saved": False}
        if j.note(nid) != old:
            raise ValueError("笔记已变更")
        if not tag:
            tag = j.api("/tags", "POST", {"title": title})
        j.api("/tags/" + valid(tag["id"]) + "/notes", "POST", {"id": nid})
        return {"tag": tag["id"], "verified": any(t["id"] == tag["id"] for t in note_tags(nid))}


def document(note_id, rid, page):
    rid = valid(rid)
    r = next((x for x in j.list_resources(note_id, page)["items"] if x["id"] == rid), None)
    if not r:
        raise ValueError("附件不在该页")
    ext = Path(r["title"] or "").suffix.lower()
    if r["mime"] == "application/pdf":
        ext = ".pdf"
    if (
        ext
        not in ".pdf .docx .xlsx .txt .csv .md .log .sv .svh .v .py .tcl .json .yaml .yml .xml .sh .csh".split()
    ):
        raise ValueError("不支持该类型，请用 export_resource 处理支持的原件")
    if (r.get("size") or 0) > 32 * 1024 * 1024:
        raise ValueError("文档超过 32 MiB")
    buf = io.BytesIO()
    try:
        with j.stream(
            "GET", j.BASE + "/resources/" + rid + "/file", params={"token": j.token()}, timeout=30
        ) as res:
            if res.status_code != 200:
                raise ValueError("附件未下载")
            for block in res.iter_bytes(65536):
                if buf.tell() + len(block) > 32 * 1024 * 1024:
                    raise ValueError("文档超过 32 MiB")
                buf.write(block)
    except httpx.HTTPError:
        raise ValueError("读取附件失败") from None
    if not buf.tell() or (r.get("size") and buf.tell() != r["size"]):
        raise ValueError("文档不完整，请确认附件已同步")
    buf.seek(0)
    if ext in (".docx", ".xlsx"):
        with zipfile.ZipFile(buf) as z:
            if sum(a.file_size for a in z.infolist()) > 128 * 1024 * 1024:
                raise ValueError("解压体积过大")
        buf.seek(0)
    return ext, buf


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def read_document(
    note_id: str,
    resource_id: str,
    page: int = 1,
    document_page: int = 1,
    offset: int = 0,
    sheet: str = "",
    row: int = 1,
) -> dict:
    """读 PDF 单页、DOCX 正文与表格、XLSX 单表 40行×30列、代码或文本。page 是附件列表页。"""
    if min(document_page, page, row) < 1 or offset < 0:
        raise ValueError("检查页号、行号或偏移")
    ext, b = document(note_id, resource_id, page)
    info = {}
    if ext == ".pdf":
        import pypdf

        pdf = pypdf.PdfReader(b)
        info["pages"] = len(pdf.pages)
        if document_page > info["pages"]:
            raise ValueError("PDF 页码超出范围")
        text = pdf.pages[document_page - 1].extract_text() or ""
    elif ext == ".docx":
        from docx import Document

        doc = Document(b)
        text = "\n".join(
            [p.text for p in doc.paragraphs]
            + [" | ".join(c.text for c in r.cells) for t in doc.tables for r in t.rows]
        )
    elif ext == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(b, read_only=True, data_only=True, keep_links=False)
        try:
            ws = wb[sheet] if sheet else wb.worksheets[0]
            data = [
                [str(x)[:200] if x is not None else "" for x in line]
                for line in ws.iter_rows(
                    min_row=row,
                    max_row=row + 39,
                    max_col=min(ws.max_column or 30, 30),
                    values_only=True,
                )
            ]
            return dict(
                sheets=wb.sheetnames,
                sheet=ws.title,
                rows=data,
                total_rows=ws.max_row,
                total_cols=ws.max_column,
            )
        finally:
            wb.close()
    else:
        try:
            text = b.getvalue().decode("utf-8-sig")
        except UnicodeDecodeError:
            text = b.getvalue().decode("gb18030", "replace")
    return dict(
        **info,
        text=text[offset : offset + 10000],
        next_offset=offset + 10000 if len(text) > offset + 10000 else None,
    )


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def pdf_page_image(
    note_id: str, resource_id: str, document_page: int = 1, page: int = 1
) -> j.Image:
    """将 PDF 指定页渲染为图片，适合扫描件、图表。"""
    import pypdfium2 as pdfium

    ext, b = document(note_id, resource_id, page)
    if ext != ".pdf" or document_page < 1:
        raise ValueError("请选择 PDF 页")
    with pdfium.PdfDocument(b.getvalue()) as doc:
        if document_page > len(doc):
            raise ValueError("PDF 页码超出范围")
        pg = doc[document_page - 1]
        img = pg.render(scale=min(2, 1700 / max(pg.get_size()))).to_pil()
        out = io.BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=90)
        return j.Image(data=out.getvalue(), format="jpeg")


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def read_notes_batch(
    note_ids: list[str],
    limit_per_note: int = 3000,
    offsets: list[int] | None = None,
    expected_updated_times: list[int] | None = None,
) -> list[dict]:
    """按输入顺序读取 1–10 篇不同笔记，正文总预算 30000 字符。续读时按 ID 顺序传 offsets 和 expected_updated_times，版本不同则整批停止。"""
    if not 1 <= len(note_ids) <= 10 or not 1 <= limit_per_note <= 30000 // len(note_ids):
        raise ValueError("每批 1–10 篇，正文预算共 30000 字符")
    keys = [valid(n) for n in note_ids]
    if len(set(keys)) != len(keys):
        raise ValueError("请去除重复 ID")
    for values in (offsets, expected_updated_times):
        if values is not None and (len(values) != len(keys) or any(v < 0 for v in values)):
            raise ValueError("偏移量和更新时间须与 ID 顺序一一对应，数值非负")
    result = []
    for i, key in enumerate(keys):
        offset = offsets[i] if offsets is not None else 0
        row = j.read_note(
            key,
            offset,
            limit_per_note,
            expected_updated_times[i] if expected_updated_times is not None else None,
        )
        if offset > row["total_chars"]:
            raise ValueError("续读位置超出正文范围")
        result.append(row)
    return result


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_notes_recursive(
    notebook_id: str, updated_after: int = 0, page: int = 1, page_size: int = 50, cursor: str = ""
) -> dict:
    """递归列出可见子树中更新时间严格晚于指定 Unix 毫秒的元数据。按时间倒序，页码从 1 开始。优先原样传 next_cursor 到 cursor 续页，保留筛选及页大小，省略 page。"""
    if updated_after < 0 or page < 1 or not 1 <= page_size <= 100:
        raise ValueError("请核对时间、页码和每页数量（1–100）")
    scope = (valid(notebook_id), updated_after, page_size, j.POLICY)
    if cursor:
        if page != 1:
            raise ValueError("游标与页码不能同时指定")
        return reading.paginate(scope, None, 1, page_size, cursor)
    items = {}
    for book in iw.folders({scope[0]}):
        folder = valid(book["id"])
        for row in k.rows(
            "/folders/" + folder + "/notes", j.META, order_by="updated_time", order_dir="DESC"
        ):
            if row["updated_time"] <= updated_after:
                break
            if row["parent_id"] == folder:
                key = valid(row["id"])
                if key not in items or items[key]["updated_time"] < row["updated_time"]:
                    items[key] = dict(
                        id=key,
                        title=row["title"],
                        parent_id=folder,
                        updated_time=row["updated_time"],
                        path=book["path"],
                    )
    result = sorted(items.values(), key=lambda n: (-n["updated_time"], n["id"]))
    return reading.paginate(scope, result, page, page_size, "")


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def read_markdown(
    note_id: str,
    section_line: int = 0,
    offset: int = 0,
    limit: int = 6000,
    expected_updated_time: int | None = None,
) -> dict:
    """默认列出 Markdown # 标题大纲（每页 100 项）。传标题行号和大纲的 updated_time 读取含子节的章节。offset 在大纲按条、章节按字符计。"""
    if section_line < 0 or offset < 0 or not 1 <= limit <= 30000:
        raise ValueError("请核对行号、偏移和长度")
    if section_line and expected_updated_time is None:
        raise ValueError("读取章节须提供大纲版本")
    doc = reading.document(note_id, expected_updated_time)
    if doc.get("markup_language", 1) != 1:
        raise ValueError("仅支持 Markdown")
    body = doc.get("body") or ""
    entries = reading.headings(body)
    result = dict(id=doc["id"], title=doc["title"], updated_time=doc["updated_time"])
    if not section_line:
        end = offset + 100
        return dict(
            **result,
            total=len(entries),
            outline=entries[offset:end],
            next_offset=end if end < len(entries) else None,
        )
    for item in entries:
        if item["line"] == section_line:
            length = item["end"] - item["start"]
            if offset > length:
                raise ValueError("超出章节范围")
            end = min(offset + limit, length)
            return dict(
                **result,
                section=item,
                total_chars=length,
                body=body[item["start"] + offset : item["start"] + end],
                next_offset=end if end < length else None,
            )
    raise ValueError("请使用大纲返回的标题行号")


if __name__ == "__main__":
    iw.worker.start()
    try:
        mcp.run(transport="stdio")
    finally:
        iw.worker.stop.set()
        if iw.worker.thread:
            iw.worker.thread.join(timeout=2)
