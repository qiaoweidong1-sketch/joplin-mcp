"""In-process fixtures only, with the same entry point a real client launches."""

import runpy
import sys
import types

import httpx


def mock(request):
    assert request.url.host == "127.0.0.1"
    if request.url.path == "/api/tags":
        return httpx.Response(200, json={"models": []})
    assert request.url.port == 41191
    if request.url.path == "/ping":
        assert "token" not in request.url.params
        return httpx.Response(200, text="JoplinClipperServer")
    assert request.url.path == "/folders"
    assert request.url.params.get("token") == "synthetic-key"
    return httpx.Response(200, json={"items": [], "has_more": False})


if __name__ == "__main__":
    sys.modules["keyring"] = types.SimpleNamespace(get_password=lambda *_: "synthetic-key")
    httpx.HTTPTransport.handle_request = lambda self, req: mock(req)
    runpy.run_module("server", run_name="__main__")
