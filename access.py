"""Local policy for the Joplin notebook tree. Deny overrides allow at every level."""

import os
import re
from dataclasses import dataclass

ALLOW = "JOPLIN_ALLOW_NOTEBOOKS"
DENY = "JOPLIN_DENY_NOTEBOOKS"


def ids(key, env):
    if key not in env:
        return frozenset()
    values = [s.strip().lower() for s in env[key].split(",")]
    if not all(re.fullmatch(r"[0-9a-f]{32}", s) for s in values):
        raise ValueError(f"{key} 需要用逗号分隔的 32 位笔记本 ID。取消限制请删除该配置项。")
    return frozenset(values)


@dataclass(frozen=True)
class Policy:
    allow: frozenset[str]
    deny: frozenset[str]

    @classmethod
    def load(cls, env=None):
        env = os.environ if env is None else env
        return cls(ids(ALLOW, env), ids(DENY, env))

    @property
    def restricted(self):
        return bool(self.allow or self.deny)

    def visible(self, nodes):
        if not self.restricted:
            return nodes
        permitted = {}
        for fid, row in nodes.items():
            current = fid
            visited = set()
            while current:
                if current in self.deny or current in visited or current not in nodes:
                    break
                visited.add(current)
                current = nodes[current]["parent_id"]
            else:
                if not self.allow or not visited.isdisjoint(self.allow):
                    permitted[fid] = dict(row)
        for row in permitted.values():
            if row["parent_id"] not in permitted:
                row["parent_id"] = ""
        return permitted
