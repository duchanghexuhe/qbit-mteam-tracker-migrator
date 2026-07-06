#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from tkinter import BooleanVar, StringVar, Tk, filedialog, messagebox
from tkinter import scrolledtext, ttk
from urllib.parse import urlparse

import yaml


SCRIPT_DIR = Path(__file__).resolve().parent
MIGRATOR = SCRIPT_DIR / "migrator.py"
MODE_LABELS = {
    "扫描": "scan",
    "迁移": "migrate",
    "回滚": "rollback",
}


class MigratorGui:
    def __init__(self, root: Tk):
        self.root = root
        self.root.title("qBittorrent M-Team Tracker 迁移工具")
        self.root.geometry("980x720")
        self.root.minsize(860, 620)

        default_config = SCRIPT_DIR / "config.yaml"
        if not default_config.exists():
            default_config = SCRIPT_DIR / "config.example.yaml"

        self.config: dict = {}
        self.config_path = StringVar(value=str(default_config))
        self.rollback_path = StringVar(value="")
        self.mode_label = StringVar(value="扫描")
        self.limit = StringVar(value="1")
        self.execute = BooleanVar(value=False)
        self.command_preview = StringVar(value="")
        self.status = StringVar(value="就绪")

        self.qb_url = StringVar()
        self.qb_username = StringVar()
        self.qb_password = StringVar()
        self.qb_timeout = StringVar(value="20")
        self.category_filter = StringVar()
        self.tag_filter = StringVar()
        self.allow_first_match = BooleanVar(value=False)
        self.config_dry_run = BooleanVar(value=True)
        self.config_limit = StringVar(value="1")
        self.reannounce_after_change = BooleanVar(value=True)
        self.prevent_duplicate_tracker = BooleanVar(value=True)
        self.output_dir = StringVar(value="./output")
        self.rule_name = StringVar()
        self.rule_contains = StringVar()
        self.rule_regex = StringVar()
        self.rule_target = StringVar()

        self.output_queue: queue.Queue[tuple[str, str | int | None]] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None
        self.worker: threading.Thread | None = None
        self.after_run_action: str | None = None

        self._build()
        self._bind()
        self._load_config_from_path(show_error=False)
        self._refresh_state()
        self.root.after(100, self._drain_output_queue)

    def _build(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        path_bar = ttk.Frame(self.root, padding=12)
        path_bar.grid(row=0, column=0, sticky="ew")
        path_bar.columnconfigure(1, weight=1)

        ttk.Label(path_bar, text="配置文件").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(path_bar, textvariable=self.config_path).grid(row=0, column=1, sticky="ew")
        ttk.Button(path_bar, text="浏览", command=self._browse_config).grid(row=0, column=2, padx=(8, 0))
        ttk.Button(path_bar, text="读取", command=lambda: self._load_config_from_path(True)).grid(
            row=0, column=3, padx=(8, 0)
        )
        ttk.Button(path_bar, text="保存", command=self._save_config).grid(row=0, column=4, padx=(8, 0))
        ttk.Button(path_bar, text="另存为", command=self._save_config_as).grid(row=0, column=5, padx=(8, 0))

        self.main_tabs = ttk.Notebook(self.root)
        self.main_tabs.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

        self.run_tab = ttk.Frame(self.main_tabs, padding=10)
        self.config_tab = ttk.Frame(self.main_tabs, padding=10)
        self.main_tabs.add(self.run_tab, text="运行")
        self.main_tabs.add(self.config_tab, text="配置")

        self._build_run_tab()
        self._build_config_tab()

        status_bar = ttk.Frame(self.root, padding=(12, 0, 12, 10))
        status_bar.grid(row=2, column=0, sticky="ew")
        status_bar.columnconfigure(0, weight=1)
        ttk.Label(status_bar, textvariable=self.status).grid(row=0, column=0, sticky="w")

    def _build_run_tab(self) -> None:
        self.run_tab.columnconfigure(1, weight=1)
        self.run_tab.rowconfigure(5, weight=1)

        ttk.Label(self.run_tab, text="运行模式").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        self.mode_box = ttk.Combobox(
            self.run_tab,
            textvariable=self.mode_label,
            values=tuple(MODE_LABELS.keys()),
            state="readonly",
            width=16,
        )
        self.mode_box.grid(row=0, column=1, sticky="w", pady=4)

        ttk.Label(self.run_tab, text="处理数量").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        self.limit_box = ttk.Combobox(
            self.run_tab,
            textvariable=self.limit,
            values=("0", "1", "10", "all"),
            width=16,
        )
        self.limit_box.grid(row=1, column=1, sticky="w", pady=4)

        self.execute_check = ttk.Checkbutton(
            self.run_tab,
            text="真实执行修改",
            variable=self.execute,
            command=self._refresh_state,
        )
        self.execute_check.grid(row=1, column=1, sticky="w", padx=(150, 0), pady=4)

        ttk.Label(self.run_tab, text="回滚文件").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        self.rollback_entry = ttk.Entry(self.run_tab, textvariable=self.rollback_path)
        self.rollback_entry.grid(row=2, column=1, sticky="ew", pady=4)
        self.rollback_button = ttk.Button(self.run_tab, text="浏览", command=self._browse_rollback)
        self.rollback_button.grid(row=2, column=2, padx=(8, 0), pady=4)

        ttk.Label(self.run_tab, text="执行命令").grid(row=3, column=0, sticky="nw", padx=(0, 8), pady=4)
        command_label = ttk.Label(self.run_tab, textvariable=self.command_preview, wraplength=760)
        command_label.grid(row=3, column=1, columnspan=2, sticky="ew", pady=4)

        actions = ttk.Frame(self.run_tab)
        actions.grid(row=4, column=1, columnspan=2, sticky="e", pady=(8, 8))
        self.run_button = ttk.Button(actions, text="运行", command=self._run)
        self.run_button.grid(row=0, column=0, padx=(0, 8))
        self.stop_button = ttk.Button(actions, text="停止", command=self._stop, state="disabled")
        self.stop_button.grid(row=0, column=1, padx=(0, 8))
        self.auto_scan_button = ttk.Button(actions, text="一键扫描并导入规则", command=self._auto_scan_and_import)
        self.auto_scan_button.grid(row=0, column=2, padx=(0, 8))
        ttk.Button(actions, text="清空输出", command=self._clear_output).grid(row=0, column=3)

        self.output = scrolledtext.ScrolledText(self.run_tab, wrap="word", height=18)
        self.output.grid(row=5, column=0, columnspan=3, sticky="nsew")
        self.output.configure(font=("Consolas", 10))

    def _build_config_tab(self) -> None:
        self.config_tab.columnconfigure(0, weight=1)
        self.config_tab.rowconfigure(0, weight=1)

        tabs = ttk.Notebook(self.config_tab)
        tabs.grid(row=0, column=0, sticky="nsew")

        basic = ttk.Frame(tabs, padding=10)
        rules = ttk.Frame(tabs, padding=10)
        safety = ttk.Frame(tabs, padding=10)
        tabs.add(basic, text="基础")
        tabs.add(rules, text="规则")
        tabs.add(safety, text="安全与输出")

        self._build_basic_config_tab(basic)
        self._build_rules_config_tab(rules)
        self._build_safety_config_tab(safety)

    def _build_basic_config_tab(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(7, weight=1)

        ttk.Label(tab, text="qB WebUI 地址").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tab, textvariable=self.qb_url).grid(row=0, column=1, sticky="ew", pady=4)

        ttk.Label(tab, text="用户名").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tab, textvariable=self.qb_username).grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(tab, text="密码").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tab, textvariable=self.qb_password, show="*").grid(row=2, column=1, sticky="ew", pady=4)

        ttk.Label(tab, text="超时秒数").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tab, textvariable=self.qb_timeout, width=18).grid(row=3, column=1, sticky="w", pady=4)

        ttk.Label(tab, text="分类过滤").grid(row=4, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tab, textvariable=self.category_filter).grid(row=4, column=1, sticky="ew", pady=4)

        ttk.Label(tab, text="标签过滤").grid(row=5, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tab, textvariable=self.tag_filter).grid(row=5, column=1, sticky="ew", pady=4)

        ttk.Label(tab, text="Tracker 关键词，每行一个").grid(row=6, column=0, sticky="nw", padx=(0, 8), pady=4)
        self.tracker_keywords_text = scrolledtext.ScrolledText(tab, wrap="word", height=7)
        self.tracker_keywords_text.grid(row=6, column=1, sticky="nsew", pady=4)

        hint = (
            "分类/标签留空表示不过滤。多个分类或标签可每行一个，也可用英文逗号分隔。"
        )
        ttk.Label(tab, text=hint, foreground="#555").grid(row=7, column=1, sticky="nw", pady=(6, 0))

    def _build_rules_config_tab(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(0, weight=1)
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(1, weight=1)
        tab.rowconfigure(4, weight=1)

        identity_hint = (
            "旧 key 不需要手填。工具会在扫描和迁移时自动从 M-Team tracker URL 的 "
            "passkey/authkey/token/key 等参数中识别。"
        )
        ttk.Label(tab, text=identity_hint, foreground="#555", wraplength=820).grid(
            row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8)
        )

        ttk.Label(tab, text="新 Tracker URL，格式：key=url，每行一个").grid(row=1, column=0, sticky="w", pady=(0, 4))
        self.new_trackers_text = scrolledtext.ScrolledText(tab, wrap="word", height=8)
        self.new_trackers_text.grid(row=2, column=0, columnspan=2, sticky="nsew")
        self.new_trackers_text.bind("<FocusOut>", lambda _event: self._refresh_rule_target_values())

        rule_header = ttk.Frame(tab)
        rule_header.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        rule_header.columnconfigure(0, weight=1)
        ttk.Label(rule_header, text="替换规则").grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(tab, text="多条规则命中时使用第一条", variable=self.allow_first_match).grid(
            row=3, column=1, sticky="e", pady=(10, 4)
        )

        rule_area = ttk.Frame(tab)
        rule_area.grid(row=4, column=0, columnspan=2, sticky="nsew")
        rule_area.columnconfigure(0, weight=1)
        rule_area.rowconfigure(0, weight=1)

        columns = ("name", "contains", "regex", "target")
        self.rules_tree = ttk.Treeview(rule_area, columns=columns, show="headings", height=8, selectmode="browse")
        self.rules_tree.heading("name", text="名称")
        self.rules_tree.heading("contains", text="URL 包含文本")
        self.rules_tree.heading("regex", text="正则")
        self.rules_tree.heading("target", text="目标新 tracker key")
        self.rules_tree.column("name", width=210, stretch=True)
        self.rules_tree.column("contains", width=260, stretch=True)
        self.rules_tree.column("regex", width=220, stretch=True)
        self.rules_tree.column("target", width=160, stretch=False)
        self.rules_tree.grid(row=0, column=0, sticky="nsew")
        self.rules_tree.bind("<<TreeviewSelect>>", lambda _event: self._load_selected_rule())

        scrollbar = ttk.Scrollbar(rule_area, orient="vertical", command=self.rules_tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.rules_tree.configure(yscrollcommand=scrollbar.set)

        editor = ttk.Frame(rule_area)
        editor.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        editor.columnconfigure(1, weight=1)
        editor.columnconfigure(3, weight=1)

        ttk.Label(editor, text="名称").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(editor, textvariable=self.rule_name).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(editor, text="目标").grid(row=0, column=2, sticky="w", padx=(10, 6), pady=3)
        self.rule_target_box = ttk.Combobox(editor, textvariable=self.rule_target, values=(), width=24)
        self.rule_target_box.grid(row=0, column=3, sticky="ew", pady=3)

        ttk.Label(editor, text="包含文本").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(editor, textvariable=self.rule_contains).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(editor, text="正则").grid(row=1, column=2, sticky="w", padx=(10, 6), pady=3)
        ttk.Entry(editor, textvariable=self.rule_regex).grid(row=1, column=3, sticky="ew", pady=3)

        buttons = ttk.Frame(editor)
        buttons.grid(row=2, column=1, columnspan=3, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="添加", command=self._add_rule).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(buttons, text="更新选中", command=self._update_rule).grid(row=0, column=1, padx=(0, 6))
        ttk.Button(buttons, text="删除选中", command=self._delete_rule).grid(row=0, column=2, padx=(0, 6))
        ttk.Button(buttons, text="从扫描报告导入", command=self._import_rules_from_scan_report).grid(
            row=0, column=3, padx=(0, 6)
        )
        ttk.Button(buttons, text="清空输入", command=self._clear_rule_inputs).grid(row=0, column=4)

        hint = (
            "通常只填“包含文本”和“目标”即可。例如扫描报告里旧 tracker 主机是 "
            "tracker-old-1.example.com，就填 tracker-old-1 或完整主机名。正则可留空。"
        )
        ttk.Label(tab, text=hint, foreground="#555", wraplength=820).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )

    def _build_safety_config_tab(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(1, weight=1)

        ttk.Checkbutton(tab, text="配置默认 dry-run", variable=self.config_dry_run).grid(
            row=0, column=1, sticky="w", pady=4
        )
        ttk.Checkbutton(tab, text="修改后尝试 reannounce", variable=self.reannounce_after_change).grid(
            row=1, column=1, sticky="w", pady=4
        )
        ttk.Checkbutton(tab, text="防止重复 tracker", variable=self.prevent_duplicate_tracker).grid(
            row=2, column=1, sticky="w", pady=4
        )

        ttk.Label(tab, text="配置默认 limit").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Combobox(tab, textvariable=self.config_limit, values=("0", "1", "10", "all"), width=16).grid(
            row=3, column=1, sticky="w", pady=4
        )

        ttk.Label(tab, text="输出目录").grid(row=4, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tab, textvariable=self.output_dir).grid(row=4, column=1, sticky="ew", pady=4)
        ttk.Button(tab, text="浏览", command=self._browse_output_dir).grid(row=4, column=2, padx=(8, 0), pady=4)

        hint = (
            "说明：运行页的“真实执行修改”只影响本次点击运行；这里的 dry-run 是写入 config.yaml 的默认值。"
        )
        ttk.Label(tab, text=hint, foreground="#555").grid(row=5, column=1, sticky="w", pady=(10, 0))

    def _bind(self) -> None:
        self.mode_label.trace_add("write", lambda *_: self._refresh_state())
        self.limit.trace_add("write", lambda *_: self._refresh_command_preview())
        self.config_path.trace_add("write", lambda *_: self._refresh_command_preview())
        self.rollback_path.trace_add("write", lambda *_: self._refresh_command_preview())
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _browse_config(self) -> None:
        path = filedialog.askopenfilename(
            title="选择配置文件",
            initialdir=str(SCRIPT_DIR),
            filetypes=(("YAML 文件", "*.yaml *.yml"), ("所有文件", "*.*")),
        )
        if path:
            self.config_path.set(path)
            self._load_config_from_path(show_error=True)

    def _browse_rollback(self) -> None:
        path = filedialog.askopenfilename(
            title="选择回滚 JSON 文件",
            initialdir=str(SCRIPT_DIR / "output"),
            filetypes=(("JSON 文件", "*.json"), ("所有文件", "*.*")),
        )
        if path:
            self.rollback_path.set(path)

    def _browse_output_dir(self) -> None:
        path = filedialog.askdirectory(
            title="选择输出目录",
            initialdir=str(SCRIPT_DIR),
        )
        if path:
            self.output_dir.set(path)

    def _load_config_from_path(self, show_error: bool) -> None:
        path = Path(self.config_path.get().strip())
        if not path.exists():
            if show_error:
                messagebox.showerror("配置文件不存在", f"找不到配置文件：\n{path}")
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = yaml.safe_load(fh) or {}
            if not isinstance(loaded, dict):
                raise ValueError("YAML 根节点必须是对象")
            self.config = loaded
            self._fill_config_form(loaded)
            self.status.set(f"已读取配置：{path.name}")
        except Exception as exc:
            if show_error:
                messagebox.showerror("读取配置失败", str(exc))

    def _fill_config_form(self, config: dict) -> None:
        qb = config.get("qbittorrent") or {}
        filters = config.get("filters") or {}
        safety = config.get("safety") or {}
        output = config.get("output") or {}

        self.qb_url.set(str(qb.get("url") or ""))
        self.qb_username.set(str(qb.get("username") or ""))
        self.qb_password.set(str(qb.get("password") or ""))
        self.qb_timeout.set(str(qb.get("timeout_seconds") or 20))
        self.category_filter.set(join_nullable(filters.get("category_filter")))
        self.tag_filter.set(join_nullable(filters.get("tag_filter")))
        self.allow_first_match.set(bool(config.get("allow_first_match", False)))
        self.config_dry_run.set(bool(safety.get("dry_run", True)))
        self.config_limit.set(str(safety.get("limit", 1)))
        self.reannounce_after_change.set(bool(safety.get("reannounce_after_change", True)))
        self.prevent_duplicate_tracker.set(bool(safety.get("prevent_duplicate_tracker", True)))
        self.output_dir.set(str(output.get("output_dir") or "./output"))
        self.limit.set(str(safety.get("limit", 1)))

        set_text(self.tracker_keywords_text, "\n".join(as_string_list(filters.get("tracker_keywords")) or ["m-team"]))
        set_text(self.new_trackers_text, dict_to_key_value_text(config.get("new_tracker_urls") or {}))
        self._refresh_rule_target_values()
        self._fill_rules_table(config.get("replacement_rules") or [])

    def _collect_config_from_form(self) -> dict:
        config = dict(self.config)
        config["qbittorrent"] = {
            "url": self.qb_url.get().strip(),
            "username": self.qb_username.get().strip(),
            "password": self.qb_password.get(),
            "timeout_seconds": int_or_default(self.qb_timeout.get(), 20),
        }
        config["filters"] = {
            "tracker_keywords": text_to_lines(self.tracker_keywords_text) or ["m-team"],
            "category_filter": nullable_list_or_string(self.category_filter.get()),
            "tag_filter": nullable_list_or_string(self.tag_filter.get()),
        }
        config["old_identity_values"] = as_string_list(config.get("old_identity_values"))
        config["identity_detection"] = {
            "enabled": True,
            "query_keys": [
                "passkey",
                "pass_key",
                "authkey",
                "auth_key",
                "token",
                "key",
                "announce_key",
            ],
            "regex_patterns": as_string_list((config.get("identity_detection") or {}).get("regex_patterns")),
        }
        config["new_tracker_urls"] = key_value_text_to_dict(self.new_trackers_text)
        config["replacement_rules"] = self._rules_from_table()
        config["default_action_for_unmatched_mteam_tracker"] = config.get(
            "default_action_for_unmatched_mteam_tracker", "skip"
        )
        config["allow_first_match"] = bool(self.allow_first_match.get())
        config["safety"] = {
            "dry_run": bool(self.config_dry_run.get()),
            "limit": parse_limit_value(self.config_limit.get()),
            "reannounce_after_change": bool(self.reannounce_after_change.get()),
            "prevent_duplicate_tracker": bool(self.prevent_duplicate_tracker.get()),
        }
        config["output"] = {"output_dir": self.output_dir.get().strip() or "./output"}
        return config

    def _save_config(self) -> None:
        path = Path(self.config_path.get().strip())
        if path.name == "config.example.yaml":
            confirmed = messagebox.askyesno(
                "建议另存为",
                "当前选择的是 config.example.yaml。通常应另存为 config.yaml，避免覆盖示例文件。\n\n是否现在另存为？",
            )
            if confirmed:
                self._save_config_as()
                return
        self._write_config(path)

    def _save_config_as(self) -> None:
        path = filedialog.asksaveasfilename(
            title="保存配置文件",
            initialdir=str(SCRIPT_DIR),
            initialfile="config.yaml",
            defaultextension=".yaml",
            filetypes=(("YAML 文件", "*.yaml *.yml"), ("所有文件", "*.*")),
        )
        if path:
            self.config_path.set(path)
            self._write_config(Path(path))

    def _write_config(self, path: Path) -> None:
        try:
            config = self._collect_config_from_form()
            with open(path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(config, fh, allow_unicode=True, sort_keys=False, default_flow_style=False)
            self.config = config
            self.status.set(f"已保存配置：{path.name}")
            messagebox.showinfo("保存成功", f"配置已保存：\n{path}")
        except Exception as exc:
            messagebox.showerror("保存配置失败", str(exc))

    def _refresh_rule_target_values(self) -> tuple[str, ...]:
        try:
            trackers = key_value_text_to_dict(self.new_trackers_text)
            keys = tuple(trackers.keys())
        except Exception:
            keys = ()
        self.rule_target_box.configure(values=keys)
        if keys and self.rule_target.get() not in keys:
            self.rule_target.set(keys[0])
        return keys

    def _fill_rules_table(self, rules: list[dict]) -> None:
        for item_id in self.rules_tree.get_children():
            self.rules_tree.delete(item_id)
        for rule in rules:
            self.rules_tree.insert(
                "",
                "end",
                values=(
                    str(rule.get("name") or ""),
                    "; ".join(as_string_list(rule.get("match_contains"))),
                    str(rule.get("match_regex") or ""),
                    str(rule.get("target_new_tracker_key") or ""),
                ),
            )
        self._clear_rule_inputs()

    def _rules_from_table(self) -> list[dict]:
        rules = []
        for index, item_id in enumerate(self.rules_tree.get_children(), start=1):
            name, contains, regex, target = self.rules_tree.item(item_id, "values")
            name = str(name).strip()
            target = str(target).strip()
            contains_values = split_contains_values(str(contains))
            regex = str(regex).strip()
            if not target:
                raise ValueError(f"第 {index} 条替换规则缺少目标 tracker key")
            if not contains_values and not regex:
                raise ValueError(f"第 {index} 条替换规则需要填写包含文本或正则")
            rule = {
                "name": name or f"rule {index}",
                "target_new_tracker_key": target,
            }
            if contains_values:
                rule["match_contains"] = contains_values
            if regex:
                rule["match_regex"] = regex
            rules.append(rule)
        return rules

    def _load_selected_rule(self) -> None:
        selected = self.rules_tree.selection()
        if not selected:
            return
        name, contains, regex, target = self.rules_tree.item(selected[0], "values")
        self.rule_name.set(str(name))
        self.rule_contains.set(str(contains))
        self.rule_regex.set(str(regex))
        self.rule_target.set(str(target))

    def _add_rule(self) -> None:
        values = self._rule_input_values()
        if values is None:
            return
        self.rules_tree.insert("", "end", values=values)
        self._clear_rule_inputs()

    def _update_rule(self) -> None:
        selected = self.rules_tree.selection()
        if not selected:
            messagebox.showerror("未选择规则", "请先在表格中选择一条规则。")
            return
        values = self._rule_input_values()
        if values is None:
            return
        self.rules_tree.item(selected[0], values=values)

    def _delete_rule(self) -> None:
        selected = self.rules_tree.selection()
        if not selected:
            return
        self.rules_tree.delete(selected[0])
        self._clear_rule_inputs()

    def _import_rules_from_scan_report(self) -> None:
        self._refresh_rule_target_values()
        if not self.rule_target.get().strip():
            messagebox.showerror("缺少目标", "请先在“新 Tracker URL”里填写至少一个 key=url。")
            return

        path = filedialog.askopenfilename(
            title="选择扫描报告",
            initialdir=str(SCRIPT_DIR / "output"),
            filetypes=(("扫描报告", "*.json *.csv"), ("所有文件", "*.*")),
        )
        if not path:
            return

        try:
            rows = load_scan_report_rows(Path(path))
            imported = self._import_rules_from_rows(rows)
            self.status.set(f"已从扫描报告导入 {imported} 条规则")
            if imported == 0:
                messagebox.showinfo("没有导入规则", "扫描报告中没有找到可导入的 M-Team 旧 tracker 分组。")
        except Exception as exc:
            messagebox.showerror("导入扫描报告失败", str(exc))

    def _import_rules_from_rows(self, rows: list[dict]) -> int:
        target_keys = self._refresh_rule_target_values()
        if not target_keys:
            raise ValueError("请先在“新 Tracker URL”里填写至少一个 key=url")
        trackers = key_value_text_to_dict(self.new_trackers_text)
        existing_contains = {
            str(self.rules_tree.item(item_id, "values")[1]).strip()
            for item_id in self.rules_tree.get_children()
        }
        imported = 0
        for row in rows:
            if not scan_row_should_import(row):
                continue
            contains = str(row.get("normalized_host") or "").strip()
            if not contains:
                contains = str(row.get("tracker_url") or "").strip()
            if not contains or contains in existing_contains:
                continue
            target = choose_target_key_for_scan_row(row, trackers, self.rule_target.get().strip())
            path_part = str(row.get("normalized_path") or "").strip()
            name = f"{contains}{path_part} -> {target}" if path_part else f"{contains} -> {target}"
            self.rules_tree.insert("", "end", values=(name, contains, "", target))
            existing_contains.add(contains)
            imported += 1
        return imported

    def _clear_rule_inputs(self) -> None:
        self.rule_name.set("")
        self.rule_contains.set("")
        self.rule_regex.set("")
        if not self.rule_target.get():
            self._refresh_rule_target_values()

    def _rule_input_values(self) -> tuple[str, str, str, str] | None:
        self._refresh_rule_target_values()
        name = self.rule_name.get().strip()
        contains = self.rule_contains.get().strip()
        regex = self.rule_regex.get().strip()
        target = self.rule_target.get().strip()
        if not target:
            messagebox.showerror("缺少目标", "请选择目标新 tracker key。")
            return None
        if not contains and not regex:
            messagebox.showerror("缺少匹配条件", "请填写 URL 包含文本，或填写正则。")
            return None
        if not name:
            name = f"{contains or regex} -> {target}"
        return name, contains, regex, target

    def _refresh_state(self) -> None:
        mode = self._mode()
        rollback_enabled = mode == "rollback"
        state = "normal" if rollback_enabled else "disabled"
        self.rollback_entry.configure(state=state)
        self.rollback_button.configure(state=state)

        if mode == "scan":
            self.execute_check.configure(state="disabled")
            self.execute.set(False)
        else:
            self.execute_check.configure(state="normal")

        self._refresh_command_preview()

    def _build_command(self) -> list[str]:
        mode = self._mode()
        command = [
            sys.executable,
            str(MIGRATOR),
            mode,
            "--config",
            self.config_path.get().strip(),
        ]

        if mode in {"migrate", "rollback"}:
            command.extend(["--limit", self.limit.get().strip() or "1"])

        if mode == "rollback":
            command.extend(["--rollback-file", self.rollback_path.get().strip()])

        command.append("--execute" if self.execute.get() else "--dry-run")
        return command

    def _mode(self) -> str:
        return MODE_LABELS.get(self.mode_label.get(), "scan")

    def _refresh_command_preview(self) -> None:
        command = self._build_command()
        self.command_preview.set(" ".join(quote_for_preview(part) for part in command))

    def _validate(self) -> bool:
        config = self.config_path.get().strip()
        if not config:
            messagebox.showerror("缺少配置文件", "请选择 config.yaml。")
            return False
        if not Path(config).exists():
            messagebox.showerror("配置文件不存在", f"找不到配置文件：\n{config}")
            return False
        if self._mode() == "rollback":
            rollback = self.rollback_path.get().strip()
            if not rollback:
                messagebox.showerror("缺少回滚文件", "请选择 rollback JSON 文件。")
                return False
            if not Path(rollback).exists():
                messagebox.showerror("回滚文件不存在", f"找不到回滚文件：\n{rollback}")
                return False
        if self.execute.get():
            confirmed = messagebox.askyesno(
                "确认真实执行",
                "将以 --execute 运行，可能会修改 qBittorrent 中的 tracker URL。\n\n确认继续？",
            )
            if not confirmed:
                return False
        return True

    def _auto_scan_and_import(self) -> None:
        if self.process is not None:
            return
        if not self._save_config_for_automation():
            return
        try:
            self._refresh_rule_target_values()
            if not key_value_text_to_dict(self.new_trackers_text):
                messagebox.showerror("缺少新 Tracker", "请先在“配置 -> 规则”里填写新 Tracker URL。")
                return
        except Exception as exc:
            messagebox.showerror("新 Tracker 配置错误", str(exc))
            return

        command = [
            sys.executable,
            str(MIGRATOR),
            "scan",
            "--config",
            self.config_path.get().strip(),
            "--dry-run",
        ]
        self._start_command(command, after_run_action="import_latest_scan")

    def _save_config_for_automation(self) -> bool:
        path = Path(self.config_path.get().strip())
        if path.name == "config.example.yaml":
            target = SCRIPT_DIR / "config.yaml"
            if target.exists():
                confirmed = messagebox.askyesno(
                    "确认覆盖配置",
                    f"一键扫描需要先保存当前配置。\n\n是否覆盖已有文件？\n{target}",
                )
                if not confirmed:
                    return False
            self.config_path.set(str(target))
            return self._write_config_silent(target)
        return self._write_config_silent(path)

    def _write_config_silent(self, path: Path) -> bool:
        try:
            config = self._collect_config_from_form()
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(config, fh, allow_unicode=True, sort_keys=False, default_flow_style=False)
            self.config = config
            self.status.set(f"已保存配置：{path.name}")
            return True
        except Exception as exc:
            messagebox.showerror("保存配置失败", str(exc))
            return False

    def _run(self) -> None:
        if self.process is not None:
            return
        if not self._validate():
            return

        self._start_command(self._build_command())

    def _start_command(self, command: list[str], after_run_action: str | None = None) -> None:
        self.after_run_action = after_run_action
        self._append_output("$ " + " ".join(quote_for_preview(part) for part in command) + "\n\n")
        self.status.set("运行中")
        self.run_button.configure(state="disabled")
        self.auto_scan_button.configure(state="disabled")
        self.stop_button.configure(state="normal")

        self.worker = threading.Thread(target=self._run_worker, args=(command,), daemon=True)
        self.worker.start()

    def _run_worker(self, command: list[str]) -> None:
        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        try:
            self.process = subprocess.Popen(
                command,
                cwd=str(SCRIPT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                startupinfo=startupinfo,
            )
            assert self.process.stdout is not None
            for line in self.process.stdout:
                self.output_queue.put(("line", line))
            code = self.process.wait()
            self.output_queue.put(("done", code))
        except Exception as exc:
            self.output_queue.put(("line", f"错误：{exc}\n"))
            self.output_queue.put(("done", 1))

    def _stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            self.status.set("正在停止")

    def _drain_output_queue(self) -> None:
        try:
            while True:
                kind, payload = self.output_queue.get_nowait()
                if kind == "line":
                    self._append_output(str(payload))
                elif kind == "done":
                    action = self.after_run_action
                    self.after_run_action = None
                    self.process = None
                    self.run_button.configure(state="normal")
                    self.auto_scan_button.configure(state="normal")
                    self.stop_button.configure(state="disabled")
                    self.status.set(f"已结束，退出码 {payload}")
                    if action == "import_latest_scan" and payload == 0:
                        self._import_latest_scan_report()
        except queue.Empty:
            pass
        self.root.after(100, self._drain_output_queue)

    def _import_latest_scan_report(self) -> None:
        try:
            report = find_latest_scan_report(resolve_output_dir(self.output_dir.get()))
            if report is None:
                messagebox.showerror("未找到扫描报告", "扫描完成，但输出目录里没有找到 scan_report_*.json/csv。")
                return
            rows = load_scan_report_rows(report)
            imported = self._import_rules_from_rows(rows)
            self.main_tabs.select(self.config_tab)
            self.status.set(f"已自动导入 {imported} 条规则：{report.name}")
            self._append_output(f"\n已自动导入 {imported} 条规则：{report}\n")
            if imported == 0:
                messagebox.showinfo("没有导入规则", "扫描报告中没有找到可导入的新规则。")
            else:
                messagebox.showinfo(
                    "导入完成",
                    f"已从最新扫描报告导入 {imported} 条规则。\n\n请检查每条规则的目标新 tracker key，然后保存配置。",
                )
        except Exception as exc:
            messagebox.showerror("自动导入失败", str(exc))

    def _append_output(self, text: str) -> None:
        self.output.insert("end", text)
        self.output.see("end")

    def _clear_output(self) -> None:
        self.output.delete("1.0", "end")

    def _on_close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            confirmed = messagebox.askyesno(
                "命令仍在运行",
                "当前命令仍在运行。是否停止并关闭窗口？",
            )
            if not confirmed:
                return
            self._stop()
        self.root.destroy()


def set_text(widget: scrolledtext.ScrolledText, value: str) -> None:
    widget.delete("1.0", "end")
    widget.insert("1.0", value)


def get_text(widget: scrolledtext.ScrolledText) -> str:
    return widget.get("1.0", "end").strip()


def text_to_lines(widget: scrolledtext.ScrolledText) -> list[str]:
    lines = []
    for raw_line in get_text(widget).splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def as_string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if item is not None]
    return [str(value)]


def join_nullable(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(str(item) for item in value)
    return str(value)


def nullable_list_or_string(value: str) -> str | list[str] | None:
    stripped = value.strip()
    if not stripped:
        return None
    items = [item.strip() for part in stripped.splitlines() for item in part.split(",") if item.strip()]
    if len(items) == 1:
        return items[0]
    return items


def dict_to_key_value_text(value: dict) -> str:
    return "\n".join(f"{key}={item}" for key, item in value.items())


def key_value_text_to_dict(widget: scrolledtext.ScrolledText) -> dict[str, str]:
    result: dict[str, str] = {}
    for line_no, raw_line in enumerate(get_text(widget).splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, value = line.split("=", 1)
        elif ": " in line:
            key, value = line.split(": ", 1)
        else:
            raise ValueError(f"新 Tracker URL 第 {line_no} 行格式应为 key=url")
        key = key.strip()
        value = value.strip()
        if not key or not value:
            raise ValueError(f"新 Tracker URL 第 {line_no} 行 key 和 url 不能为空")
        result[key] = value
    return result


def load_scan_report_rows(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if isinstance(payload, dict) and isinstance(payload.get("rows"), list):
            return payload["rows"]
        if isinstance(payload, list):
            return payload
        raise ValueError("JSON 扫描报告中没有 rows 列表")
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def scan_row_should_import(row: dict) -> bool:
    suggested = str(row.get("suggested_action") or "")
    if suggested == "not_mteam":
        return False
    contains_identity = str(row.get("contains_old_identity") or "").lower() in {"true", "1", "yes"}
    detected = bool(str(row.get("detected_identity_value") or "").strip())
    return contains_identity or detected or "replacement_rule" in suggested


def choose_target_key_for_scan_row(row: dict, new_trackers: dict[str, str], fallback: str) -> str:
    if len(new_trackers) == 1:
        return next(iter(new_trackers.keys()))
    old_host = str(row.get("normalized_host") or "").lower()
    for key, url in new_trackers.items():
        new_host = (urlparse(str(url)).hostname or "").lower()
        if old_host and new_host and (old_host == new_host or old_host in new_host or new_host in old_host):
            return key
    if fallback in new_trackers:
        return fallback
    return next(iter(new_trackers.keys()))


def resolve_output_dir(value: str) -> Path:
    path = Path(value.strip() or "./output")
    if path.is_absolute():
        return path
    return SCRIPT_DIR / path


def find_latest_scan_report(output_dir: Path) -> Path | None:
    candidates = list(output_dir.glob("scan_report_*.json")) + list(output_dir.glob("scan_report_*.csv"))
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def parse_rules_yaml(text: str) -> list[dict]:
    if not text.strip():
        return []
    parsed = yaml.safe_load(text)
    if parsed is None:
        return []
    if not isinstance(parsed, list):
        raise ValueError("替换规则 YAML 必须是列表")
    for index, item in enumerate(parsed, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"替换规则第 {index} 项必须是对象")
    return parsed


def split_contains_values(value: str) -> list[str]:
    values = []
    for line in value.replace(";", "\n").replace(",", "\n").splitlines():
        item = line.strip()
        if item:
            values.append(item)
    return values


def int_or_default(value: str, default: int) -> int:
    try:
        parsed = int(value)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def parse_limit_value(value: str) -> int | str:
    stripped = value.strip()
    if stripped.lower() == "all":
        return "all"
    try:
        parsed = int(stripped)
    except ValueError as exc:
        raise ValueError("默认 limit 必须是 0、正整数或 all") from exc
    if parsed < 0:
        raise ValueError("默认 limit 不能小于 0")
    return parsed


def quote_for_preview(value: str) -> str:
    if not value:
        return '""'
    if any(char.isspace() for char in value):
        return '"' + value.replace('"', '\\"') + '"'
    return value


def main() -> None:
    root = Tk()
    try:
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass
    MigratorGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
