import os
import tempfile
from pathlib import Path

os.environ["JOPLIN_ENABLE_WRITE"] = "1"

import joplin_core as s

n, b, t = "a" * 32, "b" * 32, "c" * 32
db = {
    n: dict(id=n, parent_id=b, title="T", body="Hello :/" + t, updated_time=10, markup_language=1)
}
s.note = lambda i: db[i].copy()
s.path_for = lambda i: i


def mock(path, method, payload):
    if method == "POST":
        db[t] = dict(payload, id=t, updated_time=1)
        return db[t]
    assert method == "PUT"
    db[n].update(payload)


s.api = mock


def denied(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError()


def plan(a, **kw):
    return s.preview_note(a, n, 10, **kw)["plan_id"]


with tempfile.TemporaryDirectory() as d:
    s.ROOT = Path(d)
    s.confirm = lambda *_: False
    assert not s.apply_note(plan("append", text="A"))["saved"]
    s.confirm = lambda *_: True
    denied(lambda: plan("replace", old_text=db[n]["body"], text="lost"))
    p = plan("replace", old_text="Hello", text="hi")
    db[n]["title"] = "race"
    denied(lambda: s.apply_note(p))
    for p in [plan("append", text="A")]:
        assert s.apply_note(p)["saved"]
        denied(lambda: s.apply_note(p))
    assert s.apply_note(plan("replace", old_text="Hello", text="hi"))["saved"]
    assert s.apply_note(plan("organize", title="new", notebook_id=t))["saved"]
    assert db[n]["body"] == "hi :/" + t + "\n\nA" and db[n]["parent_id"] == t
    assert len(list((s.ROOT / "backups").glob("*.json"))) == 3
    assert s.apply_note(
        s.preview_note("create", title="test", notebook_id=b, text="xx")["plan_id"]
    )["saved"]
    s.paged = lambda *a, **k: dict(items=[db[n].copy(), dict(db[n], id=b)], has_more=False)
    r = s.audit_notebook(b, t)
    assert len(r["duplicate_candidates"]) == 1 and len(r["backlinks"]) == 2
    print("PASS edits and audit (mock)")
