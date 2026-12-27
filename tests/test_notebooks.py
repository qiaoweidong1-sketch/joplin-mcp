"""No personal data. Emulate the Web Clipper with a mutable synthetic forest."""

import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import joplin_core as j
import manage
import notebook_changes as n
from access import ALLOW, DENY, Policy

A, B, C, D, E, F = [x * 32 for x in "abcdef"]


def book(fid, name, parent=""):
    return dict(
        id=fid,
        title=name,
        parent_id=parent,
        updated_time=5,
        deleted_time=0,
        is_shared=0,
        share_id="",
        encryption_applied=0,
    )


def req(fid, **kw):
    return dict(notebook_id=fid, **kw)


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.books = {
            x["id"]: x
            for x in [
                book(A, "工作"),
                book(B, "芯片", A),
                book(C, "缓存", B),
                book(D, "收件箱"),
                book(E, "生活"),
            ]
        }
        self.writes = []
        self.before_put = None
        self.after_put = None
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "测试 目录"
        for p in (
            patch.object(n, "_plans", {}),
            patch.object(j, "ROOT", self.root),
            patch.object(j, "POLICY", Policy.load({})),
            patch.object(j, "WRITE", True),
            patch.object(j, "api", side_effect=self.api),
            patch.object(j, "confirm", return_value=True),
            patch.object(
                httpx.HTTPTransport, "handle_request", side_effect=AssertionError("offline")
            ),
        ):
            p.start()
            self.addCleanup(p.stop)

    def api(self, path, method="GET", payload=None, **params):
        if method == "GET":
            self.assertEqual(path, "/folders")
            fields = params["fields"].split(",")
            return {"items": [{k: row[k] for k in fields} for row in self.books.values()]}
        self.assertEqual(method, "PUT")
        fid = path.split("/")[-1]
        self.assertEqual(path, "/folders/" + fid)
        self.assertTrue(payload and payload.keys() <= {"title", "parent_id"})
        self.assertTrue(any((self.root / "notebook_backups").glob("*.json")))
        self.writes.append((fid, payload))
        if self.before_put:
            self.before_put(fid)
        self.books[fid].update(payload)
        self.books[fid]["updated_time"] += 1
        list(n._lineage(self.books, fid))
        self.assertFalse(n._occupied(self.books, fid, self.books[fid]))
        if self.after_put:
            self.after_put(fid)
        return self.books[fid].copy()

    def apply(self, *changes):
        return n.submit(n.preview_notebook_changes(list(changes))["plan_id"])

    def state(self):
        return {k: (v["title"], v["parent_id"]) for k, v in self.books.items()}

    def restore(self, backup_id):
        return n.submit(n.preview_notebook_rollback(backup_id)["plan_id"])

    def test_readonly_preview_does_not_write_or_store_backups(self):
        j.WRITE = False
        plan = n.preview_notebook_changes([req(B, title="GPU", parent_id=D)])
        self.assertFalse(plan["write_enabled"])
        self.assertEqual(plan["changes"][0]["before"], "工作 / 芯片")
        self.assertEqual(plan["changes"][0]["after"], "收件箱 / GPU")
        self.assertEqual(plan["descendants"][0]["after"], "收件箱 / GPU / 缓存")
        self.assertRaises(ValueError, n.submit, plan["plan_id"])
        self.assertFalse(self.root.exists())
        self.assertFalse(self.writes)
        j.confirm.assert_not_called()

    def test_roundtrip_restart_preserves_other_changes(self):
        old = self.state()
        out = self.apply(req(B, title="验证", parent_id=D), req(C, parent_id=""))
        self.assertTrue(out["saved"])
        self.assertEqual(
            self.writes, [(B, dict(title="验证", parent_id=D)), (C, {"parent_id": ""})]
        )
        n._plans.clear()
        self.books[E]["title"] = "家庭"
        old[E] = ("家庭", "")
        rec = n.list_notebook_backups()[0]
        self.assertEqual(rec["backup_id"], out["backup_id"])
        self.assertEqual(rec["completed_steps"], 2)
        undo = self.restore(out["backup_id"])
        self.assertTrue(undo["saved"])
        self.assertEqual(self.state(), old)
        self.assertEqual(undo["rollback_of"], out["backup_id"])
        self.assertEqual(len(n.list_notebook_backups()), 2)
        self.assertRaises(ValueError, n.preview_notebook_rollback, out["backup_id"])
        self.assertTrue(self.restore(undo["backup_id"])["saved"])
        self.assertEqual(self.books[B]["title"], "验证")

    def test_rename_then_move_to_root_only_touches_changed_field(self):
        self.apply(req(B, title="GPU", expected_updated_time=5))
        self.apply(req(B, parent_id=""))
        self.assertEqual(self.writes, [(B, {"title": "GPU"}), (B, {"parent_id": ""})])

    def test_reverse_parent_child_with_unsafe_input_order(self):
        initial = self.state()
        out = self.apply(req(A, parent_id=B), req(B, parent_id=""))
        self.assertEqual(out["completed"], [B, A])
        self.assertTrue(self.restore(out["backup_id"])["saved"])
        self.assertEqual(self.state(), initial)

    def test_three_name_cycle_and_rollback(self):
        old = self.state()
        plan = n.preview_notebook_changes(
            [req(A, title="收件箱"), req(D, title="生活"), req(E, title="工作")]
        )
        self.assertTrue(plan["steps"][0]["temporary"])
        out = n.submit(plan["plan_id"])
        self.assertEqual(out["changed"], 3)
        self.assertEqual(len(self.writes), 4)
        self.assertIn(self.writes[0][1]["title"], j.confirm.call_args.args[1])
        self.assertRaises(ValueError, n.submit, plan["plan_id"])
        self.assertTrue(self.restore(out["backup_id"])["saved"])
        self.assertEqual(self.state(), old)

    def test_reject_invalid_and_ambiguous_requests(self):
        for changes in (
            [],
            [req(A, title=" ")],
            [req(B, title="xyz\nbad")],
            [req(A, parent_id=A)],
            [req(A, parent_id=C)],
            [req(A, parent_id=D), req(D, parent_id=A)],
            [req(A, title="生活")],
            [req(A, title="A"), req(D, title="ａ")],
            [req(A, title="工作")],
            [req(B, parent_id=F)],
            [req(F, title="bad")],
            [req(A, title="a"), req(A.upper(), title="b")],
            [req(A, title="a", expected_updated_time=1)],
            [req(B, body="forbidden")],
            [req(A, title="a")] * 51,
            [req("x", title="a")],
            [req(A, parent_id=" ")],
        ):
            with self.subTest(changes=changes):
                self.assertRaises(ValueError, n.preview_notebook_changes, changes)
        self.assertFalse(self.writes)
        self.assertFalse(n._plans)

    def test_scoped_access_fails_closed_for_hidden_ancestors_and_descendants(self):
        j.POLICY = Policy.load({ALLOW: A, DENY: C})
        self.assertRaises(ValueError, n.preview_notebook_changes, [req(B, title="new")])
        self.assertRaises(ValueError, n.preview_notebook_changes, [req(C, title="new")])
        j.POLICY = Policy.load({ALLOW: B})
        self.assertRaises(ValueError, n.preview_notebook_changes, [req(B, title="new")])
        self.assertRaises(ValueError, n.preview_notebook_changes, [req(C, parent_id="")])
        self.assertRaises(ValueError, n.preview_notebook_changes, [req(C, parent_id=D)])
        plan = n.preview_notebook_changes([req(C, title="new")])
        self.assertNotIn("工作", str(plan))
        self.assertNotIn(A, str(plan))
        self.assertTrue(n.submit(plan["plan_id"])["saved"])

    def test_protected_ancestor_and_descendant(self):
        for fid, k, v in [
            (A, "is_shared", 1),
            (D, "share_id", "shared"),
            (C, "deleted_time", 50),
            (B, "encryption_applied", 1),
        ]:
            with patch.dict(self.books[fid], {k: v}):
                self.assertRaises(ValueError, n.preview_notebook_changes, [req(B, parent_id=D)])
        self.assertFalse(self.writes)

    def test_cancel_lock_and_expiration(self):
        with patch.object(n.time, "monotonic", return_value=1):
            plan = n.preview_notebook_changes([req(A, title="new")])

            def reject(*args):
                self.assertRaises(ValueError, n.submit, plan["plan_id"])
                return False

            j.confirm.side_effect = reject
            self.assertTrue(n.submit(plan["plan_id"])["cancelled"])
        with patch.object(n.time, "monotonic", return_value=1801):
            self.assertRaises(ValueError, n.submit, plan["plan_id"])
        self.assertFalse(self.writes)
        self.assertFalse(self.root.exists())

    def test_changed_before_or_during_confirmation(self):
        plan = n.preview_notebook_changes([req(B, parent_id=D)])
        self.books[A]["title"] = "New"
        self.assertRaises(ValueError, n.submit, plan["plan_id"])
        j.confirm.assert_not_called()

        def drift(*args):
            self.books[F] = book(F, "new", C)
            return True

        j.confirm.side_effect = drift
        self.assertRaises(ValueError, self.apply, req(B, parent_id=D))
        self.assertFalse(self.writes)

    def test_rollback_rechecks_subtree_and_prevents_stale_changes(self):
        bid = self.apply(req(B, parent_id=D))["backup_id"]
        for fid in (A, B, C, D):
            with patch.dict(self.books[fid], updated_time=100):
                self.assertRaises(ValueError, n.preview_notebook_rollback, bid)
        with patch.dict(self.books, {F: book(F, "changed", B)}):
            self.assertRaises(ValueError, n.preview_notebook_rollback, bid)
        plan = n.preview_notebook_rollback(bid)
        self.books[B]["title"] = "手动"
        self.assertRaises(ValueError, n.submit, plan["plan_id"])
        self.assertEqual(len(self.writes), 1)

    def test_backup_scope_and_malformed_inputs(self):
        bid = self.apply(req(B, title="new"))["backup_id"]
        for change in (
            patch.object(j, "PORT", 1),
            patch.object(j, "POLICY", Policy.load({DENY: A})),
        ):
            with change:
                self.assertEqual(n.list_notebook_backups(), [])
                self.assertRaises(ValueError, n.preview_notebook_rollback, bid)
        for bad in ("../" + bid, "x" * 32, "123"):
            self.assertRaises(ValueError, n.preview_notebook_rollback, bad)
        file = self.root / "notebook_backups" / (bid + ".json")
        rec = json.loads(file.read_text(encoding="utf8"))
        for bad in ({}, None, dict(rec, scope="bad"), dict(rec, completed=[F])):
            file.write_text(json.dumps(bad), encoding="utf8")
            self.assertFalse(n.list_notebook_backups())
            self.assertRaises(ValueError, n.preview_notebook_rollback, bid)

    def test_failure_stops_and_verified_prefix_can_be_undone(self):
        old = self.state()

        def fail(fid):
            if fid == D:
                raise RuntimeError("do not echo this")

        self.before_put = fail
        out = self.apply(req(B, title="New"), req(D, title="New"), req(E, title="Other"))
        self.assertFalse(out["saved"])
        self.assertNotIn("do not echo", str(out))
        self.assertEqual(out["check_manually"], D)
        self.assertEqual(out["completed"], [B])
        self.assertEqual(out["not_attempted"], [E])
        self.assertEqual(n.list_notebook_backups()[0]["status"], "stopped")
        self.assertTrue(self.restore(out["backup_id"])["saved"])
        self.assertEqual(self.state(), old)

    def test_lost_reply_after_write_never_retried(self):
        def lost(_):
            raise TimeoutError()

        self.after_put = lost
        out = self.apply(req(B, title="New"), req(C, title="Other"))
        self.assertFalse(out["saved"])
        self.assertEqual(out["completed"], [B])
        self.assertEqual(len(self.writes), 1)
        self.after_put = None
        self.assertTrue(self.restore(out["backup_id"])["saved"])
        self.assertEqual(self.books[B]["title"], "芯片")

    def test_bad_readback_does_not_overwrite_external_edit(self):
        def drift(fid):
            self.books[fid]["title"] = "手动更新"

        self.after_put = drift
        out = self.apply(req(B, title="New"), req(C, title="Other"))
        self.assertFalse(out["saved"])
        self.assertTrue(n.list_notebook_backups()[0]["uncertain"])
        self.assertRaises(ValueError, n.preview_notebook_rollback, out["backup_id"])
        self.assertEqual(len(self.writes), 1)

    def test_disk_problem_before_put(self):
        with patch.object(n, "_save", side_effect=OSError("disk")):
            out = self.apply(req(B, title="temp"))
        self.assertFalse(out["saved"])
        self.assertFalse(out["journal_updated"])
        self.assertFalse(self.writes)

    def test_nested_and_paginated(self):
        child = book(C, "子")
        del child["parent_id"]
        pages = [
            dict(items=[dict(book(A, "父"), children=[child])], has_more=True),
            dict(items=[book(B, "顶")]),
        ]
        with patch.object(j, "api", side_effect=pages):
            p = n.preview_notebook_changes([req(C, parent_id=B)])
            self.assertEqual(p["changes"][0]["before"], "父 / 子")
            self.assertEqual(p["changes"][0]["after"], "顶 / 子")
        with patch.object(j, "api", return_value=[book(A, "甲"), book(A, "乙")]):
            self.assertRaises(ValueError, n.preview_notebook_changes, [req(A, title="new")])

    def test_every_three_root_name_permutation(self):
        for names in itertools.permutations(["工作", "收件箱", "生活"]):
            before = self.state()
            changes = [
                req(fid, title=title)
                for fid, title in zip((A, D, E), names)
                if title != self.books[fid]["title"]
            ]
            if changes:
                out = self.apply(*changes)
                self.assertTrue(out["saved"])
                self.assertTrue(self.restore(out["backup_id"])["saved"])
                self.assertEqual(before, self.state())

    def test_plan_is_not_mutable_via_preview_response(self):
        plan = n.preview_notebook_changes([req(A, title="safe")])
        plan["steps"][0]["set"]["title"] = "changed"
        self.assertTrue(n.submit(plan["plan_id"])["saved"])
        self.assertEqual(self.books[A]["title"], "safe")

    def test_changed_backup_never_offered_for_restore(self):
        bid = self.apply(req(B, title="test"))["backup_id"]
        file = self.root / "notebook_backups" / (bid + ".json")
        rec = json.loads(file.read_text(encoding="utf8"))
        rec["before"][B]["title"] = "corrupted"
        file.write_text(json.dumps(rec), encoding="utf8")
        self.assertRaises(ValueError, n.preview_notebook_rollback, bid)
        self.assertFalse(n.list_notebook_backups())

    def test_upgrade_permissions(self):
        self.assertTrue(manage.inherited_write_mode({"args": ["server.py", "--write"]}))
        for config in [
            {},
            {"args": ["server.py", "--read-only"]},
            {"args": ["other.py", "--write"]},
            {"args": ["server.py", "--write"], "enabled": False},
            {"env": {"JOPLIN_ENABLE_WRITE": "1"}},
        ]:
            self.assertFalse(manage.inherited_write_mode(config))
        with patch.object(manage, "install") as setup:
            manage.main(["upgrade"])
            setup.assert_called_once_with(None)
