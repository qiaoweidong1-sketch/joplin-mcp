"""Short-lived, process-local read caches and Markdown navigation."""

import re
import secrets
import threading
import time
from collections import OrderedDict

import joplin_core as j


class Cache:
    def __init__(self, budget, ttl=90):
        self.entries = OrderedDict()
        self.budget = budget
        self.ttl = ttl
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            entry = self.entries.get(key)
            if entry and entry[0] > time.monotonic():
                self.entries.move_to_end(key)
                return entry[1]
            self.entries.pop(key, None)

    def put(self, key, value, size):
        if size > self.budget:
            return False
        with self.lock:
            now = time.monotonic()
            for old in [k for k, v in self.entries.items() if v[0] <= now]:
                del self.entries[old]
            self.entries[key] = (now + self.ttl, value, size)
            self.entries.move_to_end(key)
            while len(self.entries) > 32 or sum(x[2] for x in self.entries.values()) > self.budget:
                self.entries.popitem(last=False)
        return True


pages = Cache(100000)
bodies = Cache(4000000, 60)


def document(key, expected=None):
    """Only reuse a versioned continuation after checking live metadata."""
    key = j.valid(key)
    cache_key = (key, expected)
    previous = bodies.get(cache_key) if expected is not None and not j.POLICY.restricted else None
    if previous:
        meta = j.api("/notes/" + key, fields=j.META)
        if all(meta[field] == previous[field] for field in j.META.split(",")):
            return previous.copy()
    doc = j.note(key)
    if j.valid(doc["id"]) != key or (expected is not None and doc["updated_time"] != expected):
        raise ValueError("笔记版本已变化，请重新读取")
    if not j.POLICY.restricted and len(doc.get("body") or "") > 3000:
        bodies.put((key, doc["updated_time"]), doc.copy(), len(doc["body"]))
    return doc.copy()


def paginate(scope, rows, page, size, cursor):
    start = (page - 1) * size
    token = ""
    if cursor:
        token, sep, pos = cursor.partition(".")
        snapshot = pages.get(token)
        if not snapshot or snapshot[0] != scope or not sep or not pos.isdecimal() or len(pos) > 7:
            raise ValueError("游标已过期或范围不匹配，请从第一页开始")
        rows = snapshot[1]
        start = int(pos)
        if start >= len(rows):
            raise ValueError("游标超出范围")
    more = start + size < len(rows)
    batch = [x.copy() for x in rows[start : start + size]]
    if cursor and j.POLICY.restricted:
        import index_worker

        allowed = {b["id"]: b["path"] for b in index_worker.folders({scope[0]})}
        for item in batch:
            if allowed.get(item["parent_id"]) != item["path"]:
                raise ValueError("目录已变化，请重新查询")
            meta = j.api("/notes/" + item["id"], fields=j.META)
            if any(item[k] != meta[k] for k in j.META.split(",")):
                raise ValueError("笔记已变化，请重新查询")
    if more and not token:
        key = secrets.token_urlsafe(18)
        if pages.put(key, (scope, rows), len(rows)):
            token = key
    return dict(
        items=batch,
        total=len(rows),
        has_more=more,
        next_cursor=f"{token}.{start + size}" if more and token else None,
    )


def headings(body):
    """ATX headings outside fenced blocks. Character ranges include nested sections."""
    entries = []
    stack = []
    offset = 0
    fence = None
    for number, line in enumerate(body.splitlines(keepends=True), 1):
        text = line.rstrip("\r\n")
        start = offset
        offset += len(line)
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + ",}[ \t]*", text):
                fence = None
            continue
        marker = re.match(r" {0,3}(`{3,}|~{3,})", text)
        if marker:
            fence = marker[1]
            continue
        match = re.match(r" {0,3}(#{1,6})(?:[ \t]+(.*)|$)", text)
        if not match:
            continue
        level = len(match[1])
        while stack and stack[-1]["level"] >= level:
            stack.pop()["end"] = start
        title = re.sub(r"[ \t]+#+[ \t]*$", "", match[2] or "").strip()
        item = dict(line=number, title=title[:240], level=level, start=start, end=len(body))
        entries.append(item)
        stack.append(item)
    return entries
