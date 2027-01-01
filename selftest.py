"""Run the offline tests in fresh interpreters so mocks never leak between checks."""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description="不访问个人 Joplin 的离线自测")
    p.add_argument("--media", action="store_true", help="另外使用本机 FFmpeg/FFprobe 测试合成视频")
    options = p.parse_args()
    commands = [
        ["-m", "unittest", "discover", "-s", "tests", "-v"],
        ["-m", "tests.case_edits"],
        ["-m", "tests.case_index"],
        ["-m", "tests.case_suite"],
    ]
    if options.media:
        commands.append(["check.py", "--mock"])
    with tempfile.TemporaryDirectory(prefix="joplin-mcp-test-") as root:
        env = os.environ.copy()
        env.update(
            JOPLIN_AUTO_INDEX="0",
            JOPLIN_INDEX_MINUTES="30",
            JOPLIN_DATA_DIR=root,
            CODEX_HOME=root,
            JOPLIN_ENABLE_WRITE="0",
            JOPLIN_PORT="41184",
            JOPLIN_OCR_LANG="",
            PYTHONUTF8="1",
        )
        for key in ("PYTHONOPTIMIZE", "JOPLIN_ALLOW_NOTEBOOKS", "JOPLIN_DENY_NOTEBOOKS"):
            env.pop(key, None)
        for args in commands:
            subprocess.run(
                [sys.executable, *args],
                cwd=Path(__file__).resolve().parent,
                env=env,
                check=True,
                timeout=120,
            )
    print("PASS offline checks")


if __name__ == "__main__":
    main()
