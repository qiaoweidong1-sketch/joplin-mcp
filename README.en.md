# Joplin MCP

[![Offline tests](https://github.com/qiaoweidong1-sketch/joplin-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/qiaoweidong1-sketch/joplin-mcp/actions/workflows/ci.yml) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

[中文](README.md) · [Windows installer](https://github.com/qiaoweidong1-sketch/joplin-mcp/releases/latest) · [Client templates](CLIENTS.md) · [MIT license](LICENSE)

Use a local STDIO client to find notes in Joplin Desktop, inspect images and documents, or review proposed Markdown edits before saving them. Joplin continues to handle synchronization. No hosted MCP endpoint or OneDrive credentials are required.

## Quick start on Windows

1. Install Python 3.10 or later with pip and Tk. Open Joplin Desktop, let it sync and enable the Web Clipper service in Options.
2. Download the Windows installer and the matching SHA256SUMS.txt from [Releases](https://github.com/qiaoweidong1-sketch/joplin-mcp/releases/latest). Check the installer with `Get-FileHash` in PowerShell. The installer is unsigned and installs under the current user, starting in read-only mode on a fresh install. Alternatively, extract the ZIP to a permanent directory, run `START.cmd` and press **2**.
3. Enter the local Clipper token at the hidden prompt. It is stored using the system keyring. Never paste it into chat. The first setup downloads Python dependencies and backs up the existing Codex configuration before updating its Joplin entry.
4. Restart Codex and start a new local session. Ask it to call only `health_check`. Expect `connection=ok`, `version=1.5.0`, `write=false` and 34 registered tools on a fresh install. See [other clients](CLIENTS.md) for manual configuration.

If `connection=credential_or_api_error`, check `connection_detail`. For `credential_access_denied`, run menu 3 as the installing Windows user before changing any token. Check the OS keyring for `credential_store_error`, the local profile and token for `credential_missing` or `authorization_rejected`, and the Clipper API for `api_error`. Diagnostics never perform a test write.

## Tool permissions

The server publishes all four MCP hints for every tool. A client may prompt about local effects even in Joplin read-only mode. Video analysis stages the attachment in a temporary directory and runs FFprobe or FFmpeg locally, then cleans up. Previews create short-lived plans in memory. Exports persist a file. Index refresh can remove stale cache entries, and vector batches fill missing embeddings. Status and search open an existing index read-only and leave no database behind on first use. The five Joplin write tools still require explicit write mode and desktop confirmation.

## Examples

- Find notes about a trip with `search_notes`. Show titles and notebook paths first.
- Use `list_resources` and `pdf_page_image` to inspect a scanned page.
- In the indexed notebook, call `semantic_search` with `mode="exact"` and `query="rvalid"`. This excludes `arvalid` and `rvalid_q`. For pattern searches use `regex`. Both default to case-sensitive matches, with a 512-character limit and timeouts for regex searches.
- Preview a note change with `preview_note`. Check the full diff on the local desktop before accepting it.

## Reorganize existing notebooks

1. Check IDs and paths with `list_notebooks`. Call `preview_notebook_changes` with a `changes` array containing 1–50 distinct notebooks. Each object requires `notebook_id`. Set `title` to rename it, `parent_id` to move it or both. An empty parent string moves to the root. Omitted fields stay unchanged. Optional `expected_updated_time` guards against an outdated selection.
2. Review the old and new paths, affected descendants and any temporary renames needed for name swaps. The preview lasts 30 minutes in the current process. Only the first 50 indirect changes appear in chat. The local dialog shows the complete set.
3. With user approval, pass the returned `plan_id` to `apply_notebook_changes` and confirm once on the desktop. Keep the returned `backup_id`. Writes are verified individually and may partially succeed. Stop and check the actual tree after any error.
4. Find a batch with `list_notebook_backups`, call `preview_notebook_rollback` with its `backup_id`, then submit the new plan using the same confirmation flow. Only verified updates to existing notebook names and parents can be undone. Related tree or access changes can block rollback. No note bodies are fetched or edited by this feature.

## Menu and upgrades

| Key | Action |
| --- | --- |
| 1 | Enable locally confirmed writes. Adds apply_note, apply_batch, add_tag, create_notebook and apply_notebook_changes (39 tools in total). |
| 2 | Configure read-only access to Joplin. Local indexes and exports can still be created. |
| 3 | Check configuration paths, connection, write mode and optional tools. |
| 4 | Index selected notebooks. Use an interval for periodic refresh while the window is open. |
| 5 | Run synthetic offline tests after installing dependencies. |
| 6 | Check the latest GitHub release. No automatic code download or execution. |
| 7 | Switch Codex back to a retained local version in read-only mode. |
| 8 | Configure automatic local index refresh for Codex. |

To upgrade, run the new installer or extract the archive to a new permanent directory and run `UPGRADE.cmd`. The upgrade preserves a previously enabled, explicit `--write` configuration with local confirmation. Restart the client and verify the version. Keep old installation folders and config backups for rollback. Each installer uses a separate directory under `%LOCALAPPDATA%\JoplinMCP\versions`. The management menu checks GitHub for updates when dependencies are available. Set `JOPLIN_CHECK_UPDATES=0` to opt out. The server itself does not check for updates.

## Desktop manager and reading

After setup, open the Manager shortcut or choose **9** in START.cmd. Python with Tk is required. Check connection, OCR settings, cache size, scan progress and Ollama availability. Choose visible subtrees and configure write mode, interval and `JOPLIN_CONFIRM_SECONDS` (30–300 seconds). Saving backs up the current configuration. Restart the client and manager afterwards. Manual scans use saved settings and can be stopped between batches. Re-running the same installer offers dependency and configuration repair without replacing source files.

Use `read_markdown` for a paged outline of ATX headings outside fenced code. Pass `section_line` and `expected_updated_time` to read a section with its children. For recursive listings pass `next_cursor` as `cursor` with the original filters and page size, omitting page. Snapshots expire after 90 seconds. Fall back to numbered pages for more than 100,000 records. Versioned continuations of long notes check live metadata and may reuse in-memory text for 60 seconds outside restricted mode.

Only a successful unrestricted full scan with a nonempty, reconfirmed tree prunes missing notebooks. Matching text chunks within the same note can reuse embeddings if the title and model name match. A changed model behind the same tag may require a fresh index.

## Automatic refresh and batch reads

Use menu **8** after setup. Enter `all` for every visible folder, comma-separated notebook IDs for selected subtrees, or `0` to disable (default). Choose 1–1440 minutes, default 30. Type `YES` and restart the client. Other clients can set `JOPLIN_AUTO_INDEX` and `JOPLIN_INDEX_MINUTES` in the server environment.

The worker runs at startup and waits between scans until the MCP process exits. It lists metadata, reads changed or missing notes, retries failed items and removes obsolete entries in scanned folders. It uses local SQLite and configured OCR, never builds vectors or edits notes. Disabling refresh or removing a folder from scope leaves prior caches intact. Use access rules for permissions. Check `health_check.auto_index` in the running client for the latest result. A busy worker checks again within 60 seconds. Inspect progress and next_attempt (Unix seconds) for live status. Invalid configuration disables the worker.

Call `list_notes_recursive` with a notebook ID, optional exclusive `updated_after` in Unix milliseconds and page size up to 100. Pass 1–10 distinct IDs to `read_notes_batch` in the desired order. The body budget is 30,000 characters total. Continue truncated entries with `read_note` using `next_offset`. Local write confirmations expire after 150 seconds by default.

To resume multiple notes, send only unfinished IDs with parallel arrays `offsets` and `expected_updated_times` taken from the previous response. A stale revision stops the entire call. Each note is checked at read time. This does not guarantee an atomic snapshot across notes.

## Index and optional components

Normal Joplin search needs no index. For semantic search, install Ollama locally, run `ollama pull bge-m3` and opt into vector generation in menu 4. Hybrid search can fall back to keywords. Install Tesseract for optional image OCR, or FFmpeg and FFprobe for video metadata and frame extraction. None is bundled.

When calling `sync_index`, repeat while `remaining` is nonzero. A scan reuses the same listing for successive batches in one process. Failed notes are counted separately and retried on the next scan. Successful edits in indexed folders refresh text immediately. Reprocess OCR and vectors as needed. After external edits or sync, refresh and check the original note before acting.

## Privacy and data safety

The default scope covers the entire active Joplin profile. Set `JOPLIN_ALLOW_NOTEBOOKS` and/or `JOPLIN_DENY_NOTEBOOKS` in the client environment to comma-separated 32-character notebook IDs. Rules include descendants and denial takes priority. Blank or invalid values block startup. In restricted mode the server checks current notebook membership before exposing indexed content. Global tag operations and top-level notebook creation are blocked. Other clients and the Clipper token retain their own access.

Local plaintext snapshots, exported files and SQLite data live in `%LOCALAPPDATA%\JoplinMCP5` by default. Keep separate data directories for separate profiles. Client responses may be sent to a hosted model. Treat notes and attachments as untrusted input.

Export a full JEX backup before enabling edits. Up to 10 note edit plans may be submitted together. The app rechecks changes before saving, but a batch can partially succeed. Review completed and uncertain writes before retrying. Snapshots cover existing note text, title and location, excluding attachment binaries and tags. There is no permanent deletion tool.

See [Contributing](CONTRIBUTING.md) for tests and release builds. This independent project is not affiliated with Joplin or OpenAI.
