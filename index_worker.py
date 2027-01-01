"""Opt-in local index maintenance. Never invoke an AI model or write to Joplin."""

import os
import sqlite3
import threading
import time
from contextlib import closing

import joplin_core as j
import knowledge as k
from access import ids

MODE = "JOPLIN_AUTO_INDEX"
INTERVAL = "JOPLIN_INDEX_MINUTES"


def settings(env):
    raw = env.get(MODE, "0").strip().lower()
    minutes = int(env.get(INTERVAL, "30"))
    if not 1 <= minutes <= 1440:
        raise ValueError("刷新间隔应为 1 至 1440 分钟")
    if raw in ("0", "all"):
        return raw, frozenset(), minutes
    return "selected", ids(MODE, env), minutes


def folders(roots):
    books = j.list_notebooks()
    if not roots:
        return books
    selected = set(roots)
    if not selected.issubset({b["id"] for b in books}):
        raise ValueError("笔记本不存在或不可访问")
    children = {}
    for book in books:
        children.setdefault(book["parent_id"], []).append(book["id"])
    queue = list(selected)
    while queue:
        for child in children.get(queue.pop(), []):
            if child not in selected:
                selected.add(child)
                queue.append(child)
    return [b for b in books if b["id"] in selected]


class Worker:
    def __init__(self, env):
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.thread = None
        try:
            self.mode, self.roots, self.minutes = settings(env)
        except ValueError:
            self.mode, self.roots, self.minutes = "invalid", frozenset(), None
        self.status = dict(mode=self.mode, interval_minutes=self.minutes, state="inactive")

    def update(self, **values):
        with self.lock:
            self.status.update(values)

    def snapshot(self):
        with self.lock:
            return self.status.copy()

    def start(self):
        if self.mode in ("all", "selected") and self.thread is None:
            self.thread = threading.Thread(target=self.run, name="joplin-index", daemon=True)
            self.thread.start()

    def run(self):
        while not self.stop.is_set():
            self.cycle()
            delay = self.minutes * 60
            if self.snapshot()["state"] == "busy":
                delay = min(delay, 60)
            self.update(next_attempt=int(time.time()) + delay)
            if self.stop.wait(delay):
                break

    def cycle(self):
        if self.mode not in ("all", "selected"):
            return
        self.update(
            state="running",
            last_attempt=int(time.time()),
            error=None,
            progress=None,
            next_attempt=None,
        )
        try:
            # A separate SQLite lease coordinates MCP processes without locking search.
            k.DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(str(k.DB) + ".worker", timeout=0)) as lease:
                try:
                    lease.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc):
                        raise
                    self.update(state="busy")
                    return
                updated = removed = failed = scanned = 0
                books = folders(self.roots)
                self.update(
                    progress=dict(completed=0, total=len(books), updated=0, removed=0, failed=0)
                )
                for book in books:
                    fid = j.valid(book["id"])
                    while True:
                        if self.stop.is_set():
                            self.update(state="stopped")
                            return
                        # Full, unrestricted scans already enumerated the live tree once.
                        if self.roots:
                            if not any(b["id"] == fid for b in folders(self.roots)):
                                raise ValueError("目录已移出扫描范围")
                        elif j.POLICY.restricted:
                            j.require_folder(fid)
                        batch = k._sync_batch(fid, 5)
                        updated += batch["updated"]
                        removed += batch["removed"]
                        done = not batch["remaining"]
                        self.update(
                            progress=dict(
                                completed=scanned + int(done),
                                total=len(books),
                                updated=updated,
                                removed=removed,
                                failed=failed + batch["failed"],
                                remaining_in_folder=batch["remaining"],
                            )
                        )
                        if done:
                            failed += batch["failed"]
                            scanned += 1
                            break
                self.update(
                    state="partial" if failed else "ok",
                    last_result=dict(
                        finished=int(time.time()),
                        folders=scanned,
                        updated=updated,
                        removed=removed,
                        failed=failed,
                    ),
                )
        except Exception as exc:
            # Never expose message text, URLs, IDs, or notebook titles.
            self.update(state="error", error=type(exc).__name__)


worker = Worker(os.environ)
