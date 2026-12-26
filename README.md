# Joplin MCP

在 Windows 上把 Joplin 桌面版接入 Codex，用自然语言搜索笔记、查看附件、整理目录。涉及正文的修改先生成差异预览，最终由你在电脑上确认。

**v1.1.0** · Python 3.10+ · 本地 STDIO · 28 个基础工具 · 4 个可选写入工具

这是独立开发的 MCP 服务。Codex 通过标准输入输出启动 Python，Python 通过本机 Web Clipper 数据接口访问 Joplin。OneDrive 同步仍由 Joplin 负责。服务无需 OneDrive 密码，也不开放公网端口。

## Windows 快速开始

1. 安装带有 `pip` 和 `tkinter` 的 Python，推荐 Python 3.11 或 3.12。在 CMD 运行 `python --version` 确认能看到版本号。
2. 打开 Joplin 桌面版，等笔记同步完成。在「工具 → 选项 → Web Clipper（网页剪藏器）」中启用服务，找到这台电脑的授权令牌。
3. 把整个项目解压到固定的本地目录，例如 `%USERPROFILE%\joplin_mcp\joplin-mcp`。升级时可以保留旧的 JoplinHome 目录。
4. 双击 `START.cmd`，首次建议按 **2** 以只读模式安装。需要写入时按 **1**。安装器会在项目的 `.venv` 中联网安装依赖。若提示输入令牌，只在本机窗口粘贴并回车，输入时不回显。
5. 完全退出并重新打开 Codex，开启新的本地会话，发送下面的指令。

> 只调用 Joplin 的 health_check，报告 version、connection、port、write、write_source 和 tool_count。不要读取笔记正文。

| 预期结果 | 只读安装 | 允许确认后写入 |
| --- | --- | --- |
| `connection` | `ok` | `ok` |
| `write` | `false` | `true` |
| `write_source` | `argument` | `argument` |
| `tool_count` | 28 | 32 |

只读模式禁止更改 Joplin 中的笔记、标签和目录。索引、导出、生成预览等操作仍可在本机创建文件或临时数据。使用云端模型时，返回的笔记和附件可能进入模型上下文，请先阅读[数据与写入边界](SECURITY.md)。

## 日常使用

| 想做的事 | 可以直接发给助手的指令 |
| --- | --- |
| 搜索 | 在 Joplin 搜索“旅行清单”，按笔记本路径分组。先只给我标题和更新时间。 |
| 查重 | 在“收件箱”里找疑似重复的笔记，列出依据。先不改动。 |
| 处理附件 | 列出这篇笔记的图片和 PDF，读取第一张图和 PDF 第 2 页，提炼三个要点。 |
| 整理 | 将“收件箱”里含“机票”的笔记归到“旅行”，有冲突的先单列。先展示计划。 |
| 保存对话 | 把这次对话整理成问题、原因、解决步骤、验证结果。查找同名笔记并预览追加内容。 |

### 写入和恢复

首次写入前，建议先用 Joplin 导出一份完整的 JEX 备份。开启写入后，可以在专用测试笔记本试一次新建、追加和恢复。

1. 调用 `read_note` 读取当前内容和 `updated_time`。新建时直接给出笔记本 ID。
2. 调用 `preview_note` 生成新建、追加、唯一匹配替换或改名移动的差异。预览只在当前服务进程有效，保留 30 分钟，最多 60 份。
3. 审核后使用 `apply_note` 或 `apply_batch`。聊天预览最多展示 6,000 个字符，本机窗口显示完整差异。请本人确认，150 秒未确认会取消。
4. 修改已有笔记前保存明文快照，写完读回核对。如果需要恢复，用 `list_backups` 找快照，经 `preview_restore` 预览后再提交。

每批最多 10 份不同计划，同一笔记每批只能改一次。确认前后都会检查整批计划，每笔写入前再复查。批量操作可能部分成功，发生错误时根据 `completed`、`check_manually` 和 `not_attempted` 核对实际结果，未完成的项目重新预览。新建笔记本和添加标签有单独的确认窗口。服务没有永久删除工具。

### 检索和附件

日常查找直接用 `search_notes`。要做关联推荐、按规则整理或语义搜索，先在 `START.cmd` 按 **4**，选择要索引的笔记本，按需包含下级目录。扫描间隔留空执行一次，输入分钟数可在窗口打开期间定期刷新。按 Ctrl+C 停止。同步或编辑后重新扫描，以原笔记为准。

| 可选组件 | 启用方式和能力 |
| --- | --- |
| Ollama + BGE-M3 | 本机安装 Ollama 后运行 `ollama pull bge-m3`。菜单 4 选择生成向量。`index_status` 可查 `pending_vectors`。`semantic_search` 的 `auto` 模式可回退到关键词检索。 |
| Tesseract | 优先使用 Joplin 的 OCR 文字。需要额外识别时安装 Tesseract 和 `chi_sim`、`eng` 语言包，重新安装并在菜单 4 强制刷新 OCR。直接查看图片无需它。 |
| FFmpeg + FFprobe | 将两个程序加入 PATH 或放到项目的 `bin` 目录。可查看视频信息、定位一帧或分段抽帧。导出原件无需它们。 |

以上组件和模型均需按需另装。图片限 PNG/JPEG 且不超过 4 MiB。文档限 32 MiB，支持 PDF、DOCX、XLSX 和常见文本。表格每次最多返回 40 行、30 列，每格最多 200 字符。扫描版 PDF 可按页渲染。`page` 是附件列表页码，`document_page` 是 PDF 页码。

`export_resource` 将支持的附件原件导出到本机，最大 512 MiB。返回本地路径，客户端能否读取该文件或理解视频取决于客户端能力。外链工具只提取 HTTP(S) 链接，不自动访问网站。

## 安装维护与排错

| 菜单 | 对应命令（先激活虚拟环境） | 用途 |
| --- | --- | --- |
| 1 | `python manage.py write` | 启用 4 个写入工具，并验证确认窗口能否启动 |
| 2 | `python manage.py readonly` | 切换只读，也是无参数安装的默认值 |
| 3 | `python manage.py diagnose` | 核对当前项目与 Codex 配置的路径、权限、端口和可选组件 |
| 4 | `python manage.py index` | 批量索引及定时刷新 |
| 5 | `python selftest.py` | 用合成数据离线自测，需要先安装 Python 依赖 |

安装器只更新 `%CODEX_HOME%\config.toml` 中的 `[mcp_servers.joplin]` 及其子项。未指定 CODEX_HOME 时使用 `%USERPROFILE%\.codex\config.toml`。配置变更前会备份已有文件，并生成不含令牌的 `manual-config.toml` 便于核对。移动项目后请重新安装。需要回退时，退出客户端，从备份恢复 Joplin 段，保留其他后续修改。

- **仍只有 28 个工具**　按 3 检查当前项目是否匹配，核对 `args` 中的启动参数。显式 `--read-only` 或 `--write` 优先于旧环境变量 `JOPLIN_ENABLE_WRITE`。按 1 切换后重启客户端，确认新会话的 `build` 为 `JoplinHome`，版本为 `1.1.0`。
- **clipper_unavailable**　确认 Joplin 已启动。安装时会在本机 41184 至 41194 端口探测服务。如果有多个实例或端口特殊，在 CMD 执行 `set JOPLIN_PORT=41187`（换成实际端口），接着在同一窗口执行 `START.cmd`。运行时只用安装选定的端口。
- **credential_or_api_error**　确认当前 Joplin 配置和令牌匹配。换令牌可在项目目录运行 `.venv\Scripts\python.exe -m keyring set joplin_mcp token`，然后重新安装。令牌不要发进聊天、工单或 Git。
- **写入弹窗无法打开**　确认使用当前 Windows 用户的交互式桌面和含 tkinter 的 Python。写入失败时先核对 Joplin 实际结果。

## 工具清单

| 类别 | MCP 工具 |
| --- | --- |
| 连接和浏览 | `health_check`、`list_notebooks`、`list_notes`、`search_notes`、`read_note`、`list_tags`、`note_tags` |
| 附件和链接 | `list_resources`、`read_image`、`read_document`、`pdf_page_image`、`list_links`、`export_resource`、`get_video_info`、`get_video_frame`、`extract_frames` |
| 索引和检索 | `sync_index`、`index_status`、`build_vectors`、`semantic_search`、`related_notes` |
| 整理和预览 | `audit_notebook`、`plan_organization`、`preview_links`、`preview_chat_summary`、`preview_note`、`list_backups`、`preview_restore` |
| 开启写入后增加 | `apply_note`、`apply_batch`、`create_notebook`、`add_tag` |

## 开发和验证

以下命令适用于 Windows CMD。运行自测无需真实 Joplin、令牌、Ollama 或 Codex 账号。

```bat
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python selftest.py
```

安装 FFmpeg 和 FFprobe 后可运行 `python selftest.py --media`，额外用合成视频测试抽帧和导出。`python check.py` 会启动只读 MCP 并访问真实 Joplin 的目录，使用非默认端口时请先设置 `JOPLIN_PORT`。代码检查可用 `ruff check .` 和 `ruff format --check .`。

| 文件 | 职责 |
| --- | --- |
| `START.cmd`、`manage.py` | Windows 安装、配置、诊断和定时索引 |
| `server.py`、`runtime_config.py` | STDIO 入口、健康检查、文档、标签、配置和服务探测 |
| `joplin_core.py` | Joplin API、附件、差异预览、本地确认与快照 |
| `knowledge.py` | SQLite 增量索引、OCR、向量检索、关联与分类 |
| `check.py`、`selftest.py`、`tests/` | 协议联调、离线回归测试和合成数据 |
