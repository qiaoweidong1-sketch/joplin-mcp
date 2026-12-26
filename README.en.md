# Joplin MCP

[中文](README.md) · [Windows installer](https://github.com/qiaoweidong1-sketch/joplin-mcp/releases/latest) · [Client templates](CLIENTS.md) · [MIT license](LICENSE)

Use a local STDIO client to find notes in Joplin Desktop, inspect images and documents, or review proposed Markdown edits before saving them. Joplin continues to handle synchronization. No hosted MCP endpoint or OneDrive credentials are required.

## Quick start on Windows

1. Install Python 3.10 or later with pip and Tk. Open Joplin Desktop, let it sync and enable the Web Clipper service in Options.
2. Download the Windows installer and the matching SHA256SUMS.txt from [Releases](https://github.com/qiaoweidong1-sketch/joplin-mcp/releases/latest). Check the installer with `Get-FileHash` in PowerShell. The installer is unsigned and installs under the current user, starting in read-only mode. Alternatively, extract the ZIP to a permanent directory, run `START.cmd` and press **2**.
3. Enter the local Clipper token at the hidden prompt. It is stored using the system keyring. Never paste it into chat. The first setup downloads Python dependencies and backs up the existing Codex configuration before updating its Joplin entry.
4. Restart Codex and start a new local session. Ask it to call only `health_check`. Expect `connection=ok`, `version=1.2.0`, `write=false` and 28 registered tools. See [other clients](CLIENTS.md) for manual configuration.

## Examples

- Find notes about a trip with `search_notes`. Show titles and notebook paths first.
- Use `list_resources` and `pdf_page_image` to inspect a scanned page.
- In the indexed notebook, call `semantic_search` with `mode="exact"` and `query="rvalid"`. This excludes `arvalid` and `rvalid_q`. For pattern searches use `regex`. Both default to case-sensitive matches, with a 512-character limit and timeouts for regex searches.
- Preview a note change with `preview_note`. Check the full diff on the local desktop before accepting it.

## Menu and upgrades

| Key | Action |
| --- | --- |
| 1 | Enable locally confirmed writes. Adds apply_note, apply_batch, add_tag and create_notebook. |
| 2 | Configure read-only access to Joplin. Local indexes and exports can still be created. |
| 3 | Check configuration paths, connection, write mode and optional tools. |
| 4 | Index selected notebooks. Use an interval for periodic refresh while the window is open. |
| 5 | Run synthetic offline tests after installing dependencies. |
| 6 | Check the latest GitHub release. No automatic code download or execution. |
| 7 | Switch Codex back to a retained local version in read-only mode. |

Keep old installation folders and config backups for rollback. Each installer uses a separate directory under `%LOCALAPPDATA%\JoplinMCP\versions`. The management menu checks GitHub for updates when dependencies are available. Set `JOPLIN_CHECK_UPDATES=0` to opt out. The server itself does not check for updates.

## Index and optional components

Normal Joplin search needs no index. For semantic search, install Ollama locally, run `ollama pull bge-m3` and opt into vector generation in menu 4. Hybrid search can fall back to keywords. Install Tesseract for optional image OCR, or FFmpeg and FFprobe for video metadata and frame extraction. None is bundled.

When calling `sync_index`, repeat while `remaining` is nonzero. A scan reuses the same listing for successive batches in one process. Failed notes are counted separately and retried on the next scan. Successful edits in indexed folders refresh text immediately. Reprocess OCR and vectors as needed. After external edits or sync, refresh and check the original note before acting.

## Privacy and data safety

The default scope covers the entire active Joplin profile. Set `JOPLIN_ALLOW_NOTEBOOKS` and/or `JOPLIN_DENY_NOTEBOOKS` in the client environment to comma-separated 32-character notebook IDs. Rules include descendants and denial takes priority. Blank or invalid values block startup. In restricted mode the server checks current notebook membership before exposing indexed content. Global tag operations and top-level notebook creation are blocked. Other clients and the Clipper token retain their own access.

Local plaintext snapshots, exported files and SQLite data live in `%LOCALAPPDATA%\JoplinMCP5` by default. Keep separate data directories for separate profiles. Client responses may be sent to a hosted model. Treat notes and attachments as untrusted input.

Export a full JEX backup before enabling edits. Up to 10 plans may be submitted together. The app rechecks changes before saving, but a batch can partially succeed. Review completed and uncertain writes before retrying. Snapshots cover existing note text, title and location, excluding attachment binaries and tags. There is no permanent deletion tool.

See [Contributing](CONTRIBUTING.md) for tests and release builds. This independent project is not affiliated with Joplin or OpenAI.
