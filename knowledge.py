"""Local, incremental Joplin indexing and search."""

import hashlib
import math
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from array import array
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
from mcp.types import ToolAnnotations

import joplin_core as j
from joplin_core import mcp, valid
from matching import pattern_results
from runtime_config import MODEL, OLLAMA, local_data_dir

HOME = local_data_dir()
DB = HOME / "notes.sqlite3"
LOCAL = OLLAMA + "/api/embed"
OCR_LANG = os.getenv("JOPLIN_OCR_LANG", "").strip()


def _initialize(db):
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
    db.execute("create table if not exists vector_model(name text primary key)")
    model = db.execute("select name from vector_model").fetchone()
    if not model or model[0] != MODEL:
        if model or MODEL != "bge-m3":
            db.execute("update parts set vec=null where vec is not null")
        db.execute("delete from vector_model")
        db.execute("insert into vector_model values (?)", (MODEL,))
    db.execute("create table if not exists tracked(folder text primary key)")
    db.execute("create table if not exists recheck(id text primary key)")
    db.execute("create table if not exists failures(id text primary key, folder text, error text)")


@contextmanager
def database(*, read_only=False):
    """Only an explicit writer may create a file or migrate the persistent schema."""
    empty = read_only and (not DB.is_file() or DB.stat().st_size == 0)
    if not read_only:
        DB.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        db = sqlite3.connect(DB, timeout=10)
    elif not empty:
        # URI escaping also protects paths with spaces, '#' or '?' in the data directory.
        db = sqlite3.connect(DB.absolute().as_uri() + "?mode=ro", uri=True, timeout=10)
    else:
        db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("pragma temp_store=memory")
            if not read_only or empty:
                _initialize(db)
            elif not db.execute("pragma main.table_info(failures)").fetchone():
                # A 1.1.x index has no failure records. Never migrate it on a query.
                db.execute(
                    "create temp table failures(id text primary key, folder text, error text)"
                )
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


def _restrict(db, folder):
    """Filter cached results against the current Joplin scope, including older caches."""
    allowed = j.visible_folders()
    if folder and valid(folder) not in allowed:
        raise ValueError("笔记本不存在或不在允许范围内")
    present = {
        r[0]
        for r in db.execute(
            "select distinct folder from docs union select folder from scans union select folder from failures"
        )
    }
    targets = present & allowed
    if folder:
        targets &= {valid(folder)}
    # A cached note may have moved across a boundary on another device.
    db.execute("create temp table live(id text primary key,folder text,stamp integer)")
    db.execute("create temp table permitted(folder text primary key)")
    db.executemany("insert into permitted values(?)", [(f,) for f in targets])
    for fid in targets:
        listing = rows("/folders/" + valid(fid) + "/notes", j.META, order_by="id", order_dir="ASC")
        db.executemany(
            "insert or replace into live values(?,?,?)",
            ((r["id"], fid, r["updated_time"]) for r in listing if r["parent_id"] == fid),
        )
    db.execute(
        "create temp view docs as select d.* from main.docs d join live l using(id,folder,stamp)"
    )
    db.execute(
        "create temp view scans as select s.* from main.scans s join permitted using(folder)"
    )
    if db.execute("pragma main.table_info(failures)").fetchone():
        db.execute(
            "create temp view failures as select f.* from main.failures f join live l using(id,folder)"
        )


@contextmanager
def visible_database(folder="", *, writable=False):
    """Read-only by default. Scope tables live only in RAM on this connection."""
    with database(read_only=not writable) as db:
        if j.POLICY.restricted:
            _restrict(db, folder)
        if not writable:
            db.execute("pragma query_only=on")
        yield db


@dataclass
class Scan:
    todo: deque
    total: int
    removed: int
    expires: float


_SCANS = {}
_LOCK = threading.RLock()


def store_doc(db, row, data):
    nid = row["id"]

    # Only compare inputs from this note. Embeddings include the title.
    def signature(text):
        return hashlib.sha256(text.encode()).digest()

    previous = {
        signature(text): vec
        for text, vec in db.execute(
            "select txt,vec from parts join docs on doc=id where id=? and title=? and vec is not null",
            (nid, row["title"]),
        )
    }
    db.execute("delete from docs where id=?", (nid,))
    db.execute(
        "insert into docs values(?,?,?,?,?)",
        (nid, row["parent_id"], row["title"], row["updated_time"], int(time.time())),
    )

    def chunks():
        for src, text in data.items():
            for pos in range(0, max(1, len(text)), 800):
                chunk = text[pos : pos + 900]
                yield nid, src, pos, chunk, previous.get(signature(chunk)) if previous else None

    db.executemany("insert into parts values(?,?,?,?,?)", chunks())
    db.execute("delete from failures where id=?", (nid,))
    db.execute("delete from recheck where id=?", (nid,))


def refresh_written(current, old):
    """Update only opted-in directories. Rebuild OCR lazily, never reuse stale vectors."""
    if not DB.is_file():
        return "not_indexed"
    nid = current["id"]
    folder = current["parent_id"]
    with _LOCK:
        for fid in (folder, old.get("parent_id")):
            for owner in ("manual", "worker"):
                _SCANS.pop((DB, fid, owner), None)
        with database() as db:
            tracked = db.execute(
                "select 1 from tracked where folder=? union select 1 from scans where folder=? union select 1 from docs where folder=? limit 1",
                (folder, folder, folder),
            ).fetchone()
            if not tracked:
                db.execute("delete from docs where id=?", (nid,))
                db.execute("delete from failures where id=?", (nid,))
                db.execute("delete from recheck where id=?", (nid,))
                return "not_indexed"
            store_doc(db, current, {"body": current.get("body") or ""})
            db.execute("insert or ignore into recheck values(?)", (nid,))
            return "updated"


def begin_scan(folder, refresh_ocr):
    current = {
        r["id"]: r
        for r in rows("/folders/" + folder + "/notes", j.META, order_by="id", order_dir="ASC")
        if r["parent_id"] == folder
    }
    with database() as db:
        db.execute("insert or ignore into tracked values(?)", (folder,))
        if refresh_ocr:
            db.execute(
                "insert or ignore into recheck select id from docs where folder=?", (folder,)
            )
        known = dict(db.execute("select id,stamp from docs where folder=?", (folder,)))
        removed = known.keys() - current.keys()
        db.executemany("delete from docs where id=? and folder=?", [(n, folder) for n in removed])
        db.executemany("delete from recheck where id=?", [(n,) for n in removed])
        db.execute("delete from failures where folder=?", (folder,))
        pending = {r[0] for r in db.execute("select id from recheck")}
        todo = deque(
            r for n, r in current.items() if n in pending or known.get(n) != r["updated_time"]
        )
        db.execute("delete from scans where folder=?", (folder,))
    return Scan(todo, len(current), len(removed), time.monotonic() + 600)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
    )
)
def sync_index(notebook_id: str, batch_size: int = 20, refresh_ocr: bool = False) -> dict:
    """分批更新本地索引并清除失效缓存，可调用本机 OCR。remaining 非零时继续，后续批次不要再设 refresh_ocr。失败项下轮自动重试。"""
    folder = valid(notebook_id)
    if not 1 <= batch_size <= 100:
        raise ValueError("batch_size 取 1~100")
    j.path_for(folder)
    # Coordinate scheduled, GUI and manual processes without blocking searches.
    # Hold a lease only for the duration of this call.
    with scan_lease():
        return _sync_batch(folder, batch_size, refresh_ocr)


@contextmanager
def scan_lease():
    from contextlib import closing

    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(DB) + ".worker", timeout=0)) as lease:
        try:
            lease.execute("begin immediate")
        except sqlite3.OperationalError as error:
            raise RuntimeError("索引正在使用或不可用，请稍后再试") from error
        yield


def prune_missing(visible):
    """Only after a successful unrestricted all-folder pass. Confirm missing roots live."""
    if j.POLICY.restricted or not visible or not DB.is_file():
        return 0
    with _LOCK, database() as db:
        known = {
            r[0]
            for r in db.execute(
                "select folder from tracked union select folder from docs union select folder from scans union select folder from failures"
            )
        }
        missing = known - visible
        if not missing or visible != j.visible_folders():
            return 0
        removed = 0
        for fid in missing:
            db.execute(
                "delete from recheck where id in (select id from docs where folder=?)", (fid,)
            )
            removed += db.execute("delete from docs where folder=?", (fid,)).rowcount
            for table in ("scans", "failures", "tracked"):
                db.execute(f"delete from {table} where folder=?", (fid,))
            for owner in ("manual", "worker"):
                _SCANS.pop((DB, fid, owner), None)
        return removed


def _sync_batch(folder, batch_size, refresh_ocr=False, owner="manual"):
    """Internal batch for a validated folder. Public calls always check the current tree."""
    with _LOCK:
        for key, work in list(_SCANS.items()):
            if work.expires <= time.monotonic():
                _SCANS.pop(key, None)
        key = (DB, folder, owner)
        if refresh_ocr or key not in _SCANS:
            _SCANS[key] = begin_scan(folder, refresh_ocr)
        scan = _SCANS[key]
        start = time.monotonic()
        done = missing = 0
        failed = []
        with database() as db:
            for _ in range(min(batch_size, len(scan.todo))):
                if time.monotonic() - start > 100:
                    break
                r = scan.todo[0]
                nid = r["id"]
                try:
                    data, miss = sources(r)
                    with db:
                        store_doc(db, r, data)
                    missing += miss
                    done += 1
                except (
                    RuntimeError,
                    ValueError,
                    KeyError,
                    TypeError,
                    OSError,
                    subprocess.SubprocessError,
                ) as exc:
                    with db:
                        # A concurrently refreshed newer record must survive an old scan.
                        db.execute(
                            "delete from docs where id=? and folder=? and stamp<=?",
                            (nid, folder, r["updated_time"]),
                        )
                        db.execute(
                            "insert or replace into failures values(?,?,?)",
                            (nid, folder, type(exc).__name__),
                        )
                    if not j.POLICY.restricted:
                        failed.append({"id": nid, "error": type(exc).__name__})
                scan.todo.popleft()
            failures = db.execute(
                "select count(*) from failures where folder=?", (folder,)
            ).fetchone()[0]
            if not scan.todo and not failures:
                db.execute("insert or replace into scans values(?,?)", (folder, int(time.time())))
        removed, scan.removed = scan.removed, 0
        if scan.todo:
            scan.expires = time.monotonic() + 600
        else:
            _SCANS.pop(key, None)
        return dict(
            total=scan.total,
            updated=done,
            removed=removed,
            remaining=len(scan.todo),
            failed=failures,
            failures_this_batch=failed,
            images_without_text_this_batch=missing,
        )


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def index_status() -> dict:
    """本机各目录已缓存笔记数、OCR 分块数、缺失向量数、最后完整扫描时间（Unix 秒）。"""
    with visible_database() as db:
        result = [
            dict(x)
            for x in db.execute("""
            with folders as (select folder from docs union select folder from scans union select folder from failures)
            select f.folder,count(distinct d.id) notes,
                count(case when p.src!='body' then 1 end) ocr_chunks,
                count(case when p.doc is not null and p.vec is null then 1 end) pending_vectors,
                (select count(*) from failures e where e.folder=f.folder) failed, s.checked last_complete
            from folders f left join docs d on d.folder=f.folder
            left join parts p on d.id=p.doc left join scans s on s.folder=f.folder
            group by f.folder order by f.folder""")
        ]
    return dict(folders=result, model=MODEL, tesseract_languages=OCR_LANG)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
def build_vectors(notebook_id: str, batch_size: int = 16) -> dict:
    """用户同意后，将缺少向量的分块发给本机 Ollama bge-m3，向本地索引补写向量。按 remaining 继续。"""
    folder = valid(notebook_id)
    j.require_folder(folder)
    if not 1 <= batch_size <= 64:
        raise ValueError("每批 1~64")
    with visible_database(folder) as db:
        items = db.execute(
            "select p.*,d.title from parts p join docs d on d.id=p.doc where d.folder=? and vec is null limit ?",
            (folder, batch_size),
        ).fetchall()
    if not items:
        return dict(processed=0, remaining=0)
    vecs = embed([r["title"] + "\n" + r["txt"] for r in items])
    with visible_database(folder, writable=True) as db:
        processed = 0
        for r, v in zip(items, vecs):
            processed += db.execute(
                "update parts set vec=? where vec is null and doc=? and src=? and pos=? and txt=? and exists(select 1 from docs where id=? and title=?)",
                (v.tobytes(), r["doc"], r["src"], r["pos"], r["txt"], r["doc"], r["title"]),
            ).rowcount
        pending = db.execute(
            "select count(*) from parts p join docs d on d.id=p.doc where folder=? and vec is null",
            (folder,),
        ).fetchone()[0]
    return dict(processed=processed, remaining=pending)


def words(text):
    text = text.lower()
    return set(re.findall(r"[a-z0-9_]+", text) + re.findall(r"(?=([一-鿿]{2}))", text))


def rank(query, folder="", mode="auto", limit=6, ocr_only=False, exclude="", case_sensitive=True):
    if (
        not query.strip()
        or mode not in ("auto", "semantic", "keyword", "exact", "regex")
        or not 1 <= limit <= 30
    ):
        raise ValueError("查询不能为空，模式 auto/semantic/keyword/exact/regex，limit 取 1~30")
    if mode not in ("exact", "regex"):
        query = query.strip()
    lower_query = query.lower()
    where = "where 1=1"
    params = []
    if folder:
        where += " and d.folder=?"
        params.append(valid(folder))
    if ocr_only:
        where += " and src!='body'"
    with visible_database(folder) as db:
        base = " from parts p join docs d on d.id=p.doc " + where
        total, ready = db.execute("select count(*),count(vec)" + base, params).fetchone()
        if mode in ("exact", "regex"):
            items = pattern_results(
                db, base, params, query, mode, limit, ocr_only, exclude, case_sensitive
            )
            return dict(mode=mode, indexed_chunks=total, vector_chunks=ready, items=items)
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


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def semantic_search(
    query: str,
    notebook_id: str = "",
    mode: str = "auto",
    limit: int = 6,
    ocr_only: bool = False,
    case_sensitive: bool = True,
) -> dict:
    """搜索本地索引。auto 混合检索，keyword 关键词，semantic 向量，exact 完整标识符，regex 正则。后两种默认区分大小写，返回 match_offset。"""
    return rank(query, notebook_id, mode, limit, ocr_only, case_sensitive=case_sensitive)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def related_notes(note_id: str, limit: int = 5) -> dict:
    """列出索引中的已有出链、反链和相关笔记候选。候选只作参考。"""
    nid = valid(note_id)
    r = j.note(nid)
    outgoing = set(re.findall(r":/([a-f0-9]{32})", (r["body"] or "").lower()))
    with visible_database() as db:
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


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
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


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def plan_organization(notebook_id: str, rules: dict[str, str], page: int = 1) -> dict:
    """按关键词→已有目标笔记本 ID 映射，对索引中每页 10 篇生成分类建议。多个目标冲突时只提示。标题建议取首个 Markdown 标题。"""
    if not rules or page < 1:
        raise ValueError("需提供规则和正页码")
    j.require_folder(notebook_id)
    paths = {x["id"]: x["path"] for x in j.list_notebooks()}
    if any(not k.strip() or v not in paths for k, v in rules.items()):
        raise ValueError("关键词为空或目标不存在")
    with visible_database() as db:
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


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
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
