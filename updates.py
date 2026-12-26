"""Notification only. No download, execution, telemetry or Joplin credential access."""

import os
import re

import httpx

from runtime_config import VERSION

REPO = "qiaoweidong1-sketch/joplin-mcp"
URL = f"https://github.com/{REPO}/releases/latest"


def version_key(tag):
    match = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", tag)
    if not match:
        raise ValueError("Invalid version")
    return tuple(int(x) for x in match.groups())


def latest():
    response = httpx.get(
        f"https://api.github.com/repos/{REPO}/releases/latest",
        timeout=3,
        follow_redirects=False,
        trust_env=False,
        headers={"Accept": "application/vnd.github+json"},
    )
    response.raise_for_status()
    tag = response.json()["tag_name"]
    return tag if version_key(tag) > version_key(VERSION) else None


def check(automatic=False):
    if automatic and os.getenv("JOPLIN_CHECK_UPDATES", "1") != "1":
        return
    try:
        tag = latest()
    except (ValueError, TypeError, KeyError, httpx.HTTPError):
        if not automatic:
            print("暂时无法检查版本，请查看", URL)
        return
    if tag:
        print("发现新版本", tag, "请手动核对并下载", URL)
    elif not automatic:
        print("当前版本", VERSION, "没有更新的正式版本。")


if __name__ == "__main__":
    check(automatic=True)
