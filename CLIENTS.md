# 其他客户端配置 · Client examples

These examples start a local Python process over STDIO. Change both absolute paths. Use your own computer's Web Clipper port. Do not put a Joplin token in JSON.

在 Windows 上，若只使用以下客户端，可在解压目录打开 CMD，执行以下命令。该方式不会修改 Codex 设置。最后一条命令要求你在本机输入 Web Clipper 令牌。已在同一系统账号完成安装的用户可直接使用已有虚拟环境和凭据。

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m keyring set joplin_mcp token
```

## Claude Desktop / Cursor

Merge the entry under `mcpServers` in Claude Desktop's `claude_desktop_config.json` or Cursor's user-level `mcp.json`. Preserve other servers.

```json
{
  "mcpServers": {
    "joplin": {
      "command": "C:\\Tools\\joplin-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\Tools\\joplin-mcp\\server.py", "--read-only"],
      "env": {"JOPLIN_PORT": "41184"}
    }
  }
}
```

## VS Code

In your user-level MCP configuration, merge the entry under `servers`.

```json
{
  "servers": {
    "joplin": {
      "type": "stdio",
      "command": "C:\\Tools\\joplin-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\Tools\\joplin-mcp\\server.py", "--read-only"],
      "env": {"JOPLIN_PORT": "41184"}
    }
  }
}
```

## Scope and verification

Set `JOPLIN_ALLOW_NOTEBOOKS` or `JOPLIN_DENY_NOTEBOOKS` in each client's `env` to restrict access. Both accept comma-separated notebook IDs. Restart the client and call `health_check`. Check `connection`, `version`, `restricted` and `write` before reading notes.

若要写入，先导出 JEX，改用 `--write` 并重启客户端。每次写入都需要用户在交互式桌面确认。客户端是否允许调用特定工具取决于其自身设置。

Reference documentation · [Claude Desktop](https://modelcontextprotocol.io/docs/develop/connect-local-servers) · [Cursor](https://cursor.com/docs/context/mcp) · [VS Code](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration)
