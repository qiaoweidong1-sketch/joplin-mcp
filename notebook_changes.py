"""Plan and journal notebook metadata updates without opening any notes."""

import hashlib
import json
import os
import re
import secrets
import tempfile
import time
import unicodedata
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

import joplin_core as j
from joplin_core import mcp

MAX_CHANGES = 50
TTL = 1800
FIELDS = ("updated_time", "deleted_time", "is_shared", "share_id", "encryption_applied")
EDITABLE = ("title", "parent_id")
ID = r"^[a-fA-F0-9]{32}$"


class NotebookChange(BaseModel):
    """One existing notebook. Omit a field to keep it. Only an empty parent means root."""

    model_config = ConfigDict(extra="forbid", strict=True)
    notebook_id: str = Field(pattern=ID)
    title: str | None = Field(None, description="新名称，省略则不改名")
    parent_id: str | None = Field(None, description="新父笔记本 ID，空串移至顶层，省略则原地保留")
    expected_updated_time: int | None = Field(None, ge=0)


@dataclass(frozen=True)
class Plan:
    expires: float
    baseline: str
    changes: dict
    steps: list
    diff: str
    rollback_of: str | None


_plans: dict[str, Plan] = {}


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _scope():
    return _digest([j.PORT, sorted(j.POLICY.allow), sorted(j.POLICY.deny)])


def _tree():
    nodes = j.folder_tree(FIELDS)
    for row in nodes.values():
        if not isinstance(row["title"], str) or type(row["updated_time"]) is not int:
            raise ValueError("目录元数据不完整，请先同步或检查 Joplin 版本")
    return nodes


def _lineage(nodes, fid):
    seen = set()
    while fid:
        if fid in seen or fid not in nodes:
            raise ValueError("目录存在循环或缺少父级，不能将笔记本移入自身或子目录")
        seen.add(fid)
        yield fid
        fid = nodes[fid]["parent_id"]


def _subtree(nodes, ids):
    children = defaultdict(list)
    for fid, row in nodes.items():
        children[row["parent_id"]].append(fid)
    todo = list(ids)
    found = set()
    while todo:
        fid = todo.pop()
        if fid not in found:
            found.add(fid)
            todo.extend(children[fid])
    return found


def _guard(nodes, changes):
    """Bind the affected subtrees and both parent chains, ignoring unrelated edits."""
    ids = _subtree(nodes, changes)
    for fid, target in changes.items():
        ids.update(_lineage(nodes, fid))
        ids.update(_lineage(nodes, target["parent_id"]))
    return _digest([_scope(), {fid: nodes[fid] for fid in ids}])


def _protected(row):
    return any(row.get(k) not in (None, "", 0, "0") for k in FIELDS[1:])


def _check_scope(nodes, targets):
    visible = j.POLICY.visible(nodes)
    affected = _subtree(nodes, targets)
    if not affected.issubset(visible):
        raise ValueError("笔记本或其子目录不存在或不在允许范围内")
    involved = set(affected)
    for fid, dest in targets.items():
        parent = nodes[fid]["parent_id"]
        other = dest["parent_id"]
        if any(x and x not in visible for x in (parent, other)):
            raise ValueError("原父级或目标不存在或不在允许范围内")
        if j.POLICY.restricted and parent != other and not (parent and other):
            raise ValueError("限定范围内不能移入或移出顶级")
        involved.update(_lineage(nodes, fid))
        involved.update(_lineage(nodes, other))
    if any(_protected(nodes[fid]) for fid in involved):
        raise ValueError("涉及共享、回收站或尚未解密的目录，已停止")
    return visible


def _state(row):
    return {k: row[k] for k in EDITABLE}


def _key(row):
    return row["parent_id"], unicodedata.normalize("NFKC", row["title"].strip()).casefold()


def _occupied(nodes, fid, dest):
    key = _key(dest)
    return [i for i, row in nodes.items() if i != fid and _key(row) == key]


def _targets(nodes, changes):
    if not 1 <= len(changes) <= MAX_CHANGES:
        raise ValueError(f"每批需指定 1~{MAX_CHANGES} 个笔记本")
    targets = {}
    visible = j.POLICY.visible(nodes)
    for raw in changes:
        change = NotebookChange.model_validate(raw)
        fid = j.valid(change.notebook_id)
        if fid not in visible:
            raise ValueError("笔记本不存在或不在允许范围内")
        if fid in targets:
            raise ValueError("同一笔记本只能出现一次，请将改名和移动合成一项")
        row = nodes[fid]
        if change.expected_updated_time not in (None, row["updated_time"]):
            raise ValueError("笔记本已变化，请重新查看目录")
        target = _state(row)
        if change.title is not None:
            target["title"] = change.title.strip()
        if change.parent_id is not None:
            target["parent_id"] = j.valid(change.parent_id) if change.parent_id else ""
        if _state(row) == target:
            raise ValueError("存在没有变更的笔记本，请移除该项")
        for title in (row["title"], target["title"]):
            if not title.strip() or not title.isprintable() or len(title) > 255:
                raise ValueError("名称需为 1~255 个可显示字符")
        if row["title"] != row["title"].strip():
            raise ValueError("原名含首尾空格，无法安全恢复，请先在 Joplin 中核对")
        targets[fid] = target
    return targets


def _schedule(nodes, targets):
    """Resolve moves before parents where necessary. Break name swaps explicitly."""
    work = nodes.copy()
    waiting = dict(targets)
    steps = []
    temporary = set()
    while waiting:
        blocker = None
        for fid, target in waiting.items():
            if fid in _lineage(work, target["parent_id"]):
                continue
            busy = _occupied(work, fid, target)
            if not busy:
                break
            blocker = busy[0]
        else:
            # A valid final tree always has a cycle-free next move. Its name may be
            # reserved by another pending move. Rename only that pending notebook.
            if blocker not in waiting or blocker in temporary:
                raise ValueError("无法生成安全的执行顺序，请分批预览")
            fid = blocker
            temporary.add(fid)
            target = _state(work[fid])
            target["title"] = "Joplin-MCP-" + secrets.token_hex(8)
            if _occupied(work, fid, target) or any(
                _key(t) == _key(target) for t in targets.values()
            ):
                raise ValueError("临时名称冲突，请重新预览")
        patch = {key: value for key, value in target.items() if value != work[fid][key]}
        work[fid] = dict(work[fid], **patch)
        if target == waiting[fid]:
            del waiting[fid]
        steps.append({"notebook_id": fid, "set": patch, "temporary": fid in waiting})
    return steps


def _path(nodes, fid):
    return " / ".join(reversed([nodes[i]["title"] for i in _lineage(nodes, fid)]))


def _preview(nodes, changes, rollback_of=None):
    targets = _targets(nodes, changes)
    before = _check_scope(nodes, targets)
    final = nodes.copy()
    for fid, target in targets.items():
        final[fid] = dict(nodes[fid], **target)
    after = _check_scope(final, targets)
    for fid in targets:
        if _occupied(final, fid, final[fid]) or _occupied(nodes, fid, nodes[fid]):
            raise ValueError("同级笔记本名称冲突，请检查原目录及目标目录")
    steps = _schedule(nodes, targets)
    direct = []
    indirect = []
    for fid in sorted(_subtree(nodes, targets)):
        a, b = _path(before, fid), _path(after, fid)
        entry = dict(notebook_id=fid, before=a, after=b)
        if fid in targets:
            entry.update(
                old_parent_id=nodes[fid]["parent_id"], new_parent_id=final[fid]["parent_id"]
            )
            direct.append(entry)
        elif a != b:
            indirect.append(entry)
    lines = [
        "回滚批次 " + rollback_of if rollback_of else "批量整理笔记本",
        f"直接修改 {len(direct)} 个，路径随上级变化 {len(indirect)} 个。笔记随目录移动，正文不变。",
    ]
    for entry in direct + indirect:
        label = "修改" if "old_parent_id" in entry else "随上级变化"
        lines.append(f"\n[{label}] {entry['notebook_id']}\n  {entry['before']}\n→ {entry['after']}")
    lines.append("\n写入顺序（可能被同步至其他设备）")
    for pos, step in enumerate(steps, 1):
        tag = "临时改名" if step["temporary"] else "设置"
        lines.append(
            f"{pos}. {step['notebook_id']} {tag} {json.dumps(step['set'], ensure_ascii=False)}"
        )
    diff = "\n".join(lines)
    pid = secrets.token_hex(16)
    now = time.monotonic()
    plan = Plan(now + TTL, _digest([_scope(), nodes]), targets, steps, diff, rollback_of)
    with j._PLAN_LOCK:
        for key in [key for key, p in _plans.items() if p.expires <= now]:
            del _plans[key]
        if len(_plans) >= 60:
            del _plans[next(iter(_plans))]
        _plans[pid] = plan
    return dict(
        plan_id=pid,
        expires_seconds=TTL,
        write_enabled=j.WRITE,
        rollback_of=rollback_of,
        changes=direct,
        affected_descendants=len(indirect),
        descendants=indirect[:50],
        truncated=len(indirect) > 50,
        steps=deepcopy(steps),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
def preview_notebook_changes(changes: list[NotebookChange]) -> dict[str, object]:
    """只预览笔记本重命名、移动或批量重组。每批 1~50 项，每个 notebook_id 只能出现一次。
    title 为新名，parent_id 为目标父级 ID，空串移到根，省略保留。返回新旧路径及执行顺序。
    先展示方案，用户同意后用 apply_notebook_changes 提交 plan_id。"""
    return _preview(_tree(), changes)


def _directory():
    folder = j.ROOT / "notebook_backups"
    if folder.is_symlink():
        raise ValueError("不使用符号链接目录保存回滚记录")
    return folder


def _save(record):
    """Persist the next intent before PUT and its verified state before continuing."""
    folder = _directory()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / (record["backup_id"] + ".json")
    file = tempfile.NamedTemporaryFile(dir=folder, delete=False, mode="w", encoding="utf8")
    try:
        with file:
            json.dump(
                dict(record, checksum=_digest(record)), file, ensure_ascii=False, allow_nan=False
            )
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name, path)
    finally:
        Path(file.name).unlink(missing_ok=True)


def _load(backup_id, visible):
    if not re.fullmatch("[0-9a-f]{32}", backup_id):
        raise ValueError("无效的目录备份编号")
    path = _directory() / (backup_id + ".json")
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError
        rec = json.loads(path.read_text(encoding="utf8"))
        if not isinstance(rec, dict) or rec.pop("checksum", None) != _digest(rec):
            raise ValueError
        if rec["format"] != 1 or rec["backup_id"] != backup_id or rec["scope"] != _scope():
            raise ValueError
        if not 1 <= len(rec["before"]) <= MAX_CHANGES:
            raise ValueError
        for fid, attrs in rec["before"].items():
            if fid not in visible or (attrs["parent_id"] and attrs["parent_id"] not in visible):
                raise ValueError
        if not isinstance(rec["completed"], list) or not set(rec["completed"]).issubset(
            rec["before"]
        ):
            raise ValueError
        if rec.get("rollback_of") is not None and not re.fullmatch(
            "[0-9a-f]{32}", rec["rollback_of"]
        ):
            raise ValueError
        if type(rec["created"]) is not int or not isinstance(rec["guard"], str):
            raise ValueError
        if rec["status"] not in ("writing", "complete", "stopped"):
            raise ValueError
        return rec
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError):
        raise ValueError("目录备份不可用，或已不在当前权限范围内") from None


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
)
def list_notebook_backups(limit: int = 20, offset: int = 0) -> list[dict[str, object]]:
    """列出当前范围的本机笔记本重组记录，新到旧。completed_steps 含临时改名。回滚前必须重新预览。"""
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("limit 取 1~100，offset 不得为负")
    visible = j.POLICY.visible(_tree())
    rows = []
    for path in _directory().glob("*.json"):
        try:
            rec = _load(path.stem, visible)
        except ValueError:
            continue
        rows.append(
            dict(
                backup_id=path.stem,
                created=rec["created"],
                status=rec["status"],
                notebook_ids=list(rec["before"]),
                rollback_of=rec.get("rollback_of"),
                completed_steps=len(rec["completed"]),
                uncertain=bool(rec.get("pending")),
            )
        )
    return sorted(rows, key=lambda x: x["created"], reverse=True)[offset : offset + limit]


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )
)
def preview_notebook_rollback(backup_id: str) -> dict[str, object]:
    """预览撤销一次笔记本重组，核对目录状态和权限。不会写入。用 apply_notebook_changes 提交新 plan_id。"""
    nodes = _tree()
    rec = _load(backup_id, j.POLICY.visible(nodes))
    original = rec["before"]
    if _guard(nodes, original) != rec["guard"]:
        # A crash or lost reply can occur after PUT and before the read-back was journaled.
        # Never assume a matching title alone proves that an unverified write was ours.
        raise ValueError("目录、版本或未核实的写入有变化，不能自动回滚。请核对实际目录")
    changes = [
        {"notebook_id": fid, **attrs}
        for fid, attrs in original.items()
        if fid in rec["completed"] and _state(nodes[fid]) != attrs
    ]
    if not changes:
        raise ValueError("没有需要恢复的已核实变更")
    return _preview(nodes, changes, backup_id)


def _validate(pid, plan):
    nodes = _tree()
    with j._PLAN_LOCK:
        if _plans.get(pid) is not plan or time.monotonic() >= plan.expires:
            raise ValueError("预览已过期或已提交，请重新预览")
    if _digest([_scope(), nodes]) != plan.baseline:
        raise ValueError("目录或权限已变化，请重新预览")
    return nodes


def _run(plan, expected):
    backup_id = secrets.token_hex(16)
    original = {fid: _state(expected[fid]) for fid in plan.changes}
    rec = dict(
        format=1,
        backup_id=backup_id,
        scope=_scope(),
        created=time.time_ns() // 1_000_000,
        rollback_of=plan.rollback_of,
        before=original,
        after={},
        guard=_guard(expected, original),
        status="writing",
        completed=[],
        pending=None,
    )
    for i, step in enumerate(plan.steps):
        fid = step["notebook_id"]
        try:
            if _tree() != expected:
                raise ValueError("目录已变化")
            rec["pending"] = step
            _save(rec)
            error = None
            try:
                j.api("/folders/" + fid, "PUT", step["set"].copy())
            except Exception as exc:
                # No automatic retries. Try one independent read even on a timeout.
                error = exc
            actual = _tree()
            wanted = dict(expected[fid], **step["set"])
            if (
                fid not in actual
                or _state(actual[fid]) != _state(wanted)
                or _protected(actual[fid])
            ):
                if actual == expected:
                    rec["pending"] = None
                raise RuntimeError("目录写回核对失败")
            wanted["updated_time"] = actual[fid]["updated_time"]
            expected[fid] = wanted
            rec["completed"].append(fid)
            rec["after"][fid] = {**_state(wanted), "updated_time": wanted["updated_time"]}
            rec["pending"] = None
            rec["guard"] = _guard(expected, original)
            if actual != expected:
                raise ValueError("操作期间目录发生其他变化")
            if error:
                raise error
            if i == len(plan.steps) - 1:
                rec["status"] = "complete"
            _save(rec)
        except Exception as exc:
            rec["status"] = "stopped"
            try:
                _save(rec)
                stored = True
            except (ValueError, OSError):
                stored = False
            return dict(
                saved=False,
                backup_id=backup_id,
                completed=rec["completed"],
                check_manually=fid,
                not_attempted=[r["notebook_id"] for r in plan.steps[i + 1 :]],
                error=type(exc).__name__,
                journal_updated=stored,
                instruction="已停止，勿重试。核对实际目录和备份记录，再预览回滚已核实的修改。",
            )
    return dict(
        saved=True,
        backup_id=backup_id,
        completed=rec["completed"],
        changed=len(original),
        rollback_of=plan.rollback_of,
    )


def submit(plan_id):
    if not j.WRITE:
        raise ValueError("写入未启用")
    if not j._SUBMIT_LOCK.acquire(blocking=False):
        raise ValueError("已有提交正在等待确认，请稍后再操作")
    try:
        with j._PLAN_LOCK:
            plan = _plans.get(plan_id)
        if not plan:
            raise ValueError("预览无效或已使用，请重新预览")
        _validate(plan_id, plan)
        action = "回滚" if plan.rollback_of else "重组"
        if not j.confirm(
            f"{action} {len(plan.changes)} 个笔记本 · 确认后写入 Joplin 并参与同步", plan.diff
        ):
            return dict(saved=False, cancelled=True, completed=[])
        expected = _validate(plan_id, plan)
        with j._PLAN_LOCK:
            if _plans.pop(plan_id, None) is not plan:
                raise ValueError("预览已过期，请重新预览")
        return _run(plan, expected)
    finally:
        j._SUBMIT_LOCK.release()


if j.WRITE:

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
        )
    )
    def apply_notebook_changes(plan_id: str) -> dict[str, object]:
        """提交一次目录重组或回滚的预览 ID。本人本机确认后才写入，逐步记录并读回，部分失败时切勿重试。"""
        return submit(plan_id)
