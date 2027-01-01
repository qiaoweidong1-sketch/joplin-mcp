"""Exercise the real stdio handshake with synthetic local services."""

import ast
import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import joplin_core as j
import knowledge as k
import manage
import runtime_config as cfg

ROOT = Path(__file__).resolve().parents[1]
A, B, F = [x * 32 for x in "abf"]

# Independent of the decorators. A newly exposed tool needs a behavior review.
HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
QUERIES = set(
    """
    health_check read_markdown list_notes_recursive read_notes_batch list_notebooks list_notes search_notes read_note list_resources read_image
    list_tags list_links audit_notebook list_backups list_notebook_backups note_tags read_document
    pdf_page_image index_status semantic_search related_notes plan_organization
""".split()
)
MEDIA = {"get_video_info", "get_video_frame", "extract_frames"}
PLANS = {
    "preview_note",
    "preview_restore",
    "preview_links",
    "preview_chat_summary",
    "preview_notebook_changes",
    "preview_notebook_rollback",
}
ADDITIONS = {"create_notebook", "add_tag"}
EDITS = {"apply_note", "apply_batch", "apply_notebook_changes"}
EXPECTED = {
    **dict.fromkeys(QUERIES, (True, False, True, False)),
    **dict.fromkeys(MEDIA, (False, False, True, False)),
    **dict.fromkeys(
        PLANS | ADDITIONS | {"export_resource", "build_vectors"}, (False, False, False, False)
    ),
    **dict.fromkeys(EDITS | {"sync_index"}, (False, True, False, False)),
}


class ToolHints(unittest.TestCase):
    def test_all_source_decorators_include_literal_boolean_hints(self):
        found = {}
        for name in ("joplin_core.py", "server.py", "knowledge.py", "notebook_changes.py"):
            tree = ast.parse((ROOT / name).read_text(encoding="utf8"))
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for deco in func.decorator_list:
                    if not isinstance(deco, ast.Call) or getattr(deco.func, "attr", "") != "tool":
                        continue
                    ann = {kw.arg: kw.value for kw in deco.keywords}.get("annotations")
                    self.assertIsInstance(ann, ast.Call, func.name)
                    self.assertEqual(getattr(ann.func, "id", None), "ToolAnnotations")
                    fields = {kw.arg: kw.value for kw in ann.keywords}
                    self.assertTrue(set(HINTS) <= fields.keys(), func.name)
                    for field in HINTS:
                        self.assertIsInstance(fields[field], ast.Constant, func.name)
                        self.assertIs(type(fields[field].value), bool, func.name)
                    self.assertNotIn(func.name, found)
                    found[func.name] = tuple(fields[field].value for field in HINTS)
        self.assertEqual(found, EXPECTED)


class Diagnostics(unittest.TestCase):
    def detail(self):
        import server

        with (
            patch.object(cfg, "probe_clipper", return_value=True),
            patch.object(cfg, "ollama_status", return_value={}),
            patch.object(j, "backup_dirs", return_value=[]),
        ):
            result = server.diagnostics()
        self.assertFalse(result["joplin"])
        self.assertEqual(result["connection"], "credential_or_api_error")
        self.assertNotIn("test-private-value", str(result))
        return result["connection_detail"]

    def test_store_errors_are_sanitized_and_never_sent(self):
        denied = OSError("test-private-value")
        denied.winerror = 5
        for value, expected in (
            (None, "credential_missing"),
            (denied, "credential_access_denied"),
            (PermissionError("test-private-value"), "credential_access_denied"),
            (RuntimeError("test-private-value"), "credential_store_error"),
        ):
            with (
                self.subTest(reason=expected),
                patch.object(j, "TOKEN", None),
                patch("keyring.get_password", return_value=None, side_effect=value),
                patch.object(j, "stream") as send,
            ):
                self.assertEqual(self.detail(), expected)
                with self.assertRaises(j.CredentialError) as error:
                    j.token()
                self.assertNotIn("test-private-value", str(error.exception))
                send.assert_not_called()

    def test_api_status_is_distinct_from_credential_access(self):
        for status in (401, 403, 500):
            with (
                self.subTest(status=status),
                patch.object(j, "TOKEN", "test-private-value"),
                patch.object(j, "stream", return_value=nullcontext(httpx.Response(status))),
            ):
                self.assertEqual(
                    self.detail(), "api_error" if status == 500 else "authorization_rejected"
                )


class Setup(unittest.TestCase):
    def test_read_only_by_default(self):
        with patch.object(manage, "install") as install:
            manage.main([])
            install.assert_called_once_with(False)
            with self.assertRaises(SystemExit), patch("sys.stderr"):
                manage.main(["wrtie"])
            install.assert_called_once_with(False)
            manage.main(["write"])
            install.assert_called_with(True)

    def test_flags(self):
        self.assertEqual(cfg.write_mode([], {}), (False, "default"))
        self.assertEqual(
            cfg.write_mode(["--read-only"], {cfg.WRITE_FLAG: "1"}), (False, "argument")
        )
        self.assertEqual(cfg.write_mode(["--write"], {cfg.WRITE_FLAG: "0"}), (True, "argument"))
        self.assertRaises(ValueError, cfg.write_mode, ["--write", "--read-only"], {})

    def test_only_loopback_ports(self):
        for raw in ("0", "65536", "", "-1", "41184/path", "http://example.org", "123@host"):
            self.assertRaises(ValueError, cfg.get_port, raw)

    def test_discovery_is_anonymous(self):
        def fake(url, **opts):
            self.assertFalse(opts["trust_env"])
            self.assertFalse(opts["follow_redirects"])
            self.assertNotIn("params", opts)
            self.assertTrue(url.startswith("http://127.0.0.1:") and url.endswith("/ping"))
            return httpx.Response(200, text="JoplinClipperServer" if ":41187/" in url else "other")

        with patch.dict(os.environ, {}, clear=True), patch("httpx.get", side_effect=fake):
            self.assertEqual(cfg.discover_port(), 41187)

    def test_pin_port_never_falls_back(self):
        with (
            patch.dict(os.environ, {cfg.PORT_KEY: "41190"}),
            patch.object(cfg, "probe_clipper", return_value=False) as probe,
        ):
            self.assertRaises(RuntimeError, cfg.discover_port)
            probe.assert_called_once_with(41190, timeout=0.75)

    def test_ambiguous_discovery(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(cfg, "probe_clipper", return_value=True),
        ):
            self.assertRaises(RuntimeError, cfg.discover_port)

    def test_ollama_no_prompt_or_personal_content(self):
        for rows, expected in [
            ([], False),
            ([{"name": "bge-m3:latest"}], True),
            ([{"model": "bge-m3"}], True),
        ]:
            response = httpx.Response(
                200, request=httpx.Request("GET", cfg.OLLAMA + "/api/tags"), json={"models": rows}
            )
            with patch("httpx.get", return_value=response) as api:
                self.assertEqual(cfg.ollama_status()["installed"], expected)
                api.assert_called_once_with(
                    cfg.OLLAMA + "/api/tags", timeout=1.5, trust_env=False, follow_redirects=False
                )
        with patch("httpx.get", side_effect=httpx.ConnectError("offline")):
            self.assertIsNone(cfg.ollama_status()["installed"])

    def test_merge_idempotent_and_preserves_other_tables(self):
        raw = 'title = "中文"\n[mcp_servers.demo]\ncommand="other"\n'
        section = manage.settings(False, "chi_sim+eng", 41189)
        merged = manage.merge(raw, section)
        self.assertEqual(merged, manage.merge(merged, section))
        data = manage.tomllib.loads(merged)
        self.assertEqual(data["mcp_servers"]["joplin"]["env"]["JOPLIN_PORT"], "41189")
        self.assertEqual(data["mcp_servers"]["demo"]["command"], "other")
        self.assertNotIn("token", section.lower())

    def test_export_limit_before_download(self):
        import server

        with (
            patch.object(
                j,
                "list_resources",
                return_value={
                    "items": [
                        dict(
                            id=B, title="sample.pdf", mime="application/pdf", size=33 * 1024 * 1024
                        )
                    ]
                },
            ),
            patch.object(j, "stream") as network,
        ):
            self.assertRaises(ValueError, server.read_document, A, B)
            network.assert_not_called()

    def test_api_transport_exception_never_echoes_token(self):
        with (
            patch.object(j, "TOKEN", "synthetic-secret"),
            patch.object(j, "stream", side_effect=httpx.ReadError("token=synthetic-secret")),
        ):
            with self.assertRaises(RuntimeError) as err:
                j.api("/folders")
            self.assertNotIn("synthetic-secret", str(err.exception))

    def test_readonly_rejects_before_network(self):
        with patch.object(j, "WRITE", False), patch.object(j, "stream") as send:
            self.assertRaises(ValueError, j.api, "/notes", "POST", {})
            send.assert_not_called()


class Updates(unittest.TestCase):
    def setUp(self):
        self.rows = {
            key: dict(
                id=key, title="a", body="aaa", updated_time=10, parent_id=F, markup_language=1
            )
            for key in (A, B)
        }
        for mock in [
            patch.object(j, "WRITE", True),
            patch.object(j, "plans", {}),
            patch.object(j, "note", side_effect=lambda nid: self.rows[nid].copy()),
        ]:
            mock.start()
            self.addCleanup(mock.stop)

    def plan(self, nid):
        return j.preview_note("append", nid, 10, text="new")["plan_id"]

    def test_overlap_ambiguous_replace(self):
        self.assertRaises(ValueError, j.preview_note, "replace", A, 10, text="b", old_text="aa")

    def test_updated_while_confirming_never_starts_batch(self):
        ids = [self.plan(n) for n in (A, B)]

        def change(*args):
            self.rows[B]["updated_time"] += 1
            return True

        with patch.object(j, "confirm", side_effect=change), patch.object(j, "commit") as write:
            self.assertRaises(ValueError, j.submit, ids)
            write.assert_not_called()

    def test_reentry_during_confirmation(self):
        ids = [self.plan(A)]

        def retry(*args):
            self.assertRaises(ValueError, j.submit, ids)
            return False

        with patch.object(j, "confirm", side_effect=retry), patch.object(j, "commit") as write:
            self.assertFalse(j.submit(ids)["saved"])
            write.assert_not_called()

    def test_expired_plan(self):
        with patch.object(j.time, "monotonic", return_value=0):
            pid = self.plan(A)
        with (
            patch.object(j.time, "monotonic", return_value=1800),
            patch.object(j, "confirm") as confirm,
        ):
            self.assertRaises(ValueError, j.submit, [pid])
            confirm.assert_not_called()


class LocalIndex(unittest.TestCase):
    def test_empty_folder_and_delete(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(k, "DB", Path(tmp) / "index.sqlite3"),
            patch.object(j, "path_for", return_value="Test"),
            patch.object(k, "rows", return_value=[]),
        ):
            k.sync_index(F)
            folder = k.index_status()["folders"][0]
            self.assertEqual(
                (folder["notes"], folder["pending_vectors"], folder["ocr_chunks"]), (0, 0, 0)
            )
            self.assertIsInstance(folder["last_complete"], int)

    def test_index_batch_avoids_connection_per_note(self):
        docs = [dict(id=f"{n:032x}", title="示例", parent_id=F, updated_time=1) for n in range(25)]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(k, "DB", Path(tmp) / "notes.sqlite3"),
            patch.object(j, "path_for", return_value="Test"),
            patch.object(k, "rows", return_value=docs),
            patch.object(k, "sources", return_value=({"body": "一段文字"}, 0)),
            patch.object(k.sqlite3, "connect", wraps=k.sqlite3.connect) as connect,
        ):
            self.assertEqual(k.sync_index(F, 25)["updated"], 25)
            # One cross-process lease plus the two existing index connections.
            self.assertEqual(
                sum(str(call.args[0]).endswith(".worker") for call in connect.call_args_list), 1
            )
            self.assertLessEqual(connect.call_count, 3)
            self.assertEqual(len(k.semantic_search("文", mode="keyword", limit=30)["items"]), 25)
            self.assertEqual(k.sync_index(F, 25)["updated"], 0)

    def test_mid_batch_committed_items_survive(self):
        docs = [dict(id=n, title="test", parent_id=F, updated_time=1) for n in (A, B)]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(k, "DB", Path(tmp) / "db"),
            patch.object(j, "path_for", return_value="Test"),
            patch.object(k, "rows", return_value=docs),
            patch.object(
                k, "sources", side_effect=[({"body": "sample"}, 0), RuntimeError("offline")]
            ),
        ):
            self.assertEqual(k.sync_index(F)["failed"], 1)
            status = k.index_status()["folders"][0]
            self.assertEqual(status["notes"], 1)
            self.assertIsNone(status["last_complete"])


class Stdio(unittest.TestCase):
    def test_two_modes_and_health_via_mcp(self):
        async def check(write):
            with tempfile.TemporaryDirectory() as temp:
                env = {
                    cfg.WRITE_FLAG: str(int(not write)),
                    cfg.PORT_KEY: "41191",
                    "JOPLIN_DATA_DIR": temp,
                }
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "tests.stdio_fixture", "--write" if write else "--read-only"],
                    cwd=str(ROOT),
                    env=env,
                )
                async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    names = {t.name for t in tools}
                    count = 39 if write else 34
                    self.assertEqual(len(names), count)
                    self.assertEqual(
                        names, set(EXPECTED) if write else set(EXPECTED) - (ADDITIONS | EDITS)
                    )
                    for tool in tools:
                        self.assertIsNotNone(tool.annotations, tool.name)
                        values = tool.annotations.model_dump(exclude_none=True)
                        self.assertTrue(all(type(values.get(h)) is bool for h in HINTS), tool.name)
                        self.assertEqual(
                            tuple(values[h] for h in HINTS), EXPECTED[tool.name], tool.name
                        )
                    for name in (
                        "apply_note",
                        "apply_batch",
                        "add_tag",
                        "create_notebook",
                        "apply_notebook_changes",
                    ):
                        self.assertEqual(name in names, write)
                    out = await session.call_tool("health_check", {})
                    self.assertFalse(out.isError)
                    info = out.structuredContent
                    self.assertEqual(info["write"], write)
                    self.assertEqual(info["write_source"], "argument")
                    self.assertEqual(info["port"], 41191)
                    self.assertEqual(info["tool_count"], count)
                    self.assertEqual(info["connection"], "ok")
                    self.assertIsNone(info["connection_detail"])
                    self.assertNotIn("synthetic-key", str(out))
                    self.assertFalse((await session.call_tool("list_notebooks", {})).isError)

        for write in (True, False):
            with self.subTest(write=write):
                asyncio.run(check(write))

    def test_directory_previews_and_rollback_via_stdio(self):
        async def roundtrip(write):
            with tempfile.TemporaryDirectory() as temp:
                env = {cfg.PORT_KEY: "41191", "JOPLIN_DATA_DIR": temp}
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "tests.stdio_fixture", "--write" if write else "--read-only"],
                    cwd=str(ROOT),
                    env=env,
                )
                async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
                    await session.initialize()

                    async def call(name, **kwargs):
                        result = await session.call_tool(name, kwargs)
                        self.assertFalse(result.isError, result.content)
                        self.assertNotIn("synthetic-key", str(result))
                        return result.structuredContent

                    p = await call(
                        "preview_notebook_changes",
                        changes=[dict(notebook_id=A, title="项目", parent_id=B)],
                    )
                    self.assertEqual(p["changes"][0]["after"], "工作 / 项目")
                    self.assertEqual(p["write_enabled"], write)
                    if not write:
                        self.assertFalse(any(Path(temp).rglob("*.json")))
                        return
                    out = await call("apply_notebook_changes", plan_id=p["plan_id"])
                    self.assertTrue(out["saved"])
                    history = await call("list_notebook_backups")
                    self.assertEqual(history["result"][0]["backup_id"], out["backup_id"])
                    undo = await call("preview_notebook_rollback", backup_id=out["backup_id"])
                    self.assertEqual(undo["changes"][0]["after"], "收件箱")
                    self.assertTrue(
                        (await call("apply_notebook_changes", plan_id=undo["plan_id"]))["saved"]
                    )
                    after = await call("list_notebooks")
                    self.assertTrue(
                        any(x["path"] == "收件箱" and x["id"] == A for x in after["result"])
                    )

        for write in (False, True):
            with self.subTest(write=write):
                asyncio.run(roundtrip(write))

    def test_invalid_server_arg(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "server.py"), "--writ"], capture_output=True, timeout=15
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
