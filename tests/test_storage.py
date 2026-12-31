"""Exercise filesystem behavior with temporary files and synthetic resources only."""

import io
import os
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import httpx

import joplin_core as j
import manage
import runtime_config as cfg
import server

A, B = "a" * 32, "b" * 32


class ConfigTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "测试 空格" / "config.toml"
        self.path.parent.mkdir()
        self.section = manage.settings(False, "eng", 41188)

    def test_first_install_and_repeat_are_identical(self):
        manage.update_config(self.path, self.section)
        self.assertEqual(self.path.read_text(encoding="utf8"), self.section)
        with patch("os.replace") as replace:
            manage.update_config(self.path, self.section)
            replace.assert_not_called()
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_switch_keeps_other_values_and_exact_original_backup(self):
        raw = b'\xef\xbb\xbf# comment\r\n[mcp_servers.other]\r\ncommand="demo"\r\n'
        self.path.write_bytes(raw)
        with redirect_stdout(io.StringIO()):
            manage.update_config(self.path, self.section)
        backups = list(self.path.parent.glob("config.toml.before-joplin-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), raw)
        parsed = manage.tomllib.loads(self.path.read_text(encoding="utf8"))
        self.assertEqual(parsed["mcp_servers"]["other"], {"command": "demo"})
        self.assertEqual(parsed["mcp_servers"]["joplin"]["args"][-1], "--read-only")

    def test_invalid_config_untouched(self):
        self.path.write_bytes(b"[broken\n")
        self.assertRaises(ValueError, manage.update_config, self.path, self.section)
        self.assertEqual(self.path.read_bytes(), b"[broken\n")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_concurrent_change_survives(self):
        def changed(raw, section):
            self.path.write_bytes(b"new = true\n")
            return section

        with patch.object(manage, "merge", side_effect=changed):
            self.assertRaises(ValueError, manage.update_config, self.path, self.section)
        self.assertEqual(self.path.read_bytes(), b"new = true\n")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_data_path_must_be_absolute(self):
        with patch.dict(os.environ, {"JOPLIN_DATA_DIR": "relative"}):
            self.assertRaises(ValueError, cfg.local_data_dir)
        with patch.dict(os.environ, {"JOPLIN_DATA_DIR": str(self.path.parent)}):
            self.assertEqual(cfg.local_data_dir(), self.path.parent)

    def test_legacy_backup_is_visible_and_deduplicated(self):
        pid = A + "-" + "c" * 24
        project = self.path.parent / "joplin_mcp" / "JoplinHome"
        root = self.path.parent / "private"
        with patch.object(j, "PROJECT", project), patch.object(j, "ROOT", root):
            self.assertEqual(
                j.backup_dirs(), [root / "backups", project / "backups", project.parent / "backups"]
            )
            for folder in reversed(j.backup_dirs()):
                folder.mkdir(parents=True)
                (folder / (pid + ".json")).write_text("{}", encoding="utf8")
                self.assertEqual([x["backup_id"] for x in j.list_backups(A)], [pid])


class ResourceTests(unittest.TestCase):
    def test_video_temp_files_removed_after_success_and_failure(self):
        data = b"synthetic"
        item = dict(id=B, title="clip.mp4", mime="video/mp4", size=len(data))
        paths = []

        def probe(src):
            path = Path(src[-1])
            paths.append(path)
            self.assertEqual(path.read_bytes(), data)
            return {"duration_seconds": 2.0, "streams": []}

        for function, args in (
            (j.get_video_info, ()),
            (j.get_video_frame, (1.0,)),
            (j.extract_frames, ()),
        ):
            with (
                self.subTest(tool=function.__name__),
                patch.object(j, "list_resources", return_value={"items": [item]}),
                patch.object(j, "TOKEN", "synthetic"),
                patch.object(
                    j, "stream", return_value=nullcontext(httpx.Response(200, content=data))
                ),
                patch.object(j, "probe", side_effect=probe) as inspect,
                patch.object(j, "frame", return_value=b"synthetic"),
            ):
                function(A, B, *args)
                self.assertFalse(paths[-1].parent.exists())

                def fail(src):
                    probe(src)
                    raise RuntimeError("decoder stopped")

                inspect.side_effect = fail
                with self.assertRaises(RuntimeError):
                    function(A, B, *args)
                self.assertFalse(paths[-1].parent.exists())
        self.assertEqual(len(paths), 6)

    def test_incomplete_files_are_rejected_and_partial_export_removed(self):
        prefix = b"\x89PNG\r\n\x1a\n"
        for mime, title, function in (
            ("image/png", "demo.png", j.read_image),
            ("video/mp4", "demo.mp4", j.get_video_info),
            ("text/plain", "demo.txt", server.read_document),
            ("text/plain", "demo.txt", j.export_resource),
        ):
            item = dict(id=B, title=title, mime=mime, size=len(prefix) + 1)
            with (
                self.subTest(title=title, function=function.__name__),
                tempfile.TemporaryDirectory() as tmp,
                patch.object(j, "ROOT", Path(tmp)),
                patch.object(j, "list_resources", return_value={"items": [item]}),
                patch.object(j, "TOKEN", "synthetic"),
                patch.object(
                    j, "stream", return_value=nullcontext(httpx.Response(200, content=prefix))
                ),
                patch.object(j, "run_media") as media,
            ):
                self.assertRaises(ValueError, function, A, B)
                media.assert_not_called()
                self.assertFalse(any(p.is_file() for p in Path(tmp).rglob("*")))

    def test_folder_pagination_paths_and_disconnected_parent(self):
        pages = [
            {"items": [{"id": A, "parent_id": B, "title": "Leaf"}], "has_more": True},
            {
                "items": [
                    {"id": B, "parent_id": "", "title": "Book"},
                    {"id": "c" * 32, "parent_id": "d" * 32, "title": "Orphan"},
                ]
            },
        ]
        with patch.object(j, "api", side_effect=pages) as api:
            mapping = {row["id"]: row["path"] for row in j.list_notebooks()}
            self.assertEqual(mapping[A], "Book / Leaf")
            self.assertEqual(mapping["c" * 32], "[上级未知] / Orphan")
            self.assertEqual([x.kwargs["page"] for x in api.call_args_list], [1, 2])
