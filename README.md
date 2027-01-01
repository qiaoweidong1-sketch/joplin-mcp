# Joplin MCP

[![Offline tests](https://github.com/qiaoweidong1-sketch/joplin-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/qiaoweidong1-sketch/joplin-mcp/actions/workflows/ci.yml) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

[English](README.en.md) · [下载 Windows 安装包](https://github.com/qiaoweidong1-sketch/joplin-mcp/releases/latest) · [其他客户端](CLIENTS.md) · [更新记录](CHANGELOG.md) · [参与贡献](CONTRIBUTING.md)

在 Windows 上把 Joplin 桌面版接入 Codex，用自然语言搜索笔记、查看附件、整理目录。笔记编辑和笔记本重组先生成差异预览，最终由你在电脑上确认。

**v1.5.0** · Python 3.10+ · 本地 STDIO · 34 个基础工具 · 5 个可选写入工具

这是独立开发的 MCP 服务。Codex 通过标准输入输出启动 Python，Python 通过本机 Web Clipper 数据接口访问 Joplin。OneDrive 同步仍由 Joplin 负责。服务无需 OneDrive 密码，也不开放公网端口。

## Windows 快速开始

已有 Python 和 Joplin 时，可以从 [Releases](https://github.com/qiaoweidong1-sketch/joplin-mcp/releases/latest) 下载 `Joplin-MCP-1.5.0-Setup.exe`。请先完成下面第 1、2 步，运行安装器后按提示在本机输入令牌，再执行第 5 步。安装器未使用代码签名证书，建议先比对同一版本的 `SHA256SUMS.txt`。它将文件安装到 `%LOCALAPPDATA%\JoplinMCP\versions\1.5.0`，创建开始菜单入口，首次安装默认只读。需要联网安装 Python 依赖。

**从 1.2.x 或 1.3.x 升级**　保持 Joplin 开启。运行新版安装器，或把新版 ZIP 解压到独立的固定目录再双击 `UPGRADE.cmd`。两种方式均会备份变更前的配置，沿用已有的显式 `--write` 模式和确认窗口。未识别到启用写入的配置时使用只读模式。保留旧目录，重启客户端后通过 `health_check` 核对版本。

也可解压源码包，按以下步骤手动安装。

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
| `tool_count` | 34 | 39 |

只读模式禁止更改 Joplin 中的笔记、标签和目录。索引、导出、生成预览等操作仍可在本机创建文件或临时数据。使用云端模型时，返回的笔记和附件可能进入模型上下文，请先阅读[数据与写入边界](SECURITY.md)。

**为什么只读模式下有些工具仍会提示确认？**

客户端按每个工具的实际行为显示提示。视频工具会将附件暂存到本机并启动 FFprobe 或 FFmpeg，结束后清理。导出会留下文件，预览会在内存中保存计划。它们都不能因此修改 Joplin。查看索引状态或搜索时，如果还没有索引，服务会直接返回空结果，不会创建数据库。详见[工具行为表](SECURITY.md#工具行为与权限提示)。

## 本地管理器

完成安装后，在开始菜单打开 **Joplin MCP 1.5.0 Manager**，或在 `START.cmd` 按 **9**。需要带 Tk 的 Python。管理器针对当前安装目录对应的 Codex 配置，其他客户端可用环境变量。

- **概览** 显示本机连接、数据库大小、可见笔记数、OCR 配置和 BGE-M3 状态。进度栏显示当前或最近一次扫描记录，请留意时间。立即扫描按已保存的范围执行，停止按钮只控制本窗口发起的任务。
- **索引与权限** 支持从目录多选，修改刷新间隔、写入模式和确认时限。保存前核对设置，程序会备份原配置。重启客户端与管理器生效。`JOPLIN_CONFIRM_SECONDS` 可设置 30–300 秒，请为客户端超时留出额外的读写时间。
- **运行记录** 仅供本次会话排错。检查更新只查询 GitHub 正式版本，下载需自行确认。重跑同版安装器可重新配置依赖及 Codex，保留原源码。更换源码请使用独立的解压目录。

## 阅读长笔记

1. 用 `read_markdown(note_id)` 读取大纲，每页 100 条。识别行首 1–6 个井号的 ATX 标题，忽略围栏代码块。重复标题按行号区分。
2. 用 `read_markdown(note_id, section_line=行号, expected_updated_time=大纲版本)` 读取该节及子节。按 `next_offset` 续读，大纲偏移按条目，正文按字符。无标题笔记用 `read_note`。
3. 递归查询优先将 `next_cursor` 传回 `cursor`，保留原笔记本、时间和页大小，省略页号。快照在当前进程内最多复用 90 秒。超出 10 万条或未提供游标时仍可按页码查询。新笔记会在重新查询时出现，受限模式逐页复核访问权限。
4. 长正文指定版本续读时，非受限模式先核对在线元数据，最多复用 60 秒内的正文。版本变化时重新查询。缓存仅存在于服务进程内，退出即清除。

## 日常使用

| 想做的事 | 可以直接发给助手的指令 |
| --- | --- |
| 搜索 | 在 Joplin 搜索“旅行清单”，按笔记本路径分组。先只给我标题和更新时间。 |
| 查重 | 在“收件箱”里找疑似重复的笔记，列出依据。先不改动。 |
| 处理附件 | 列出这篇笔记的图片和 PDF，读取第一张图和 PDF 第 2 页，提炼三个要点。 |
| 整理 | 将“收件箱”里含“机票”的笔记归到“旅行”，有冲突的先单列。先展示计划。 |
| 保存对话 | 把这次对话整理成问题、原因、解决步骤、验证结果。查找同名笔记并预览追加内容。 |

### 整理笔记本与回滚

先在 Joplin 导出 JEX 并等同步完成。可以对助手说：

> 把“收件箱”改名为“待整理”，把“芯片”移到“工作”下面。先展示原路径、新路径和受影响的子目录，暂不执行。

1. 用 `list_notebooks` 确认笔记本 ID。调用 `preview_notebook_changes` 时，每个 ID 只写一次，可同时改名和移动。每批 1~50 个已有笔记本。`title` 省略表示保留名称，`parent_id` 省略表示位置不变，传空字符串表示移到顶层。可附带 `expected_updated_time` 校验原版本。示例中的 ID 需换成实际值。

```json
{
  "changes": [
    {"notebook_id": "11111111111111111111111111111111", "title": "待整理"},
    {"notebook_id": "22222222222222222222222222222222", "parent_id": "33333333333333333333333333333333"}
  ]
}
```

2. 对照 `changes`、`descendants` 和 `steps` 审核。聊天中最多列出 50 个间接受影响的子目录，窗口中显示完整列表。同级名称互换可能需要临时改名，所有步骤都会展示。预览只在当前服务进程存留 30 分钟，最多 60 份。
3. 同意后调用 `apply_notebook_changes(plan_id)`，在本机核对后确认一次。取消或 默认 150 秒超时不会写入。成功后记下 `backup_id`。操作只修改笔记本名称或父级，不改写笔记正文。
4. 要撤销时，用 `list_notebook_backups` 找到批次，调用 `preview_notebook_rollback(backup_id)`，再用新的 `plan_id` 调用同一个提交工具并确认。重启后仍可找回记录。回滚本身也会生成一条记录。

**如果中途失败**，先看 `completed`、`check_manually` 和 `not_attempted`，它们按写入步骤报告笔记本 ID，临时改名可能导致同一 ID 出现两次。核对实际目录后再预览回滚。目录变动、未核实的写入或权限变化可能阻止回滚。不要盲目重试。目录快照只恢复已有笔记本的名称和父级，不能恢复删除的内容。菜单 7 仅切换软件版本。

### 编辑和恢复单篇笔记

首次写入前，建议先用 Joplin 导出一份完整的 JEX 备份。开启写入后，可以在专用测试笔记本试一次新建、追加和恢复。

1. 调用 `read_note` 读取当前内容和 `updated_time`。新建时直接给出笔记本 ID。
2. 调用 `preview_note` 生成新建、追加、唯一匹配替换或改名移动的差异。预览只在当前服务进程有效，保留 30 分钟，最多 60 份。
3. 审核后使用 `apply_note` 或 `apply_batch`。聊天预览最多展示 6,000 个字符，本机窗口显示完整差异。请本人确认，默认 150 秒未确认会取消。
4. 修改已有笔记前保存明文快照，写完读回核对。如果需要恢复，用 `list_backups` 找快照，经 `preview_restore` 预览后再提交。

每批最多 10 份不同计划，同一笔记每批只能改一次。确认前后都会检查整批计划，每笔写入前再复查。批量操作可能部分成功，发生错误时根据 `completed`、`check_manually` 和 `not_attempted` 核对实际结果，未完成的项目重新预览。新建笔记本和添加标签有单独的确认窗口。服务没有永久删除工具。

### 自动增量索引

1. 安装后打开 `START.cmd` 选择 **8**。输入 `all` 扫描全部可见目录，或输入由英文逗号分隔的笔记本 ID，包含子目录。输入 `0` 关闭。默认关闭。
2. 间隔留空即 30 分钟，也可指定 1–1440 分钟。输入 `YES` 保存后重启客户端。其他客户端可在 MCP 环境中设置 `JOPLIN_AUTO_INDEX` 和 `JOPLIN_INDEX_MINUTES`。
3. 在实际 MCP 会话调用 `health_check` 查看 `auto_index`。`running` 表示正在扫描，`ok` 表示完成，`partial` 表示有失败项，`busy` 表示另一个进程占用索引，`error` 时检查连接和所选目录。`mode=invalid` 时请重新配置。菜单 3 单独运行诊断，不启动扫描。

MCP 启动时扫描一次，每轮结束后等待指定间隔，退出即停止。无需 AI 定时任务。首轮读取所选范围内尚未缓存的笔记，后续遍历元数据，只重读新增、变更、失败或标记待检查的正文。每轮识别新增子目录，移除已扫描目录内消失的笔记缓存。仅在无限制全库扫描成功且非空目录清单复核一致时清理消失目录的本地索引。缩小范围或关闭扫描保留旧缓存。索引范围不限制读取权限。

自动刷新使用本地 SQLite，沿用已有 OCR 配置，不生成向量，不修改笔记。确认写入窗口显示 默认 150 秒倒计时，超时会报错并停止本次提交。

扫描期间，`auto_index.progress` 会显示已完成目录数、总目录数、已更新和已移除的笔记数，以及当前目录剩余量。`next_attempt` 是下次尝试的 Unix 秒时间戳。其他进程正在扫描时，最多等待 60 秒再检查。扫描期间若子目录移出选定范围，会停止本轮并在下轮重新核对。

### 批量读取

先用 `list_notes_recursive` 指定根笔记本 ID，按 `updated_after`（Unix 毫秒，严格大于）筛选，按时间倒序获取元数据。默认每页 50 条，最多 100 条。同步期间分页可能变化，建议重叠时间范围并按 ID 去重。用 `read_notes_batch` 按顺序读取 1–10 篇，每篇默认 3000 字符，合计预算 30000 字符。若 `next_offset` 有值，用 `read_note` 续读。

批量续读时，只保留还有 `next_offset` 的笔记。按相同顺序把返回的 `next_offset` 和 `updated_time` 分别传给 `offsets` 和 `expected_updated_times`。例如两篇笔记都读了 3000 字符，可传 `offsets=[3000,3000]`。若有版本变化，本次调用报错，重新读取对应笔记后再拼接。每篇按读取时的版本核验，不提供跨笔记事务快照。

### 检索和附件

日常查找直接用 `search_notes`。要做关联推荐、按规则整理或语义搜索，先在 `START.cmd` 按 **4**，选择要索引的笔记本，按需包含下级目录。扫描间隔留空执行一次，输入分钟数可在窗口打开期间定期刷新。按 Ctrl+C 停止。同步或编辑后重新扫描，以原笔记为准。

| 可选组件 | 启用方式和能力 |
| --- | --- |
| Ollama + BGE-M3 | 本机安装 Ollama 后运行 `ollama pull bge-m3`。菜单 4 选择生成向量。`index_status` 可查 `pending_vectors`。`semantic_search` 的 `auto` 模式可回退到关键词检索。 |
| Tesseract | 优先使用 Joplin 的 OCR 文字。需要额外识别时安装 Tesseract 和 `chi_sim`、`eng` 语言包，重新安装并在菜单 4 强制刷新 OCR。直接查看图片无需它。 |
| FFmpeg + FFprobe | 将两个程序加入 PATH 或放到项目的 `bin` 目录。可查看视频信息、定位一帧或分段抽帧。导出原件无需它们。 |

以上组件和模型均需按需另装。图片限 PNG/JPEG 且不超过 4 MiB。文档限 32 MiB，支持 PDF、DOCX、XLSX 和常见文本。表格每次最多返回 40 行、30 列，每格最多 200 字符。扫描版 PDF 可按页渲染。`page` 是附件列表页码，`document_page` 是 PDF 页码。

`export_resource` 将支持的附件原件导出到本机，最大 512 MiB。返回本地路径，客户端能否读取该文件或理解视频取决于客户端能力。外链工具只提取 HTTP(S) 链接，不自动访问网站。

### 精准检索

`semantic_search` 查询已索引的笔记。无需 Ollama 即可使用 `keyword`、`exact` 和 `regex`。后两者默认区分大小写，可设置 `case_sensitive=false`。结果中的 `source` 标明标题、正文或图片 ID，`match_offset` 是匹配在该来源中的字符偏移量。

| 目标 | 模式 | 查询示例 |
| --- | --- | --- |
| 只找完整标识符 | `exact` | `rvalid`，排除 `arvalid` 和 `rvalid_q` |
| 匹配赋值语句 | `regex` | `\brvalid\s*<=\s*1` |
| 结合关键词和向量 | `auto` | `缓冲区满时如何处理背压` |

首次扫描时，每个笔记本的清单在同一进程中供各批次复用，空闲 10 分钟后过期。单篇异常会记入 `failed`，后续笔记继续处理。等 `remaining=0` 后，下一轮扫描自动重试失败项。通过本服务写入已索引目录后，标题与正文随即更新，图片文字在后续扫描中重新处理。标题和模型名一致时，复用同篇笔记中内容完全一致的分块向量。其他设备或 Joplin 直接进行的更改需要重新扫描。限定访问范围时，缓存查询会另行核对实时元数据。

### 限制可访问的笔记本

默认可访问当前 Joplin 配置下的全部笔记。要缩小范围，先通过 `list_notebooks` 查到 ID，再在客户端现有的 `env` 表中添加下面的键。保留原有字段，不要重复定义 `env`。示例 ID 需要替换。

```toml
JOPLIN_ALLOW_NOTEBOOKS = "11111111111111111111111111111111,22222222222222222222222222222222"
JOPLIN_DENY_NOTEBOOKS = "33333333333333333333333333333333"
```

可以只设其中一项。规则包含子目录，禁止优先。空值和格式错误会阻止启动，取消规则时删除对应的键。重启后检查 `health_check.restricted`，并确认列表和读取均符合预期。限定模式下，禁用全局标签列表、修改标签和新建顶级笔记本。规则限定通过此服务访问的内容，不会改变 Joplin 令牌权限，也不会删除已有本地副本。详见[安全说明](SECURITY.md)。

## 安装维护与排错

| 菜单 | 对应命令（先激活虚拟环境） | 用途 |
| --- | --- | --- |
| 1 | `python manage.py write` | 启用 5 个写入工具，并验证确认窗口能否启动 |
| 2 | `python manage.py readonly` | 切换只读，也是无参数安装的默认值 |
| 3 | `python manage.py diagnose` | 核对当前项目与 Codex 配置的路径、权限、端口和可选组件 |
| 4 | `python manage.py index` | 批量索引及定时刷新 |
| 5 | `python selftest.py` | 用合成数据离线自测，需要先安装 Python 依赖 |
| 6 | `python manage.py check-update` | 查询 GitHub 上的新版本，仅提示下载地址 |
| 7 | `python manage.py rollback` | 选择上一个可用安装目录，确认后以只读方式回退 |
| 8 | `python manage.py auto-index` | 配置 MCP 自动索引 |
| 9 | `python dashboard.py` | 本地管理器 |

已装好依赖时，打开管理菜单会自动查询 GitHub 最新正式版本。设置环境变量 `JOPLIN_CHECK_UPDATES=0` 可以关闭自动检查。MCP 服务进程不会检查更新。升级时请保留旧版本的目录、虚拟环境与配置备份。菜单 7 只切换 Codex 启动入口，不回滚任何笔记或索引。启用范围限制时禁止回退到缺少该能力的版本。

安装器只更新 `%CODEX_HOME%\config.toml` 中的 `[mcp_servers.joplin]` 及其子项。未指定 CODEX_HOME 时使用 `%USERPROFILE%\.codex\config.toml`。配置变更前会备份已有文件，并生成不含令牌的 `manual-config.toml` 便于核对。保留工具禁用清单、已有自定义数据目录、笔记本权限规则及超时等设置。移动项目后请重新安装。

- **仍只有 34 个工具**　按 3 检查当前项目是否匹配，核对 `args` 中的启动参数。显式 `--read-only` 或 `--write` 优先于旧环境变量 `JOPLIN_ENABLE_WRITE`。按 1 切换后重启客户端，确认新会话的 `build` 为 `JoplinHome`，版本为 `1.5.0`。
- **clipper_unavailable**　确认 Joplin 已启动。初次安装时会在本机 41184 至 41194 端口探测服务。升级时优先保留原有端口。如果有多个实例或端口特殊，在 CMD 执行 `set JOPLIN_PORT=41187`（换成实际端口），接着在同一窗口执行 `START.cmd`。运行时只用安装选定的端口。
- **credential_or_api_error**　先查看 `health_check` 的 `connection_detail`。遇到 `credential_access_denied` 时，使用原安装用户在本机菜单按 **3** 诊断。受限进程无法访问凭据时无需直接重置令牌。遇到 `credential_store_error` 时检查系统凭据服务。遇到 `credential_missing` 或 `authorization_rejected` 时核对当前 Joplin 配置和本机令牌。遇到 `api_error` 时检查 Web Clipper 的 API 响应。确需换令牌时，在本机项目目录运行 `.venv\Scripts\python.exe -m keyring set joplin_mcp token`，然后重新安装。令牌不要发进聊天、工单或 Git。
- **写入弹窗无法打开**　确认使用当前 Windows 用户的交互式桌面和含 tkinter 的 Python。写入失败时先核对 Joplin 实际结果。

## 工具清单

| 类别 | MCP 工具 |
| --- | --- |
| 连接和浏览 | `health_check`、`list_notebooks`、`list_notes`、`list_notes_recursive`、`read_notes_batch`、`read_markdown`、`search_notes`、`read_note`、`list_tags`、`note_tags` |
| 附件和链接 | `list_resources`、`read_image`、`read_document`、`pdf_page_image`、`list_links`、`export_resource`、`get_video_info`、`get_video_frame`、`extract_frames` |
| 索引和检索 | `sync_index`、`index_status`、`build_vectors`、`semantic_search`、`related_notes` |
| 整理和预览 | `audit_notebook`、`plan_organization`、`preview_links`、`preview_chat_summary`、`preview_note`、`list_backups`、`preview_restore` |
| 笔记本重组与回滚 | `preview_notebook_changes`、`list_notebook_backups`、`preview_notebook_rollback` |
| 开启写入后增加 | `apply_note`、`apply_batch`、`create_notebook`、`add_tag`、`apply_notebook_changes` |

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
| `START.cmd`、`UPGRADE.cmd`、`manage.py` | Windows 安装、配置、诊断和定时索引 |
| `server.py`、`runtime_config.py` | STDIO 入口、健康检查、文档、标签、配置和服务探测 |
| `joplin_core.py` | Joplin API、附件、差异预览、本地确认与快照 |
| `notebook_changes.py` | 目录变更规划、冲突检测、分步核验和回滚 |
| `access.py`、`matching.py` | 目录范围、完整标识符与正则匹配 |
| `updates.py`、`installer.nsi`、`build_release.py` | 版本检查、Windows 安装器与打包 |
| `knowledge.py` | SQLite 增量索引、OCR、向量检索、关联与分类 |
| `check.py`、`selftest.py`、`tests/` | 协议联调、离线回归测试和合成数据 |

## 许可

[MIT](LICENSE) · 社区独立项目，未获 Joplin 或 OpenAI 官方背书。
