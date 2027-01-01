"""Build a versioned, user-level Windows installer and a portable source archive."""

import hashlib
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
STAGE = DIST / "stage"
# Explicit allowlist. Never recursively ship a working copy, tokens, snapshots or dependencies.
RUNTIME = """README.md README.en.md SECURITY.md LICENSE CLIENTS.md CHANGELOG.md CONTRIBUTING.md
START.cmd UPGRADE.cmd requirements.txt server.py joplin_core.py runtime_config.py knowledge.py notebook_changes.py
index_worker.py reading.py dashboard.py manage.py access.py matching.py updates.py selftest.py check.py
tests/__init__.py tests/case_edits.py tests/case_index.py tests/case_suite.py
tests/stdio_fixture.py tests/test_runtime.py tests/test_notebooks.py tests/test_storage.py tests/test_release.py""".split()
SOURCE = (
    RUNTIME
    + """.gitignore .gitattributes .github/workflows/ci.yml .github/dependabot.yml .github/pull_request_template.md
.github/ISSUE_TEMPLATE/bug.yml .github/ISSUE_TEMPLATE/feature.yml
installer.nsi build_release.py pyproject.toml""".split()
)


def main():
    text = (ROOT / "runtime_config.py").read_text(encoding="utf-8")
    version = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"$', text, re.M)[1]
    if DIST.is_symlink() or STAGE.is_symlink():
        raise ValueError("Refusing a symlinked output directory")
    if STAGE.exists():
        if not (DIST / ".generated-stage").is_file():
            raise RuntimeError("Existing dist/stage is not a generated directory")
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    (DIST / ".generated-stage").touch()
    archive = DIST / f"joplin-mcp-{version}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(SOURCE):
            path = ROOT / rel
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Symlink in package")
            data = path.read_bytes().replace(b"\r\n", b"\n")
            if path.suffix == ".cmd":
                data = data.replace(b"\n", b"\r\n")
            if rel in RUNTIME:
                dest = STAGE / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            item = zipfile.ZipInfo("joplin-mcp/" + rel, (2026, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            z.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    nsis = os.getenv("MAKENSIS") or shutil.which("makensis")
    if not nsis:
        raise SystemExit("Install NSIS 3 or set MAKENSIS to its executable.")
    option = "/" if os.name == "nt" else "-"
    subprocess.run(
        [nsis, option + "V2", option + "DVERSION=" + version, "installer.nsi"], cwd=ROOT, check=True
    )
    installer = DIST / f"Joplin-MCP-{version}-Setup.exe"
    checksums = "".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
        for path in (archive, installer)
    )
    (DIST / "SHA256SUMS.txt").write_bytes(checksums.encode("ascii"))
    print(checksums, end="")


if __name__ == "__main__":
    main()
