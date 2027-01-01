# Changelog

## 1.5.0

- Introduce a local Tk dashboard (menu 9) with diagnostics, notebook selection, scan control, configurable confirmation timeout and backed-up Codex settings.
- Add Markdown outlines and revision-checked sections. Reuse bounded in-memory snapshots for cursor pagination and versioned long reads.
- Reuse matching embeddings, separate manual and background batches, report folder failures and prune missing folders after successful full scans.
- Add a Windows Manager shortcut and setup retry. Keep the CLI and desktop confirmation. Tool counts are now 34 and 39.

## 1.4.1

- Reuse folder listings during unrestricted full refreshes. Recheck selected subtrees between batches and report live progress without note identifiers.
- Stop fetching older metadata pages at the time boundary. Support per-note offsets and optional revision checks for batch reads.
- Retry a busy automatic index lease within a minute.

## 1.4.0

- Add opt-in local refresh at startup and between scans, with subtree selection, cross-process exclusion and health diagnostics. Configure it with menu 8.
- Add recursive metadata filtering and bounded batch reads. Read-only mode now exposes 33 tools and confirmed write mode exposes 38.
- Display a countdown in the local confirmation window and report expired requests explicitly.
- Add contributor templates, monthly dependency checks and CI verification of source and installer checksums.

## 1.3.1

- Declare four explicit MCP hints on all 36 tools. Video tools now disclose temporary files and local FFmpeg or FFprobe execution. Previews, exports and index maintenance describe their local effects.
- Keep queries from creating or migrating the index. Preserve scoped reads of older indexes and avoid overwriting embeddings filled by another process.
- Add `connection_detail` to distinguish missing credentials, denied keyring access, keyring failures, authorization rejection and API errors. Existing connection status values are unchanged.
- Test source declarations and actual STDIO tool lists in both modes, including cleanup after failed video analysis. No new dependencies, tool names or write permissions.

## 1.3.0

- Rename and reparent existing notebooks in one preview, including moves to the root and batches of up to 50 notebooks. Review descendant paths and any temporary names before confirming.
- Validate access, parent cycles, sibling names and changes during review. Write only changed folder fields and verify every step.
- Keep local batch journals across restarts. Review and undo verified changes through a new, confirmed preview. Unrelated notebook edits are preserved.
- Add four MCP tools for preview, submission, history and rollback. The server registers 31 tools in read-only mode and 36 with writes enabled.
- Preserve explicitly enabled writes on upgrades. Fresh installations remain read-only by default.

## 1.2.0

- Reuse a single notebook listing per scan across batches. Continue after a bad note and retry it on the next scan.
- Refresh indexed titles and bodies after confirmed writes, invalidate outdated vectors and queue OCR refresh.
- Add bounded regex matching and exact identifier search without changing MCP tool names.
- Support notebook allow and deny lists, including live checks on old caches.
- Preserve custom client settings during upgrades. Check for releases and roll back to a retained installation in read-only mode.
- Add a per-user Windows installer, English and Chinese documentation, client templates and GitHub Actions tests.

## 1.1.0

- Windows setup, Web Clipper port discovery, local write confirmations, snapshots and offline tests.
