"""Local, incremental Joplin indexing and search."""

import math
import os
import re
import shutil
import sqlite3
import subprocess
import time
from array import array
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import httpx

import joplin_core as j
from joplin_core import mcp, ro, valid
from runtime_config import MODEL, OLLAMA, local_data_dir

HOME = local_data_dir()
DB = HOME / "notes.sqlite3"
LOCAL = OLLAMA + "/api/embed"
OCR_LANG = os.getenv("JOPLIN_OCR_LANG", "").strip()


@contextmanager
def database():
    DB.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("pragma foreign_keys=on")
            db.execute("pragma secure_delete=on")
            db.execute(
                "create table if not exists docs(id text primary key, folder text,title text,stamp integer,checked integer)"
            )
            db.execute(
                "create table if not exists parts(doc text references docs(id) on delete cascade,src text,pos integer,txt text,vec blob,primary key(doc,src,pos))"
            )
            db.execute("create table if not exists scans(folder text primary key, checked integer)")
            db.execute("create index if not exists docs_by_folder on docs(folder,id)")
            yield db
    finally:
        db.close()


def rows(path, fields, **opts):
    page = 1
    while True:
        result = j.paged(path, page, fields, limit=100, **opts)
        yield from result["items"]
        if not result["has_more"]:
            break
        page += 1


def embed(strings):
    try:
        with httpx.Client(trust_env=False, timeout=60) as c:
            res = c.post(LOCAL, json={"model": MODEL, "input": strings})
            res.raise_for_status()
            vectors = res.json()["embeddings"]
            if len(vectors) != len(strings) or not all(vectors):
                raise ValueError()
            result = [array("f", v) for v in vectors]
            if len({len(v) for v in result}) != 1 or any(
                not math.isfinite(n) for v in result for n in v
            ):
                raise ValueError("无效的模型输出")
            return result
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        raise RuntimeError("本地向量服务不可用，请检查 Ollama、bge-m3 和端口 11434") from None


def recognize(rid):
    exe = shutil.which("tesseract") or str(
        Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Tesseract-OCR" / "tesseract.exe"
    )
    data = j.api("/resources/" + valid(rid) + "/file", binary=True)
    if not data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
        return ""
    proc = subprocess.run(
        [exe, "stdin", "stdout", "-l", OCR_LANG],
        input=data,
        capture_output=True,
        timeout=25,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return proc.stdout.decode("utf8", errors="replace").strip()


def sources(row):
    doc = j.note(row["id"])
    if (doc["id"], doc["parent_id"], doc["updated_time"], doc["title"]) != (
        row["id"],
        row["parent_id"],
        row["updated_time"],
        row["title"],
    ):
        raise ValueError("扫描中有变化，请再次运行")
    data = {"body": doc.get("body") or ""}
    skipped = 0
    for r in rows("/notes/" + valid(doc["id"]) + "/resources", "id,mime,size"):
        if not (r.get("mime") or "").startswith("image/"):
            continue
        rid = valid(r["id"])
        try:
            text = (j.api("/resources/" + rid, fields="id,ocr_text").get("ocr_text") or "").strip()
        except RuntimeError:
            text = ""
        if (
            not text
            and OCR_LANG
            and r["mime"] in {"image/png", "image/jpeg"}
            and (r["size"] or 0) <= j.MAX_IMAGE
        ):
            try:
                text = recognize(rid)
            except (RuntimeError, OSError, subprocess.SubprocessError):
                pass
        if text:
            data[rid] = text
        else:
            skipped += 1
    return data, skipped


@mcp.tool()
def sync_index(notebook_id: str, batch_size: int = 20, refresh_ocr: bool = False) -> dict:
    """索引指定笔记本直属笔记，比较元数据后增量更新并清理已移出项。remaining 非零时重复。OCR 后补时 refresh_ocr=true 开始新轮，后续用 false。"""
    folder = valid(notebook_id)
    if not 1 <= batch_size <= 100:
        raise ValueError("batch_size 取 1~100")
    j.path_for(folder)
    current = {
        r["id"]: r
        for r in rows("/folders/" + folder + "/notes", j.META, order_by="id", order_dir="ASC")
        if r["parent_id"] == folder
    }
    with database() as db:
        if refresh_ocr:
            db.execute("update docs set stamp=-1 where folder=?", (folder,))
        known = dict(db.execute("select id,stamp from docs where folder=?", (folder,)))
        removed = known.keys() - current.keys()
        db.executemany("delete from docs where id=? and folder=?", [(n, folder) for n in removed])
        todo = [n for n, r in current.items() if known.get(n) != r["updated_time"]]
        db.execute("delete from scans where folder=?", (folder,))
    start = time.monotonic()
    done = missing = 0
    # Keep the connection, never the write lock, open during Joplin/OCR requests.
    with database() as db:
        for nid in todo[:batch_size]:
            if time.monotonic() - start > 100:
                break
            r = current[nid]
            data, miss = sources(r)
            missing += miss
            with db:
                db.execute("delete from docs where id=?", (nid,))
                db.execute(
                    "insert into docs values(?,?,?,?,?)",
                    (nid, folder, r["title"], r["updated_time"], int(time.time())),
                )
                db.executemany(
                    "insert into parts values(?,?,?,?,NULL)",
                    (
                        (nid, src, pos, text[pos : pos + 900])
                        for src, text in data.items()
                        for pos in range(0, max(1, len(text)), 800)
                    ),
                )
            done += 1
        if len(todo) == done:
            db.execute("insert or replace into scans values(?,?)", (folder, int(time.time())))
    return dict(
        total=len(current),
        updated=done,
        removed=len(removed),
        remaining=len(todo) - done,
        images_without_text_this_batch=missing,
    )


@mcp.tool(annotations=ro)
def index_status() -> dict:
    """本机各目录已缓存笔记数、OCR 分块数、缺失向量数、最后完整扫描时间（Unix 秒）。"""
    with database() as db:
        result = [
            dict(x)
            for x in db.execute("""
            with folders as (select folder from docs union select folder from scans)
            select f.folder,count(distinct d.id) notes,
                count(case when p.src!='body' then 1 end) ocr_chunks,
                count(case when p.doc is not null and p.vec is null then 1 end) pending_vectors,
                s.checked last_complete
            from folders f left join docs d on d.folder=f.folder
            left join parts p on d.id=p.doc left join scans s on s.folder=f.folder
            group by f.folder order by f.folder""")
        ]
    return dict(folders=result, model=MODEL, tesseract_languages=OCR_LANG)


@mcp.tool()
def build_vectors(notebook_id: str, batch_size: int = 16) -> dict:
    """仅在用户同意后，将已索引目录的缺失分块提交到本机 Ollama bge-m3。按 remaining 重复。"""
    folder = valid(notebook_id)
    if not 1 <= batch_size <= 64:
        raise ValueError("每批 1~64")
    with database() as db:
        items = db.execute(
            "select p.*,d.title from parts p join docs d on d.id=p.doc where d.folder=? and vec is null limit ?",
            (folder, batch_size),
        ).fetchall()
    vecs = embed([r["title"] + "\n" + r["txt"] for r in items]) if items else []
    with database() as db:
        for r, v in zip(items, vecs):
            db.execute(
                "update parts set vec=? where doc=? and src=? and pos=? and txt=? and exists(select 1 from docs where id=? and title=?)",
                (v.tobytes(), r["doc"], r["src"], r["pos"], r["txt"], r["doc"], r["title"]),
            )
        pending = db.execute(
            "select count(*) from parts p join docs d on d.id=p.doc where folder=? and vec is null",
            (folder,),
        ).fetchone()[0]
    return dict(processed=len(items), remaining=pending)


def words(text):
    text = text.lower()
    return set(re.findall(r"[a-z0-9_]+", text) + re.findall(r"(?=([一-鿿]{2}))", text))


def rank(query, folder="", mode="auto", limit=6, ocr_only=False, exclude=""):
    if not query.strip() or mode not in ("auto", "semantic", "keyword") or not 1 <= limit <= 30:
        raise ValueError("查询不能为空，模式 auto/semantic/keyword，limit 取 1~30")
    query = query.strip()
    lower_query = query.lower()
    where = "where 1=1"
    params = []
    if folder:
        where += " and d.folder=?"
        params.append(valid(folder))
    if ocr_only:
        where += " and src!='body'"
    with database() as db:
        base = " from parts p join docs d on d.id=p.doc " + where
        total, ready = db.execute("select count(*),count(vec)" + base, params).fetchone()
        vector = None
        if mode == "semantic" and not ready:
            raise ValueError("先 sync_index 和 build_vectors")
        if ready and mode != "keyword":
            try:
                vector = embed([query[:1800]])[0]
            except RuntimeError:
                if mode == "semantic":
                    raise
        q = words(query)
        hits = {}
        columns = "p.doc,p.src,p.pos,p.txt,d.folder,d.title,d.stamp"
        if vector:
            columns += ",p.vec"
        # Keyword searches skip the large vector column and avoid tokenizing irrelevant text.
        simple = not vector and not q
        if simple and not lower_query.isascii():
            field = "p.txt" if ocr_only else "d.title || ' ' || p.txt"
            if lower_query.upper() == lower_query:
                base += f" and instr({field},?)>0"
                params.append(lower_query)
        for r in db.execute("select " + columns + base, params):
            if r["doc"] == exclude:
                continue
            text = r["txt"] if ocr_only else r["title"] + " " + r["txt"]
            lex = len(q & words(text)) / len(q) if q and mode != "semantic" else 0
            if mode != "semantic" and lower_query in text.lower():
                lex += 1
            sim = 0
            if vector and r["vec"]:
                v = array("f", r["vec"])
                if len(v) != len(vector):
                    raise ValueError("模型维度变化，请重建索引")
                sim = sum(x * y for x, y in zip(vector, v))
            score = sim if mode == "semantic" else lex * 0.5 + sim
            if score <= 0 or score <= hits.get(r["doc"], {}).get("score", 0):
                continue
            start = max(0, r["txt"].lower().find(lower_query) - 80)
            hits[r["doc"]] = dict(
                id=r["doc"],
                title=r["title"],
                folder=r["folder"],
                updated_time=r["stamp"],
                source=r["src"],
                offset=r["pos"] + start,
                snippet=r["txt"][start : start + 320],
                score=round(score, 5),
            )
    return dict(
        mode=("semantic" if mode == "semantic" else "hybrid") if vector else "keyword",
        indexed_chunks=total,
        vector_chunks=ready,
        items=sorted(hits.values(), key=lambda x: (-x["score"], x["id"]))[:limit],
    )


@mcp.tool(annotations=ro)
def semantic_search(
    query: str, notebook_id: str = "", mode: str = "auto", limit: int = 6, ocr_only: bool = False
) -> dict:
    """搜索已索引快照，每篇取最相关分块。source=body 或图片ID。auto 无向量时回退关键词。引用前核对原笔记。"""
    return rank(query, notebook_id, mode, limit, ocr_only)


@mcp.tool(annotations=ro)
def related_notes(note_id: str, limit: int = 5) -> dict:
    """列出索引中的已有出链、反链和相关笔记候选。候选只作参考。"""
    nid = valid(note_id)
    r = j.note(nid)
    outgoing = set(re.findall(r":/([a-f0-9]{32})", (r["body"] or "").lower()))
    with database() as db:
        links = [
            dict(x)
            for x in db.execute(
                "select distinct d.id,d.title from docs d join parts p on p.doc=d.id where p.src='body' and instr(lower(p.txt),?)>0 and d.id!=?",
                (":/" + nid, nid),
            )
        ]
        out = [dict(x) for x in db.execute("select id,title from docs") if x["id"] in outgoing]
    return dict(
        outgoing=out,
        backlinks=links,
        recommendations=rank(r["title"] + " " + (r["body"] or "")[:700], limit=limit, exclude=nid),
    )


@mcp.tool()
def preview_links(note_id: str, other_id: str) -> list[dict]:
    """预览双向 Markdown 引用，跳过已有方向。两端须各自确认，非原子操作。"""
    a, b = valid(note_id), valid(other_id)
    if a == b:
        raise ValueError("请选择两条不同笔记")
    result = []
    pair = {a: j.note(a), b: j.note(b)}
    for src, dst in [(a, b), (b, a)]:
        r = pair[src]
        if ":/" + dst in (r.get("body") or "").lower():
            continue
        label = re.sub(r"[\[\]\\\r\n]", " ", pair[dst]["title"])
        result.append(
            j.preview_note("append", src, r["updated_time"], text=f"相关笔记：[{label}](:/{dst})")
        )
    return result


@mcp.tool()
def plan_organization(notebook_id: str, rules: dict[str, str], page: int = 1) -> dict:
    """按关键词→已有目标笔记本 ID 映射，对索引中每页 10 篇生成分类建议。多个目标冲突时只提示。标题建议取首个 Markdown 标题。"""
    if not rules or page < 1:
        raise ValueError("需提供规则和正页码")
    paths = {x["id"]: x["path"] for x in j.list_notebooks()}
    if any(not k.strip() or v not in paths for k, v in rules.items()):
        raise ValueError("关键词为空或目标不存在")
    with database() as db:
        docs = db.execute(
            "select * from docs where folder=? order by id limit 11 offset ?",
            (valid(notebook_id), (page - 1) * 10),
        ).fetchall()
        changes = []
        for r in docs[:10]:
            parts = db.execute(
                "select txt from parts where doc=? and src='body' order by pos", (r["id"],)
            )
            body = "".join(p[0][:800] for p in parts)
            corpus = (r["title"] + " " + body).casefold()
            keys = [k for k in rules if k.casefold() in corpus]
            targets = sorted(set(rules[k] for k in keys))
            heading = re.search(r"(?m)^#{1,4}\s+([^\n]+)", body)
            changes.append(
                dict(
                    id=r["id"],
                    title=r["title"],
                    updated_time=r["stamp"],
                    matched=keys,
                    conflict=len(targets) > 1,
                    target_id=targets[0] if len(targets) == 1 else None,
                    suggested_title=heading[1].strip()[:100] if heading else r["title"],
                )
            )
    return dict(
        items=changes,
        has_more=len(docs) > 10,
        next_step="核对后逐条 preview_note(action='organize')",
    )


@mcp.tool()
def preview_chat_summary(
    title: str, summary: str, notebook_id: str = "", append_to: str = "", source: str = ""
) -> dict:
    """由客户端从当前对话整理 Markdown 摘要传入。先显示相似候选。新建或追加二选一，仅预览。"""
    if not title.strip() or not summary.strip() or bool(notebook_id) == bool(append_to):
        raise ValueError("需要标题、总结和唯一目标")
    block = f"## {date.today()} · {title}\n\n{summary.strip()}"
    if source:
        block += "\n\n来源：" + source
    nearby = rank(title + " " + summary[:180], limit=3)
    if append_to:
        row = j.note(append_to)
        if summary.strip() in row["body"]:
            raise ValueError("已有相同内容")
        plan = j.preview_note("append", append_to, row["updated_time"], text=block)
    else:
        plan = j.preview_note("create", title=title, notebook_id=notebook_id, text=block)
    return dict(similar=nearby, preview=plan)


if __name__ == "__main__":
    if "--test" in os.sys.argv:
        print("Notebooks:", len(j.list_notebooks()), "Write:", j.WRITE)
    else:
        mcp.run(transport="stdio")
