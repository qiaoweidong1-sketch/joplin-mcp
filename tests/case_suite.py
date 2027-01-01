import asyncio
import io
import os
import tempfile
from contextlib import nullcontext
from pathlib import Path

os.environ["JOPLIN_ENABLE_WRITE"] = "1"

import joplin_core as j
import manage as mg
import server as s

try:
    import tomllib
except ImportError:
    import tomli as tomllib
import docx
import openpyxl
import pypdf

N, M, F, T = ["%032x" % i for i in range(4)]


def row(n):
    return dict(id=n, title="old", parent_id=F, updated_time=9, body="foo", markup_language=1)


db = {N: row(N), M: row(M)}


def note(i):
    return db[i].copy()


def api(path, method, payload):
    assert method == "PUT"
    db[path.split("/")[-1]].update(payload)


j.note = note
j.api = api
j.path_for = lambda i: "Test"
j.confirm = lambda *x: True


def plan(n):
    return j.preview_note("append", n, 9, text="extra")["plan_id"]


with tempfile.TemporaryDirectory() as tmp:
    j.ROOT = Path(tmp)
    ids = [plan(N), plan(M)]
    db[M]["body"] = "changed"
    try:
        j.apply_batch(ids)
    except ValueError:
        pass
    else:
        raise AssertionError()
    assert db[N]["body"] == "foo"
    db[M] = row(M)
    done = j.apply_batch(ids)
    assert done["saved"] and len(done["completed"]) == 2
    saved = j.list_backups(N)[0]
    restore = j.preview_restore(saved["backup_id"])
    assert j.apply_note(restore["plan_id"])["saved"] and db[N]["body"] == "foo"

    def fail_second(path, *args):
        if path.endswith(M):
            raise RuntimeError("mock failure")
        return api(path, *args)

    j.api = fail_second
    r = j.apply_batch([plan(N), plan(M)])
    assert len(r["completed"]) == 1 and not r["saved"] and r["check_manually"]
    j.api = api
    print("PASS batch, stale protection, partial failure, restore")
    old = (
        'model="test"\n[mcp_servers.joplin]\ncommand="python"\n[mcp_servers.other]\ncommand="old"\n'
    )
    for write in [True, False, True]:
        old = mg.merge(old, mg.settings(write, "eng"))
        cfg = tomllib.loads(old)
        assert cfg["mcp_servers"]["other"]["command"] == "old"
        assert cfg["mcp_servers"]["joplin"]["env"]["JOPLIN_ENABLE_WRITE"] == str(int(write))
    assert len(asyncio.run(s.mcp.list_tools())) == 39
    print("PASS config and write tools")

    def doc(ext, data):
        j.list_resources = lambda *a: {"items": [dict(id=T, title="test." + ext, mime="")]}
        j.token = lambda: "mock"
        j.stream = lambda *a, **kw: nullcontext(s.httpx.Response(200, content=data))
        return s.read_document(N, T)

    assert doc("sv", b"test")["text"] == "test"
    b = io.BytesIO()
    d = docx.Document()
    d.add_paragraph("test")
    d.save(b)
    assert doc("docx", b.getvalue())["text"] == "test"
    b = io.BytesIO()
    w = openpyxl.Workbook()
    w.active["A1"] = "test"
    w.save(b)
    assert doc("xlsx", b.getvalue())["rows"][0][0] == "test"
    b = io.BytesIO()
    w = pypdf.PdfWriter()
    w.add_blank_page(100, 100)
    w.write(b)
    assert doc("pdf", b.getvalue())["pages"] == 1
    assert s.pdf_page_image(N, T).data.startswith(b"\xff\xd8")
    print("PASS documents and PDF render")
