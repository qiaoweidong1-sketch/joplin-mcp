"""In-process fixtures only, with the same entry point a real client launches."""

import json
import runpy
import sys
import types

import httpx

A, B = "a" * 32, "b" * 32
books = {
    A: dict(id=A, title="收件箱", parent_id="", updated_time=1),
    B: dict(id=B, title="工作", parent_id="", updated_time=1),
}


def mock(request):
    assert request.url.host == "127.0.0.1"
    if request.url.path == "/api/tags":
        return httpx.Response(200, json={"models": []})
    assert request.url.port == 41191
    if request.url.path == "/ping":
        assert "token" not in request.url.params
        return httpx.Response(200, text="JoplinClipperServer")
    assert request.url.params.get("token") == "synthetic-key"
    if request.method == "PUT":
        assert request.url.path == "/folders/" + A
        attrs = json.loads(request.content)
        assert set(attrs) <= {"title", "parent_id"}
        books[A].update(attrs)
        books[A]["updated_time"] += 1
        return httpx.Response(200, json=books[A])
    assert request.url.path == "/folders" and request.method == "GET"
    # The server has already parsed its real command line and registered its tools.
    import joplin_core

    joplin_core.confirm = lambda *args: True
    return httpx.Response(200, json={"items": list(books.values()), "has_more": False})


if __name__ == "__main__":
    sys.modules["keyring"] = types.SimpleNamespace(get_password=lambda *_: "synthetic-key")
    httpx.HTTPTransport.handle_request = lambda self, req: mock(req)
    runpy.run_module("server", run_name="__main__")
