"""Local Tk management console. No network listener or MCP write endpoint."""

import json
import os
import queue
import threading
import time
import webbrowser

import tomlkit

import manage
import runtime_config as cfg
import updates


def installed(raw):
    entry = manage.tomllib.loads(raw.decode("utf-8-sig")).get("mcp_servers", {}).get("joplin", {})
    args = entry.get("args") or []
    if (
        entry.get("url")
        or entry.get("command") != str(manage.PY)
        or len(args) != 2
        or args[0] != str(manage.HERE / "server.py")
        or args[1] not in ("--read-only", "--write")
    ):
        raise ValueError("请在当前版本的 START.cmd 选择 1 或 2 完成配置。")
    return entry


def save(raw, mode, minutes, seconds, write):
    import index_worker as iw

    entry = installed(raw)
    env = {
        iw.MODE: mode.strip().lower(),
        iw.INTERVAL: str(minutes).strip(),
        cfg.CONFIRM_KEY: str(seconds).strip(),
        cfg.WRITE_FLAG: str(int(write)),
    }
    iw.settings(env)
    cfg.confirmation_seconds(env)
    args = [entry["args"][0], "--write" if write else "--read-only"]
    section = tomlkit.dumps({"mcp_servers": {"joplin": {"env": env, "args": args}}})
    manage.update_config(manage.CFG, section, expected=raw)


def read_progress(path):
    try:
        if path.stat().st_size > 8192:
            return {}
        data = json.loads(path.read_text(encoding="utf8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def diagnostics():
    import server

    data = server.diagnostics()
    status = server.k.index_status() if data["joplin"] else {"folders": []}
    model = data["ollama"]
    notes = sum(row["notes"] for row in status["folders"])
    vectors = sum(row["pending_vectors"] for row in status["folders"])
    path = server.k.DB
    size = path.stat().st_size if path.exists() else 0
    return [
        "已连接" if data["joplin"] else "未连接",
        f"{notes:,} 篇" if data["joplin"] else "—",
        f"{size / 1048576:.2f} MB",
        "已就绪" if model["installed"] else ("缺少模型" if model["reachable"] else "离线"),
        data["tesseract_languages"] or "仅 Joplin",
        f"{vectors:,} 块" if data["joplin"] else "—",
    ], data["connection_detail"] or data["connection"]


class Dashboard:
    def __init__(self, root, raw, probe=True):
        import tkinter as tk
        from tkinter import ttk

        import index_worker as iw

        self.root = root
        self.raw = raw
        opts = installed(raw)
        env = opts.get("env", {})
        self.events = queue.Queue()
        self.busy = False
        self.job = None
        root.title("Joplin MCP · 本地管理")
        root.geometry("820x650")
        root.minsize(740, 590)
        root.configure(bg="#f1f5fa")
        font = "Microsoft YaHei UI" if os.name == "nt" else "sans-serif"
        root.option_add("*Font", (font, 10))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TNotebook", background="#f1f5fa", borderwidth=0)
        style.configure(
            "TNotebook.Tab", padding=(20, 8), foreground="#48617a", background="#e5edf7"
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", "white")],
            foreground=[("selected", "#135db1")],
        )
        style.configure("TButton", padding=(12, 6), background="#eef4fa", foreground="#173c60")
        style.configure("Primary.TButton", foreground="white", background="#1563bc")
        style.map("Primary.TButton", background=[("active", "#124988")])
        style.configure("TProgressbar", background="#128c83", troughcolor="#ebf1f7")

        def label(parent, text, sz=10, bold=False, fg="#173759", bg="white", **kw):
            return tk.Label(
                parent,
                text=text,
                font=(font, sz, "bold" if bold else "normal"),
                bg=bg,
                fg=fg,
                anchor="w",
                **kw,
            )

        head = tk.Frame(root, bg="#112e50", padx=26, pady=14)
        head.pack(fill="x")
        label(head, "Joplin MCP", 18, True, "white", "#112e50").pack(side="left")
        label(head, "本地管理   /   v" + cfg.VERSION, 10, False, "#bedcf7", "#112e50").pack(
            side="left", padx=14
        )
        state = (
            "已禁用"
            if not opts.get("enabled", True)
            else ("逐次确认写入" if opts["args"][1] == "--write" else "只读")
        )
        self.access = tk.StringVar(value="当前配置  ·  " + state)
        label(head, "", 10, True, "#8aead7", "#112e50", textvariable=self.access).pack(side="right")
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=22, pady=(18, 8))

        def tab(title):
            panel = tk.Frame(self.tabs, bg="white", padx=22, pady=14)
            self.tabs.add(panel, text=title)
            return panel

        home = tab("概览")
        settings = tab("索引与权限")
        log = tab("运行记录")
        self.status = tk.StringVar(value="就绪")
        label(root, "", fg="#516880", bg="#f1f5fa", textvariable=self.status).pack(
            fill="x", padx=24, pady=(0, 12)
        )
        grid = tk.Frame(home, bg="white")
        grid.pack(fill="x")
        self.values = []
        for i, key in enumerate(
            ["Web Clipper", "可见索引", "数据库大小", "Ollama · BGE-M3", "OCR 配置", "待生成向量"]
        ):
            grid.columnconfigure(i % 3, weight=1, uniform="card")
            card = tk.Frame(grid, bg="#f2f6fb", padx=12, pady=8)
            card.grid(row=i // 3, column=i % 3, sticky="ew", padx=4, pady=4)
            label(card, key, 9, False, "#536d89", "#f2f6fb").pack(fill="x")
            value = tk.StringVar(value="—")
            self.values.append(value)
            label(card, "", 13, True, bg="#f2f6fb", textvariable=value).pack(fill="x")
        label(home, "本地索引进度", 11, True).pack(fill="x", pady=(15, 4))
        self.progress = ttk.Progressbar(home, maximum=100)
        self.progress.pack(fill="x", pady=4)
        self.detail = tk.StringVar(value="暂无扫描记录")
        label(
            home, "", textvariable=self.detail, fg="#48617a", wraplength=650, justify="left"
        ).pack(fill="x", pady=6)
        bar = tk.Frame(home, bg="white")
        bar.pack(fill="x", pady=8)
        for title, fn in [
            ("刷新诊断", self.refresh),
            ("立即扫描", self.scan),
            ("停止扫描", self.stop),
            ("检查更新", self.check),
        ]:
            ttk.Button(bar, text=title, command=fn).pack(side="left", padx=3)
        label(
            home, "扫描使用已保存的范围。关闭自动索引时可在设置中选择范围。", 9, fg="#536d89"
        ).pack(fill="x")
        self.mode = tk.StringVar(value=env.get(iw.MODE, "0"))
        self.minutes = tk.StringVar(value=env.get(iw.INTERVAL, "30"))
        self.seconds = tk.StringVar(value=env.get(cfg.CONFIRM_KEY, "150"))
        self.write = tk.BooleanVar(value=opts["args"][1] == "--write")
        label(settings, "自动增量索引", 12, True).pack(fill="x")
        label(
            settings, "0 关闭，all 表示全部可见目录。也可输入笔记本 ID，多个用英文逗号分隔。", 9
        ).pack(fill="x", pady=5)
        self.selector = ttk.Combobox(settings, textvariable=self.mode, values=("0", "all"))
        self.selector.pack(fill="x", pady=4)
        ttk.Button(settings, text="从目录选择…", command=self.choose).pack(anchor="w", pady=4)
        for title, var, low, high in [
            ("扫描间隔（分钟，1–1440）", self.minutes, 1, 1440),
            ("写入确认时限（秒，30–300）", self.seconds, 30, 300),
        ]:
            row = tk.Frame(settings, bg="white")
            row.pack(fill="x", pady=5)
            label(row, title).pack(side="left")
            ttk.Spinbox(row, from_=low, to=high, textvariable=var, width=9).pack(side="right")
        tk.Checkbutton(
            settings,
            text="启用写入工具，每次提交仍须本人确认",
            variable=self.write,
            bg="white",
            activebackground="white",
        ).pack(anchor="w", pady=6)
        label(
            settings,
            "索引含子目录，正文和 OCR 文本保存在本机。停用后保留缓存。\n保存前会备份配置，重启客户端后生效。",
            9,
            fg="#526a82",
            justify="left",
        ).pack(fill="x", pady=6)
        ttk.Button(settings, text="保存配置", style="Primary.TButton", command=self.commit).pack(
            anchor="e"
        )
        label(log, "本次会话 · 仅记录状态和错误类型", 11, True).pack(fill="x")
        self.history = tk.Text(
            log,
            wrap="word",
            state="disabled",
            bg="#f3f7fb",
            fg="#173759",
            relief="flat",
            padx=12,
            pady=12,
        )
        self.history.pack(fill="both", expand=True, pady=10)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll()
        if probe:
            self.refresh()

    def record(self, message):
        self.status.set(message)
        self.history.configure(state="normal")
        self.history.insert("end", time.strftime("%H:%M:%S  ") + message + "\n")
        self.history.see("end")
        self.history.configure(state="disabled")

    def run(self, title, fn, done):
        if self.busy:
            self.record("已有任务运行中，请稍候")
            return
        self.busy = True
        self.record(title + "…")

        def work():
            try:
                self.events.put((done, fn(), None))
            except Exception as exc:
                self.events.put((done, None, type(exc).__name__))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        try:
            done, value, error = self.events.get_nowait()
            self.busy = False
            if error:
                self.record("操作失败 · " + error + "，请检查连接和配置")
            else:
                done(value)
        except queue.Empty:
            pass
        try:
            data = (
                self.job.snapshot()
                if self.job
                else read_progress(cfg.local_data_dir() / "notes.progress.json")
            )
            if data:
                p = data.get("progress") or {}
                state = {
                    "running": "扫描中",
                    "ok": "已完成",
                    "error": "出错",
                    "busy": "其他进程正在扫描",
                    "partial": "部分失败",
                    "stopped": "已停止",
                }.get(data.get("state"), "等待")
                total = p.get("total", 0)
                n = p.get("completed", 0)
                self.progress["value"] = 100 * n / max(1, total)
                stamp = time.strftime(
                    "%m-%d %H:%M:%S", time.localtime(data.get("observed", time.time()))
                )
                self.detail.set(
                    f"{stamp}  ·  {state}    目录 {n}/{total}    更新 {p.get('updated', 0)} 篇    笔记失败 {p.get('failed', 0)}    目录失败 {data.get('folder_errors', 0)}"
                )
        except (TypeError, ValueError, AttributeError, OverflowError, OSError):
            self.detail.set("无法读取扫描记录")
        self.root.after(600, self.poll)

    def refresh(self):
        def done(result):
            for field, text in zip(self.values, result[0]):
                field.set(text)
            self.record("诊断完成 · " + result[1])

        self.run("检查本地服务", diagnostics, done)

    def choose(self):
        import tkinter as tk
        from tkinter import ttk

        import joplin_core as j

        def done(books):
            dialog = tk.Toplevel(self.root)
            dialog.title("选择笔记本 · 包含下级目录")
            box = tk.Listbox(
                dialog, selectmode="multiple", width=65, height=16, exportselection=False
            )
            box.pack(fill="both", expand=True, padx=12, pady=12)
            for i, b in enumerate(books):
                box.insert("end", b["path"])
                if b["id"] in self.mode.get().split(","):
                    box.selection_set(i)

            def use():
                ids = [books[i]["id"] for i in box.curselection()]
                if ids:
                    self.mode.set(",".join(ids))
                    dialog.destroy()

            ttk.Button(dialog, text="使用所选目录", command=use).pack(pady=10)
            dialog.transient(self.root)
            dialog.grab_set()
            self.record("已加载可见目录")

        self.run("读取目录", j.list_notebooks, done)

    def commit(self):
        from tkinter import messagebox

        import index_worker as iw

        if self.busy:
            self.record("请等待当前任务结束后保存")
            return
        values = (self.mode.get(), self.minutes.get(), self.seconds.get(), self.write.get())
        try:
            mode, roots, minutes = iw.settings({iw.MODE: values[0], iw.INTERVAL: values[1]})
            seconds = cfg.confirmation_seconds({cfg.CONFIRM_KEY: values[2]})
            scope = {
                "0": "关闭",
                "all": "全部可见目录",
                "selected": f"指定的 {len(roots)} 个目录及子目录",
            }[mode]
            access = "启用写入，逐次确认" if values[3] else "只读"
            if not messagebox.askyesno(
                "核对配置",
                f"索引范围  {scope}\n间隔  {minutes} 分钟\n权限  {access}\n确认时限  {seconds} 秒\n\n保存并备份现有配置？",
                default="no",
                parent=self.root,
            ):
                return
            save(self.raw, *values)
            self.raw = manage.CFG.read_bytes()
            self.access.set(
                "已保存  ·  "
                + ("已禁用" if not installed(self.raw).get("enabled", True) else access)
            )
            self.record("已保存。请重启客户端及管理器以加载新配置。")
        except (ValueError, OSError, RuntimeError) as exc:
            messagebox.showerror(
                "未保存",
                str(exc) if isinstance(exc, ValueError) else "配置写入失败，请检查文件权限。",
                parent=self.root,
            )

    def scan(self):
        from tkinter import messagebox

        import index_worker as iw

        if self.busy:
            return
        if not manage.CFG.is_file() or self.raw != manage.CFG.read_bytes():
            self.record("配置已有变化，请重新打开管理器")
            return
        self.job = iw.Worker(installed(self.raw).get("env", {}), publish=True)
        if self.job.mode not in ("all", "selected"):
            self.job = None
            self.record("请先在索引与权限中保存有效扫描范围")
            return
        if not messagebox.askyesno(
            "立即扫描",
            "按已保存的范围更新本机缓存，不生成向量或写回笔记。",
            default="no",
            parent=self.root,
        ):
            self.job = None
            return

        def done(data):
            result = data.get("last_result", {})
            self.record(
                f"扫描结束 · {data['state']} · 更新 {result.get('updated', 0)} 篇 · 清理 {result.get('removed', 0)} 篇"
            )
            self.job = None
            self.refresh()

        def work():
            self.job.cycle()
            return self.job.snapshot()

        self.run("更新本机索引", work, done)

    def stop(self):
        if self.job and self.busy:
            self.job.stop.set()
            self.record("当前批次完成后停止本窗口的扫描")

    def close(self):
        self.stop()
        self.root.destroy()

    def check(self):
        from tkinter import messagebox

        def done(tag):
            self.record("发现新版本 " + tag if tag else "当前已是最新正式版")
            if tag and messagebox.askyesno(
                "发现新版本", f"前往 GitHub 查看 {tag} ？", parent=self.root
            ):
                webbrowser.open(updates.URL)

        self.run("查询 GitHub 正式版本", updates.latest, done)


def main():
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    try:
        raw = manage.CFG.read_bytes()
        manage.apply_environment(installed(raw))
        Dashboard(root, raw)
        root.deiconify()
        root.mainloop()
    except Exception as exc:
        messagebox.showerror(
            "管理器未启动",
            f"请用 START.cmd 选 1 或 2 安装或修复当前版本。\n{type(exc).__name__}",
            parent=root,
        )
        root.destroy()


if __name__ == "__main__":
    main()
