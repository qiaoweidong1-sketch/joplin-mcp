# Contributing

Use synthetic notes in tests and issues. Do not commit tokens, config files, exported data, backups, virtual environments or local databases. See [SECURITY.md](SECURITY.md).

## Test

Use a clean Python 3.10+ virtual environment in the repository root.

```sh
python -m pip install -r requirements.txt
python -m pip check
python selftest.py
```

Install FFmpeg and FFprobe for `python selftest.py --media`. No running Joplin instance or model is needed. Use Ruff for formatting and linting. CI runs on Windows and Linux, including the packaged runtime on Linux.

## Build

Install NSIS 3 with `makensis` on PATH or set `MAKENSIS` to the full executable path. Run `python build_release.py` from a clean checkout. The build uses the version in runtime_config.py and only includes files listed in the build script. Update its manifest when adding files.

Before tagging a release, run tests in the extracted source ZIP and in dist/stage. Verify the Windows installer on a disposable profile before relying on it in production. Attach the setup executable, source ZIP and SHA256SUMS.txt from dist to the corresponding GitHub Release. Do not upload the staging directory.

Pull requests should describe user-visible changes, provide a regression test and preserve read-only behavior by default.
