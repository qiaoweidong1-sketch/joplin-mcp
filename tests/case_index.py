import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path

import knowledge as s

j = s.j
A, B, N, M, R = [x * 32 for x in "abcde"]
docs = {
    N: dict(
        id=N,
        title="Sample",
        body="# Garden Journal\nPlants",
        updated_time=10,
        parent_id=A,
        markup_language=1,
    ),
    M: dict(
        id=M,
        title="Journal",
        body="Plants [ref](:/" + N + ")",
        updated_time=10,
        parent_id=A,
        markup_language=1,
    ),
}
j.note = lambda n: docs[n].copy()
j.list_notebooks = lambda: [dict(id=A, path="Test"), dict(id=B, path="Garden")]
j.api = lambda *a, **k: dict(ocr_text="orchid_care")


def pages(path, *a, **k):
    if path.endswith("/notes"):
        items = list(docs.values())
    else:
        items = [dict(id=R, mime="image/png", size=30)] if N in path else []
    return dict(items=items, has_more=False)


j.paged = pages
with tempfile.TemporaryDirectory() as tmp:
    s.DB = Path(tmp) / "test.db"
    assert s.sync_index(A, 1)["remaining"] == 1
    assert s.sync_index(A)["updated"] == 1
    assert s.sync_index(A)["updated"] == 0
    assert s.semantic_search("orchid_care", ocr_only=True)["items"][0]["source"] == R
    assert s.related_notes(N)["backlinks"][0]["id"] == M
    assert len(s.preview_links(N, M)) == 1
    assert any(x["target_id"] == B for x in s.plan_organization(A, {"Garden": B})["items"])
    assert s.preview_chat_summary("测试", "段落", A)["preview"]["plan_id"]
    assert s.preview_chat_summary("测试", "段落", append_to=M)["preview"]["plan_id"]

    class Stub:
        def post(self, url, json):
            assert url == s.LOCAL
            self.data = [
                [1.0, 0.0] if "Garden" in q or "花园" in q else [0.0, 1.0] for q in json["input"]
            ]
            return self

        def raise_for_status(self):
            pass

        def json(self):
            return dict(embeddings=self.data)

    s.httpx.Client = lambda **k: nullcontext(Stub())
    assert s.build_vectors(A)["remaining"] == 0
    assert s.semantic_search("花园", mode="semantic")["items"][0]["id"] == N
    docs[N].update(body="new", updated_time=20)
    del docs[M]
    r = s.sync_index(A)
    assert r["updated"] == r["removed"] == 1
    assert s.index_status()["folders"][0]["pending_vectors"] == 1  # unchanged OCR keeps its vector
    assert not s.semantic_search("Plants", mode="keyword")["items"]
    assert all(x["id"] != M for x in s.semantic_search("Plants")["items"])
    assert s.sync_index(A, refresh_ocr=True)["updated"] == 1
    print("PASS incremental, OCR, vectors (stub), links, organize, chat")
    if len(sys.argv) > 1:
        data = Path(sys.argv[1]).read_bytes()
        s.OCR_LANG = "eng"
        j.api = lambda *a, **k: data
        text = s.recognize(R)
        assert "CACHE" in text
        print("PASS Tesseract", text)
