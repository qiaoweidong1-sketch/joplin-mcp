"""Regression cases for multi-device use. No requests to users' services."""

import os
import sqlite3
import tempfile
import unittest
from array import array
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx

import dashboard
import index_worker as iw
import joplin_core as j
import knowledge as k
import manage
import reading
import server
import updates
from access import ALLOW, DENY, Policy

A, B, C, N, M, D = ("1" * 32, "2" * 32, "3" * 32, "4" * 32, "5" * 32, "6" * 32)


def row(n=N, folder=A, body="oldvalue"):
    return dict(id=n, parent_id=folder, title="Demo", updated_time=10, body=body, markup_language=1)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.notes = {N: row()}
        self.books = [
            dict(id=A, parent_id="", title="A"),
            dict(id=B, parent_id=A, title="B"),
            dict(id=C, parent_id=B, title="C"),
            dict(id=D, parent_id="", title="D"),
        ]
        self.listings = 0
        for p in (
            patch.object(k, "DB", self.tmp / "notes.sqlite3"),
            patch.object(j, "ROOT", self.tmp),
            patch.object(j, "plans", {}),
            patch.object(j, "confirm", return_value=True),
            patch.object(j, "POLICY", Policy.load({})),
            patch.object(k, "_SCANS", {}),
            patch.object(reading, "bodies", reading.Cache(4000000)),
            patch.object(reading, "pages", reading.Cache(100000)),
            patch.object(j, "WRITE", True),
            patch.object(j, "api", side_effect=self.api),
            patch.object(
                httpx.HTTPTransport, "handle_request", side_effect=AssertionError("no HTTP")
            ),
        ):
            p.start()
            self.addCleanup(p.stop)

    def api(self, path, method="GET", payload=None, **opts):
        if path == "/folders":
            return dict(items=self.books, has_more=False)
        if path == "/search":
            return dict(items=list(self.notes.values()), has_more=False)
        if path.startswith("/folders/") and path.endswith("/notes"):
            self.listings += 1
            entries = [n for n in self.notes.values() if n["parent_id"] == path.split("/")[2]]
            if opts.get("order_by") == "updated_time":
                entries.sort(key=lambda n: n["updated_time"], reverse=opts["order_dir"] == "DESC")
            i = (opts["page"] - 1) * opts["limit"]
            end = i + opts["limit"]
            return dict(items=entries[i:end], has_more=len(entries) > end)
        if path.endswith("/resources"):
            return dict(items=[], has_more=False)
        if path.startswith("/notes/"):
            doc = self.notes[path.split("/")[2]]
            if method == "PUT":
                doc.update(payload)
                doc["updated_time"] += 1
                return doc.copy()
            return {f: doc[f] for f in opts["fields"].split(",")}
        raise AssertionError(path)

    def test_queries_never_create_the_index_directory(self):
        with patch.object(k, "DB", self.tmp / "尚未创建 #100%" / "index.db"):
            for scope in ({}, {ALLOW: A}):
                j.POLICY = Policy.load(scope)
                self.assertFalse(k.index_status()["folders"])
                self.assertFalse(k.semantic_search("demo", A, mode="keyword")["items"])
                self.assertFalse(k.related_notes(N)["backlinks"])
                self.assertFalse(k.plan_organization(A, {"demo": B})["items"])
                self.assertFalse(k.DB.parent.exists())

    def test_real_and_legacy_indexes_are_read_only_even_with_scope(self):
        with patch.object(k, "DB", self.tmp / "笔记 #100%" / "notes.sqlite3"):
            k.sync_index(A)
            for legacy in (False, True):
                if legacy:
                    with k.database() as db:
                        db.execute("drop table failures")
                before = k.DB.read_bytes()
                for scope in ({}, {ALLOW: A}):
                    j.POLICY = Policy.load(scope)
                    self.assertEqual(k.index_status()["folders"][0]["notes"], 1)
                    self.assertEqual(k.semantic_search("demo", A)["items"][0]["id"], N)
                    with k.visible_database(A) as db:
                        self.assertEqual(db.execute("pragma query_only").fetchone()[0], 1)
                        with self.assertRaises(sqlite3.OperationalError):
                            db.execute("delete from main.docs")
                    self.assertEqual(k.DB.read_bytes(), before)
                self.assertEqual(set(k.DB.parent.iterdir()), {k.DB, Path(str(k.DB) + ".worker")})

    def test_vector_fill_preserves_a_concurrent_result(self):
        k.sync_index(A)
        j.POLICY = Policy.load({ALLOW: A})
        original = array("f", [1.0, 0.0]).tobytes()

        def another_writer(strings):
            with k.database() as db:
                db.execute("update parts set vec=? where doc=?", (original, N))
            return [array("f", [0.0, 1.0])]

        with patch.object(k, "embed", side_effect=another_writer):
            self.assertEqual(k.build_vectors(A), dict(processed=0, remaining=0))
        with k.visible_database(A) as db:
            self.assertEqual(db.execute("select vec from parts").fetchone()[0], original)

    def test_thousand_notes_one_listing_per_page(self):
        self.notes = {f"{i:032x}": row(f"{i:032x}") for i in range(1000)}
        with patch.object(k, "sources", return_value=({"body": "Example"}, 0)):
            for i in range(50):
                result = k.sync_index(A)
                self.assertEqual(result["remaining"], 1000 - 20 * (i + 1))
            self.assertEqual(self.listings, 10)
            self.assertEqual(k.sync_index(A)["updated"], 0)
            self.assertEqual(self.listings, 20)

    def test_bad_note_does_not_starve_rest_and_is_retried(self):
        self.notes = {f"{i:032x}": row(f"{i:032x}") for i in range(10)}
        bad = list(self.notes)[3]

        def download(d):
            if d["id"] == bad:
                raise RuntimeError("simulated failure")
            return {"body": "body"}, 0

        with patch.object(k, "sources", side_effect=download):
            result = k.sync_index(A)
        self.assertEqual((result["updated"], result["failed"], result["remaining"]), (9, 1, 0))
        self.assertNotIn("simulated failure", str(result))
        self.assertEqual(result["failures_this_batch"][0]["id"], bad)
        self.assertEqual(k.index_status()["folders"][0]["failed"], 1)
        retry = k.sync_index(A)
        self.assertEqual((retry["updated"], retry["failed"]), (1, 0))
        self.assertEqual(k.index_status()["folders"][0]["notes"], 10)

    def test_after_edit_and_move(self):
        k.sync_index(A)
        k.sync_index(B)
        plan = j.preview_note("replace", N, 10, text="newvalue", old_text="oldvalue")
        result = j.submit([plan["plan_id"]])
        self.assertEqual(result["completed"][0]["index"], "updated")
        self.assertFalse(k.semantic_search("oldvalue", mode="keyword")["items"])
        self.assertTrue(k.semantic_search("newvalue", mode="exact")["items"])
        plan = j.preview_note("organize", N, 11, notebook_id=B)
        j.submit([plan["plan_id"]])
        self.assertFalse(k.semantic_search("newvalue", A)["items"])
        self.assertTrue(k.semantic_search("newvalue", B)["items"])
        plan = j.preview_note("organize", N, 12, notebook_id=D)
        j.submit([plan["plan_id"]])
        self.assertFalse(k.semantic_search("newvalue")["items"])

    def test_cache_failure_does_not_report_write_failure(self):
        plan = j.preview_note("append", N, 10, text="new")
        with patch.object(k, "refresh_written", side_effect=OSError("disk")):
            result = j.submit([plan["plan_id"]])
        self.assertTrue(result["saved"])
        self.assertEqual(result["completed"][0]["index"], "refresh_required")
        self.assertEqual(self.notes[N]["updated_time"], 11)

    def test_identifier_boundaries_and_regex(self):
        self.notes[N]["body"] = "arvalid rvalid_q RVALID"
        self.notes[M] = row(M, body="x " * 399 + "rvalid <= 1;")
        k.sync_index(A)

        def found(q, **kwargs):
            return k.semantic_search(q, **kwargs)["items"]

        exact = found("rvalid", mode="exact")
        self.assertEqual([(r["id"], r["match_offset"]) for r in exact], [(M, 798)])
        self.assertEqual(len(found("rvalid", mode="exact", case_sensitive=False)), 2)
        self.assertEqual(len(found(r"rva\w+\s*<=\s*1", mode="regex")), 1)
        self.assertFalse(found("ready", mode="exact"))
        self.assertRaises(ValueError, found, "[", mode="regex")
        self.assertRaises(ValueError, found, "x" * 513, mode="regex")
        self.assertEqual(len(found("Demo", mode="exact")), 2)

    def test_scope_includes_descendants_and_excludes_denied_subtrees(self):
        j.POLICY = Policy.load({ALLOW: A, DENY: C})
        self.assertEqual(j.visible_folders(), {A, B})
        j.POLICY = Policy.load({ALLOW: B, DENY: A})
        self.assertFalse(j.list_notebooks())
        j.POLICY = Policy.load({ALLOW: B})
        self.assertEqual(j.list_notebooks()[0]["path"], "B")
        self.books[0]["parent_id"] = C
        self.assertFalse(j.list_notebooks())

    def test_scope_cannot_be_empty_or_malformed(self):
        for invalid in ("", "   ", "abc", A + ",", A + ",*"):
            self.assertRaises(ValueError, Policy.load, {ALLOW: invalid})

    def test_scoped_live_api_and_destinations(self):
        self.notes[M] = row(M, D)
        j.POLICY = Policy.load({ALLOW: A, DENY: C})
        self.assertEqual([n["id"] for n in j.search_notes("demo")["items"]], [N])
        for fn, args in [
            (j.read_note, [M]),
            (j.list_notes, [D]),
            (j.list_resources, [M]),
            (j.list_backups, [M]),
            (j.audit_notebook, [C]),
            (j.list_links, [M]),
            (server.note_tags, [M]),
            (j.list_tags, []),
            (k.sync_index, [D]),
            (k.build_vectors, [D]),
        ]:
            self.assertRaises(ValueError, fn, *args)
        self.assertRaises(ValueError, j.preview_note, "organize", N, 10, notebook_id=C)
        self.assertRaises(ValueError, j.preview_note, "create", title="X", notebook_id=D)
        plan = j.preview_note("append", N, 10, text="X")
        self.notes[N]["parent_id"] = D
        self.assertRaises(ValueError, j.submit, [plan["plan_id"]])
        self.assertEqual(self.notes[N]["updated_time"], 10)

    def test_private_notebook_cannot_leak_through_old_index(self):
        self.notes[M] = row(M, D, "privateword")
        k.sync_index(A)
        k.sync_index(D)
        j.POLICY = Policy.load({ALLOW: A})
        self.assertFalse(k.semantic_search("privateword")["items"])
        self.assertEqual(len(k.index_status()["folders"]), 1)
        self.assertEqual(k.semantic_search("oldvalue")["items"][0]["id"], N)
        self.notes[N]["parent_id"] = D
        self.assertFalse(k.semantic_search("oldvalue")["items"])
        self.assertFalse(k.plan_organization(A, {"oldvalue": B})["items"])
        with patch.object(k, "embed") as embed:
            self.assertEqual(k.build_vectors(A)["processed"], 0)
            embed.assert_not_called()

    def test_config_preserves_user_settings(self):
        raw = (
            '[mcp_servers."joplin"]\nenabled=false\nstartup_timeout_sec=95\n'
            'disabled_tools=["export_resource"]\n[mcp_servers.joplin.env]\n'
            f'JOPLIN_ALLOW_NOTEBOOKS="{A}"\nJOPLIN_DATA_DIR="D:/Temp/MCP"\n'
            '# keep this comment\n[mcp_servers.other]\ncommand="test"\n'
        )
        section = manage.settings(False, "eng", 41189)
        result = manage.merge(raw, section)
        self.assertIn("# keep this comment", result)
        self.assertEqual(manage.merge(result, section), result)
        entry = manage.tomllib.loads(result)["mcp_servers"]["joplin"]
        self.assertEqual(entry["disabled_tools"], ["export_resource"])
        self.assertEqual(entry["env"][ALLOW], A)
        self.assertEqual(entry["env"]["JOPLIN_DATA_DIR"], "D:/Temp/MCP")
        self.assertEqual(entry["env"]["JOPLIN_PORT"], "41189")
        self.assertEqual(entry["startup_timeout_sec"], 95)
        self.assertFalse(entry["enabled"])

    def test_rollback_repoints_only_joplin_in_read_only_mode(self):
        config = self.tmp / "config.toml"
        exe = self.tmp / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        exe.parent.mkdir(parents=True)
        exe.touch()
        for name in ("server.py", "joplin_core.py"):
            (self.tmp / name).touch()
        section = manage.tomlkit.parse(manage.settings(True))
        opts = section["mcp_servers"]["joplin"]
        opts["command"] = str(exe)
        opts["args"] = [str(self.tmp / "server.py"), "--write"]
        config.with_name("config.toml.before-joplin-test").write_text(
            manage.tomlkit.dumps(section), encoding="utf8"
        )
        config.write_text('title="keep"\n' + manage.settings(True), encoding="utf8")
        with (
            patch.object(manage, "CFG", config),
            patch("builtins.input", return_value="y"),
            patch.dict(os.environ),
            redirect_stdout(StringIO()),
        ):
            manage.rollback()
        data = manage.tomllib.loads(config.read_text(encoding="utf8"))
        self.assertEqual(data["title"], "keep")
        self.assertEqual(
            data["mcp_servers"]["joplin"]["args"], [str(self.tmp / "server.py"), "--read-only"]
        )

    def test_notifier_ignores_untrusted_metadata_and_can_be_disabled(self):
        self.assertGreater(updates.version_key("v1.10.0"), updates.version_key("v1.9.9"))
        with patch("httpx.get") as request:
            with patch.dict(os.environ, {"JOPLIN_CHECK_UPDATES": "0"}):
                updates.check(automatic=True)
            request.assert_not_called()
            request.return_value.json.return_value = {
                "tag_name": "v99.0.0",
                "html_url": "https://example.org",
            }
            with redirect_stdout(StringIO()) as out:
                updates.check()
            self.assertIn(updates.URL, out.getvalue())
            self.assertNotIn("example.org", out.getvalue())
            request.return_value.json.return_value = {"tag_name": "not a version"}
            self.assertRaises(ValueError, updates.latest)

    def test_worker_disabled_or_invalid_never_scans(self):
        for env in (
            {},
            {iw.MODE: ""},
            {iw.MODE: "yes"},
            {iw.MODE: "all", iw.INTERVAL: "0"},
            {iw.MODE: "all", iw.INTERVAL: "1441"},
        ):
            worker = iw.Worker(env)
            worker.start()
            worker.cycle()
            self.assertIsNone(worker.thread)
        self.assertFalse(k.DB.exists())
        j.api.assert_not_called()

    def test_recursive_pages_and_batch(self):
        self.notes[M] = row(M, C)
        self.notes[D] = row(D, D)
        first = server.list_notes_recursive(A, page_size=1)
        self.assertTrue(first["has_more"])
        self.assertEqual(first["total"], 2)
        self.assertNotIn("body", first["items"][0])
        self.assertEqual(server.list_notes_recursive(A, page=2, page_size=1)["items"][0]["id"], M)
        self.assertEqual(server.list_notes_recursive(A, updated_after=10)["total"], 0)
        result = server.read_notes_batch([M, N], 3)
        self.assertEqual([r["id"] for r in result], [M, N])
        self.assertEqual(result[0]["next_offset"], 3)
        self.assertEqual(result[1]["body"], "old")
        for keys, limit in [([], 1), ([N, N], 1), ([N, M], 15001), ([N], 0), ([N] * 11, 1)]:
            self.assertRaises(ValueError, server.read_notes_batch, keys, limit)
        self.assertFalse(k.DB.exists())

    def test_automatic_incremental_lifecycle(self):
        worker = iw.Worker({iw.MODE: A})
        self.assertEqual(worker.minutes, 30)
        self.notes.update({format(i, "032x"): row(format(i, "032x"), C) for i in range(7)})
        self.notes[M] = row(M, D)
        with (
            patch.object(k, "sources", wraps=k.sources) as read,
            patch.object(k, "embed", side_effect=AssertionError),
        ):
            worker.cycle()
            self.assertEqual(worker.snapshot()["last_result"]["updated"], 8)
            worker.cycle()
            self.assertEqual(read.call_count, 8)
            self.notes[N].update(updated_time=11, body="new")
            del self.notes[format(0, "032x")]
            worker.cycle()
            self.assertEqual(read.call_count, 9)
            self.assertEqual(worker.snapshot()["last_result"]["removed"], 1)
            self.assertEqual(worker.snapshot()["state"], "ok")
        self.assertNotIn(A, str(worker.snapshot()))

    def test_worker_respects_policy_and_new_children(self):
        self.notes[M] = row(M, C)
        j.POLICY = Policy.load({ALLOW: A, DENY: B})
        self.assertEqual(server.list_notes_recursive(A)["total"], 1)
        self.assertRaises(ValueError, server.read_notes_batch, [N, M])
        self.assertRaises(ValueError, server.list_notes_recursive, C)
        worker = iw.Worker({iw.MODE: "all"})
        worker.cycle()
        self.assertEqual(worker.snapshot()["last_result"]["folders"], 1)
        self.books[-1]["parent_id"] = A
        worker.cycle()
        self.assertEqual(worker.snapshot()["last_result"]["folders"], 2)
        blocked = iw.Worker({iw.MODE: C})
        blocked.cycle()
        self.assertEqual(blocked.snapshot()["state"], "error")

    def test_worker_lock_failure_recovery_and_shutdown(self):
        worker = iw.Worker({iw.MODE: A, iw.INTERVAL: "1"})
        lease = sqlite3.connect(str(k.DB) + ".worker")
        try:
            lease.execute("begin immediate")
            worker.cycle()
            self.assertEqual(worker.snapshot()["state"], "busy")
        finally:
            lease.close()
        with patch.object(j, "list_notebooks", side_effect=RuntimeError("private")):
            worker.cycle()
            self.assertNotIn("private", str(worker.snapshot()))
            self.assertEqual(worker.snapshot()["state"], "error")
        with patch.object(k, "sources", side_effect=ValueError("private")):
            worker.cycle()
            self.assertEqual(worker.snapshot()["state"], "partial")
        with patch.object(worker.stop, "wait", return_value=True) as wait:
            worker.start()
            worker.thread.join(5)
            self.assertFalse(worker.thread.is_alive())
            wait.assert_called_once_with(60)
        self.assertEqual(worker.snapshot()["last_result"]["updated"], 1)

    def test_menu_auto_index_preserves_mode_and_scope(self):
        path = self.tmp / "config.toml"
        path.write_text(
            manage.settings(True).replace(
                "env = {", 'env = { JOPLIN_ALLOW_NOTEBOOKS = "' + A + '", '
            ),
            encoding="utf8",
        )
        with patch.object(manage, "CFG", path), redirect_stdout(StringIO()):
            before = manage.read_settings()
            with patch("builtins.input", side_effect=["all", "", "NO"]):
                manage.configure_auto()
            self.assertEqual(before, manage.read_settings())
            with patch("builtins.input", side_effect=[A, "", "YES"]):
                manage.configure_auto()
            before["env"].update({iw.MODE: A, iw.INTERVAL: "30"})
            self.assertEqual(before, manage.read_settings())

    def test_batch_resume_and_revision_guard(self):
        self.notes[M] = row(M, C, "0123456789")
        chunks = server.read_notes_batch([N, M], 3, [3, 5], [10, 10])
        self.assertEqual([c["body"] for c in chunks], ["val", "567"])
        self.assertEqual([c["next_offset"] for c in chunks], [6, 8])
        self.notes[M]["updated_time"] = 11
        with self.assertRaisesRegex(ValueError, "版本已变化"):
            server.read_notes_batch([N, M], 3, [6, 8], [10, 10])
        for offsets, versions in (([0], None), ([-1, 0], None), ([0, 22], None), (None, [10])):
            self.assertRaises(ValueError, server.read_notes_batch, [N, M], 3, offsets, versions)

    def test_time_filtered_listing_stops_before_older_pages(self):
        self.notes = {f"{i:032x}": row(f"{i:032x}", D) for i in range(1000)}
        for i, n in enumerate(self.notes.values()):
            n["updated_time"] = i + 1
        page = server.list_notes_recursive(D, updated_after=990)
        self.assertEqual([n["updated_time"] for n in page["items"]], list(range(1000, 990, -1)))
        self.assertEqual(self.listings, 1)
        self.assertFalse(any("body" in r for r in page["items"]))

    def test_unrestricted_worker_lists_tree_once_and_reports_progress(self):
        self.notes = {f"{i:032x}": row(f"{i:032x}") for i in range(21)}
        worker = iw.Worker({iw.MODE: "all"})
        seen = []

        def observe(note):
            seen.append(worker.snapshot()["progress"]["updated"])
            return {"body": "sample"}, 0

        with (
            patch.object(k, "sources", side_effect=observe),
            patch.object(j, "list_notebooks", wraps=j.list_notebooks) as tree,
        ):
            worker.cycle()
            tree.assert_called_once()
        self.assertEqual(seen[5], 5)
        self.assertEqual(worker.snapshot()["progress"]["completed"], 4)
        self.assertEqual(worker.snapshot()["last_result"]["updated"], 21)

    def test_worker_skips_moved_subtree(self):
        worker = iw.Worker({iw.MODE: A})
        self.notes[M] = row(M, C)

        def move(row):
            self.books[2]["parent_id"] = D
            return {"body": "sample"}, 0

        with patch.object(k, "sources", side_effect=move) as read:
            worker.cycle()
        self.assertEqual(worker.snapshot()["state"], "error")
        self.assertEqual(read.call_count, 1)

    def test_busy_worker_rechecks_lease_early(self):
        worker = iw.Worker({iw.MODE: "all"})
        lease = sqlite3.connect(str(k.DB) + ".worker")
        try:
            lease.execute("begin immediate")
            with patch.object(worker.stop, "wait", return_value=True) as wait:
                worker.run()
                wait.assert_called_once_with(60)
            self.assertEqual(worker.snapshot()["state"], "busy")
            self.assertGreater(worker.snapshot()["next_attempt"], worker.snapshot()["last_attempt"])
        finally:
            lease.close()

    def test_cursor_thousand_notes_one_pass(self):
        self.notes = {f"{i:032x}": row(f"{i:032x}", D) for i in range(1000)}
        expected = sorted(self.notes)
        part = server.list_notes_recursive(D)
        actual = []
        self.notes[M] = row(M, D)
        while True:
            actual.extend(n["id"] for n in part["items"])
            if not part["has_more"]:
                break
            part = server.list_notes_recursive(D, cursor=part["next_cursor"])
        self.assertEqual(actual, expected)
        self.assertEqual(self.listings, 10)

    def test_cursor_scope_expiry_and_permission(self):
        j.POLICY = Policy.load({ALLOW: A})
        self.notes[M] = row(M, B)
        token = server.list_notes_recursive(A, page_size=1)["next_cursor"]
        self.assertRaises(ValueError, server.list_notes_recursive, B, page_size=1, cursor=token)
        self.notes[M]["parent_id"] = D
        self.assertRaises(ValueError, server.list_notes_recursive, A, page_size=1, cursor=token)
        with patch("reading.time.monotonic", return_value=1e18):
            self.assertRaises(ValueError, server.list_notes_recursive, A, page_size=1, cursor=token)

    def test_long_read_checks_metadata_and_body_once(self):
        self.notes[N]["body"] = "长" * 90000
        with patch.object(j, "note", wraps=j.note) as full:
            for start in range(0, 90000, 3000):
                result = server.read_notes_batch([N], 3000, [start], [10])
                self.assertEqual(len(result[0]["body"]), 3000)
            self.assertEqual(full.call_count, 1)
            self.notes[N].update(updated_time=11, body="changed")
            self.assertRaises(ValueError, j.read_note, N, 3000, 3000, 10)
            self.assertEqual(j.read_note(N)["body"], "changed")

    def test_markdown_duplicate_titles_fences_and_revision(self):
        self.notes[N]["body"] = "# A\n~~~sv\n# ignored\n~~~\n## B\ntext\n# A\nlast"
        outline = server.read_markdown(N)["outline"]
        self.assertEqual([x["line"] for x in outline], [1, 5, 7])
        section = server.read_markdown(N, 1, expected_updated_time=10)
        self.assertTrue(section["body"].endswith("text\n"))
        self.assertNotIn("last", section["body"])
        self.assertEqual(server.read_markdown(N, 5, 0, 3, 10)["next_offset"], 3)
        self.assertRaises(ValueError, server.read_markdown, N, 5)
        self.notes[N]["updated_time"] = 12
        self.assertRaises(ValueError, server.read_markdown, N, 5, 0, 3, 10)

    def test_vector_reuse_matches_inputs(self):
        self.notes[N]["body"] = "a" * 800 + "b" * 800 + "c" * 800
        k.sync_index(A)
        with patch.object(k, "embed", side_effect=lambda x: [array("f", [1, 0]) for _ in x]):
            self.assertEqual(k.build_vectors(A)["processed"], 3)
            self.notes[N].update(body=self.notes[N]["body"][:-1] + "z", updated_time=11)
            k.sync_index(A)
            self.assertEqual(k.build_vectors(A)["processed"], 1)
            self.notes[N].update(title="changed", updated_time=12)
            k.sync_index(A)
            self.assertEqual(k.build_vectors(A)["processed"], 3)

    def test_orphan_cleanup_only_on_full_success(self):
        self.notes[M] = row(M, D, "removed")
        k.sync_index(D)
        self.books.pop()
        worker = iw.Worker({iw.MODE: A})
        worker.cycle()
        self.assertTrue(k.semantic_search("removed", mode="keyword")["items"])
        j.POLICY = Policy.load({ALLOW: A})
        worker = iw.Worker({iw.MODE: "all"})
        worker.cycle()
        j.POLICY = Policy.load({})
        self.assertTrue(k.semantic_search("removed", mode="keyword")["items"])
        worker.cycle()
        self.assertEqual(worker.snapshot()["last_result"]["removed"], 1)
        self.assertFalse(k.semantic_search("removed", mode="keyword")["items"])

    def test_manual_scan_honors_worker_lease(self):
        with k.scan_lease():
            self.assertRaises(RuntimeError, k.sync_index, A)
        self.assertEqual(k.sync_index(A)["updated"], 1)

    def test_worker_continues_and_publishes_aggregate(self):
        self.notes[M] = row(M, D)
        orig = k._sync_batch

        def flaky(fid, *args, **kwargs):
            if fid == A:
                raise RuntimeError("secret")
            return orig(fid, *args, **kwargs)

        with patch.object(k, "_sync_batch", side_effect=flaky):
            worker = iw.Worker({iw.MODE: "all"}, publish=True)
            worker.cycle()
        result = dashboard.read_progress(k.DB.with_suffix(".progress.json"))
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["last_result"]["updated"], 1)
        self.assertNotIn("secret", str(result))
        self.assertNotIn(M, str(result))

    def test_dashboard_safe_merge_and_conflict(self):
        path = self.tmp / "config.toml"
        raw = (
            'other = "keep"\n'
            + manage.settings(False).replace(
                "env = {", 'env = { JOPLIN_DENY_NOTEBOOKS = "' + D + '", '
            )
        ).encode()
        path.write_bytes(raw)
        with patch.object(manage, "CFG", path), redirect_stdout(StringIO()):
            self.assertRaises(ValueError, dashboard.save, raw, "all", 30, 0, True)
            self.assertEqual(path.read_bytes(), raw)
            dashboard.save(raw, A, 15, 180, True)
            new = path.read_bytes()
            entry = dashboard.installed(new)
            self.assertEqual(entry["args"][1], "--write")
            self.assertEqual(entry["env"][DENY], D)
            self.assertEqual(entry["env"]["JOPLIN_CONFIRM_SECONDS"], "180")
            self.assertIn(b"keep", new)
            self.assertRaises(ValueError, dashboard.save, raw, "0", 30, 90, False)
            self.assertEqual(path.read_bytes(), new)
            dashboard.save(new, "0", 30, 90, False)
            self.assertEqual(manage.read_settings()["args"][1], "--read-only")

    @unittest.skipUnless(os.name == "nt" or os.getenv("DISPLAY"), "requires a display")
    def test_dashboard_widgets(self):
        import tkinter as tk

        root = tk.Tk()
        try:
            panel = dashboard.Dashboard(root, manage.settings(False).encode(), probe=False)
            root.update()
            self.assertTrue(root.winfo_ismapped())
            self.assertEqual(len(panel.tabs.tabs()), 3)
            self.assertEqual(panel.mode.get(), "0")
            self.assertFalse(panel.write.get())
            for index in range(3):
                panel.tabs.select(index)
                root.update()
                frame = root.nametowidget(panel.tabs.select())
                self.assertTrue(frame.winfo_ismapped())
                self.assertGreater(frame.winfo_width(), 100)
                self.assertEqual(panel.tabs.index("current"), index)
            with (
                patch("tkinter.messagebox.askyesno", return_value=False),
                patch.object(dashboard, "save") as writer,
            ):
                panel.commit()
                writer.assert_not_called()
        finally:
            root.destroy()
