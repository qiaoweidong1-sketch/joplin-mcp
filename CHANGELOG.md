# Changelog

## 1.2.0

- Reuse a single notebook listing per scan across batches. Continue after a bad note and retry it on the next scan.
- Refresh indexed titles and bodies after confirmed writes, invalidate outdated vectors and queue OCR refresh.
- Add bounded regex matching and exact identifier search without changing MCP tool names.
- Support notebook allow and deny lists, including live checks on old caches.
- Preserve custom client settings during upgrades. Check for releases and roll back to a retained installation in read-only mode.
- Add a per-user Windows installer, English and Chinese documentation, client templates and GitHub Actions tests.

## 1.1.0

- Windows setup, Web Clipper port discovery, local write confirmations, snapshots and offline tests.
