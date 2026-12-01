"""Native Desktop GUI (Tkinter) for Google AI Unified Toolkit."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from unified_core import (
    EPLUS_STAGES,
    filter_catalog_rows,
    is_paid_eplus_step,
    normalize_card_fields,
    parse_adb_devices,
    parse_eplus_output,
)

ROOT_DIR = Path(__file__).resolve().parent
WORK_DIR = ROOT_DIR / "work"
CATALOG_BRIDGE = ROOT_DIR / "catalog_engine" / "catalog_bridge.py"
EPLUS_RUNNER = ROOT_DIR / "eplus_engine" / "macos_runner.py"


def find_adb_executable() -> str:
    """Locate adb executable on PATH or Homebrew."""
    for candidate in (shutil.which("adb"), "/opt/homebrew/bin/adb", "/usr/local/bin/adb"):
        if candidate and Path(candidate).exists():
            return candidate
    return "adb"


def find_eplus_python() -> str:
    """Use the same unified Python environment (with shared Frida) as catalog engine."""
    return find_catalog_python()


def find_catalog_python() -> str:
    """Find Python environment with frida 17+ for catalog engine."""
    candidates = [
        Path(sys.executable),
        ROOT_DIR / ".venv-catalog" / "bin" / "python",
        Path.home() / "Library" / "Application Support" / "G1AcqPlus" / "venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return sys.executable


class UnifiedApp:
    """Main desktop GUI window combining Catalog (124+ SKU) and ePlus (Steps 0-5)."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Google AI Unified Toolkit")
        self.root.geometry("1120x820")
        self.root.minsize(920, 640)

        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.adb_exe = find_adb_executable()
        self.eplus_python = find_eplus_python()
        self.catalog_python = find_catalog_python()

        self.log_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.active_proc: subprocess.Popen[str] | None = None
        self.is_busy = False
        self.current_serial: str | None = None
        self._current_proc_lines: list[str] = []
        self._live_eplus_update = False

        self.catalog_rows: list[dict] = []
        self.filtered_rows: list[dict] = []
        self.console_window: tk.Toplevel | None = None
        self.console_text: scrolledtext.ScrolledText | None = None

        self._setup_styles()
        self._enable_clipboard_shortcuts()
        self._build_ui()
        self._refresh_adb_status()
        self._poll_queue()

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        for theme in ("aqua", "clam", "default"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Title.TLabel", font=("Helvetica Neue", 16, "bold"))
        style.configure("Subtitle.TLabel", font=("Helvetica Neue", 11))
        style.configure("Warn.TLabel", foreground="#b45309", font=("Helvetica Neue", 11, "bold"))
        style.configure("StatusOk.TLabel", foreground="#15803d", font=("Helvetica Neue", 11, "bold"))
        style.configure("StatusErr.TLabel", foreground="#b91c1c", font=("Helvetica Neue", 11, "bold"))

    def _enable_clipboard_shortcuts(self) -> None:
        """Ensure Cmd+V/C/X/A and right-click Paste work in ttk.Entry even on Russian layout."""
        def paste_widget(widget: tk.Widget) -> str:
            try:
                text = self.root.clipboard_get()
            except tk.TclError:
                return "break"
            if isinstance(widget, (tk.Entry, ttk.Entry)):
                try:
                    if widget.selection_present():
                        widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
                except tk.TclError:
                    pass
                widget.insert(tk.INSERT, text)
                return "break"
            return ""

        def on_cmd_key(event: tk.Event) -> str | None:
            # macOS physical keycodes: V=9 (or 118), C=8, X=7, A=0
            ks = (event.keysym or "").lower()
            kc = getattr(event, "keycode", -1)
            w = event.widget
            if ks in ("v", "cyrillic_em") or kc in (9, 589833):
                return paste_widget(w)
            if ks in ("a", "cyrillic_ef") or kc in (0,):
                if isinstance(w, (tk.Entry, ttk.Entry)):
                    w.selection_range(0, tk.END)
                    return "break"
            return None

        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Вставить", command=lambda: paste_widget(self.root.focus_get() or self.root))

        def show_menu(event: tk.Event) -> None:
            event.widget.focus_set()
            menu.tk_popup(event.x_root, event.y_root)

        for cls in ("TEntry", "Entry"):
            self.root.bind_class(cls, "<Command-v>", lambda e: paste_widget(e.widget))
            self.root.bind_class(cls, "<Command-V>", lambda e: paste_widget(e.widget))
            self.root.bind_class(cls, "<Command-KeyPress>", on_cmd_key)
            self.root.bind_class(cls, "<Button-2>", show_menu)
            self.root.bind_class(cls, "<Button-3>", show_menu)

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        # Header
        header = ttk.Frame(main)
        header.pack(fill=tk.X, pady=(0, 8))

        title_box = ttk.Frame(header)
        title_box.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(title_box, text="Google AI Unified Toolkit", style="Title.TLabel").pack(anchor=tk.W)

        ttk.Button(
            header,
            text="Подписки Google Play",
            command=lambda: self._open_url_in_emulator(
                "https://play.google.com/store/account/subscriptions",
                "Подписки Google Play",
            ),
        ).pack(side=tk.RIGHT, padx=(8, 0))

        # ADB bar
        adb_bar = ttk.LabelFrame(main, text="Устройство Android / ADB", padding=8)
        adb_bar.pack(fill=tk.X, pady=(0, 8))

        self.adb_status_var = tk.StringVar(value="Проверка ADB…")
        self.adb_status_lbl = ttk.Label(adb_bar, textvariable=self.adb_status_var, style="Subtitle.TLabel")
        self.adb_status_lbl.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(adb_bar, text="Порт:").pack(side=tk.LEFT)
        self.port_var = tk.StringVar(value="26624")
        ttk.Entry(adb_bar, textvariable=self.port_var, width=8).pack(side=tk.LEFT, padx=(4, 6))
        ttk.Button(adb_bar, text="Подключить ADB", command=self._connect_adb_port).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(adb_bar, text="Обновить статус", command=self._refresh_adb_status).pack(side=tk.LEFT)

        # Warning banner
        ttk.Label(
            main,
            text="Внимание: оформление подписок может инициировать реальные списания в Google Play. Всегда проверяйте сумму и дату продления на экране оплаты.",
            style="Warn.TLabel",
        ).pack(anchor=tk.W, pady=(0, 8))

        # Split view: Tabs (top) + Live Log (bottom, always visible)
        paned = ttk.PanedWindow(main, orient=tk.VERTICAL)
        paned.pack(fill=tk.BOTH, expand=True)

        self.notebook = ttk.Notebook(paned)
        paned.add(self.notebook, weight=4)

        self.tab_catalog = ttk.Frame(self.notebook, padding=10)
        self.tab_eplus = ttk.Frame(self.notebook, padding=10)
        self.tab_payment = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.tab_catalog, text="Полный каталог (124+ SKU)")
        self.notebook.add(self.tab_eplus, text="ePlus Пошагово (Шаги 0–5)")
        self.notebook.add(self.tab_payment, text="Оплата")

        self._build_catalog_tab()
        self._build_eplus_tab()
        self._build_payment_tab()

        # Live log
        log_frame = ttk.LabelFrame(paned, text="Журнал выполнения", padding=6)
        paned.add(log_frame, weight=1)

        log_controls = ttk.Frame(log_frame)
        log_controls.pack(fill=tk.X, pady=(0, 4))
        self.busy_var = tk.StringVar(value="Готово")
        ttk.Label(log_controls, textvariable=self.busy_var).pack(side=tk.LEFT)
        self.stop_btn = ttk.Button(log_controls, text="Остановить", command=self._stop_active, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(log_controls, text="Очистить лог", command=self._clear_log).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(log_controls, text="Скопировать консоль", command=self._copy_log).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(log_controls, text="Отдельное окно", command=self._open_console_window).pack(side=tk.RIGHT)

        self.log_text = scrolledtext.ScrolledText(log_frame, height=6, wrap=tk.WORD, font=("Menlo", 11))
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self.log_text.configure(state=tk.DISABLED)

    def _build_catalog_tab(self) -> None:
        toolbar = ttk.Frame(self.tab_catalog)
        toolbar.pack(fill=tk.X, pady=(0, 8))

        self.btn_scan = ttk.Button(toolbar, text="Сканировать каталог", command=self._run_catalog_scan)
        self.btn_scan.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_ultra = ttk.Button(toolbar, text="Проверить Ultra (/ultra-check)", command=self._run_ultra_check)
        self.btn_ultra.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(toolbar, text="Поиск:").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._apply_catalog_filter())
        ttk.Entry(toolbar, textvariable=self.search_var, width=18).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Label(toolbar, text="Тип:").pack(side=tk.LEFT)
        self.kind_var = tk.StringVar(value="all")
        kind_combo = ttk.Combobox(
            toolbar,
            textvariable=self.kind_var,
            values=("all", "пробный", "акция", "базовый"),
            state="readonly",
            width=10,
        )
        kind_combo.pack(side=tk.LEFT, padx=(4, 10))
        kind_combo.bind("<<ComboboxSelected>>", lambda *_: self._apply_catalog_filter())

        self.ultra_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            toolbar,
            text="Только Ultra",
            variable=self.ultra_only_var,
            command=self._apply_catalog_filter,
        ).pack(side=tk.LEFT)

        # Treeview table
        table_frame = ttk.Frame(self.tab_catalog)
        table_frame.pack(fill=tk.BOTH, expand=True)

        columns = ("num", "plan", "kind", "price", "time", "renew", "sku")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        headings = {
            "num": ("№", 42),
            "plan": ("| Подписка", 130),
            "kind": ("| Тип", 88),
            "price": ("| Цена", 95),
            "time": ("| Срок", 88),
            "renew": ("| Далее", 110),
            "sku": ("| SKU / Offer", 420),
        }
        for col in columns:
            title, width = headings[col]
            self.tree.heading(col, text=title, anchor=tk.W)
            self.tree.column(col, width=width, minwidth=width, stretch=(col == "sku"), anchor=tk.W)

        self.tree.tag_configure("odd", background="#ffffff")
        self.tree.tag_configure("even", background="#f3f4f6")

        vsb = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")

        # Bottom action bar
        action_bar = ttk.Frame(self.tab_catalog)
        action_bar.pack(fill=tk.X, pady=(8, 0))
        self.catalog_count_var = tk.StringVar(value="Вариантов: 0 (нажмите «Сканировать каталог»)")
        ttk.Label(action_bar, textvariable=self.catalog_count_var).pack(side=tk.LEFT)

        self.btn_open_offer = ttk.Button(
            action_bar,
            text="Открыть окно оплаты (Google Play)",
            command=self._open_selected_offer,
        )
        self.btn_open_offer.pack(side=tk.RIGHT)

    def _build_eplus_tab(self) -> None:
        canvas = tk.Canvas(self.tab_eplus, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(self.tab_eplus, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        container = ttk.Frame(canvas, padding=(0, 0, 6, 6))
        win_id = canvas.create_window((0, 0), window=container, anchor="nw")
        container.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

        quick = ttk.LabelFrame(container, text="Безопасная проверка (без оплаты)", padding=8)
        quick.pack(fill=tk.X, pady=(0, 6))

        self.btn_eplus_step0 = ttk.Button(
            quick,
            text="Шаг 0: Диагностика окружения (ADB / Frida)",
            command=lambda: self._run_eplus_step(0),
        )
        self.btn_eplus_step0.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_eplus_step1 = ttk.Button(
            quick,
            text="Шаг 1: Проверить устройство и офферы",
            command=lambda: self._run_eplus_step(1),
        )
        self.btn_eplus_step1.pack(side=tk.LEFT)

        stages_frame = ttk.LabelFrame(container, text="Выбор шага (Шаги 2–5 могут списать средства)", padding=8)
        stages_frame.pack(fill=tk.X)

        steps_grid = ttk.Frame(stages_frame)
        steps_grid.pack(fill=tk.X)
        self.selected_step_var = tk.IntVar(value=1)
        for idx, (step_num, title, _desc, is_paid) in enumerate(EPLUS_STAGES):
            r, c = divmod(idx, 2)
            label = f"{title} [ПЛАТНЫЙ]" if is_paid else title
            ttk.Radiobutton(
                steps_grid,
                text=label,
                variable=self.selected_step_var,
                value=step_num,
            ).grid(row=r, column=c, sticky="w", padx=(0, 24), pady=2)

        self.btn_eplus_run = ttk.Button(
            stages_frame,
            text="Запустить выбранный шаг",
            command=lambda: self._run_eplus_step(self.selected_step_var.get()),
        )
        self.btn_eplus_run.pack(anchor=tk.W, pady=(6, 0))

        # Dedicated ePlus Results section
        results_frame = ttk.LabelFrame(container, text="Результаты (ePlus)", padding=8)
        results_frame.pack(fill=tk.BOTH, expand=True, pady=(6, 0))

        summary_grid = ttk.Frame(results_frame)
        summary_grid.pack(fill=tk.X, pady=(0, 6))
        self.eplus_device_var = tk.StringVar(value="Устройство: —")
        self.eplus_account_var = tk.StringVar(value="Аккаунт: —")
        self.eplus_offer_var = tk.StringVar(value="Выбранный оффер: —")
        self.eplus_warn_var = tk.StringVar(value="")
        self.eplus_next_var = tk.StringVar(value="")

        ttk.Label(summary_grid, textvariable=self.eplus_device_var).grid(row=0, column=0, sticky="w", padx=(0, 16))
        ttk.Label(summary_grid, textvariable=self.eplus_account_var).grid(row=0, column=1, sticky="w", padx=(0, 16))
        ttk.Label(summary_grid, textvariable=self.eplus_offer_var, style="StatusOk.TLabel").grid(row=0, column=2, sticky="w")
        ttk.Label(results_frame, textvariable=self.eplus_warn_var, style="Warn.TLabel").pack(anchor=tk.W, pady=(0, 2))
        ttk.Label(results_frame, textvariable=self.eplus_next_var, style="StatusOk.TLabel", wraplength=920).pack(anchor=tk.W, pady=(0, 4))

        res_table_frame = ttk.Frame(results_frame)
        res_table_frame.pack(fill=tk.BOTH, expand=True)
        e_cols = ("offer_id", "micros", "period", "status")
        self.eplus_tree = ttk.Treeview(res_table_frame, columns=e_cols, show="headings", height=6, selectmode="browse")
        e_headings = {
            "offer_id": ("Offer ID", 210),
            "micros": ("| Цена (micros)", 130),
            "period": ("| Срок", 100),
            "status": ("| Статус", 240),
        }
        for col in e_cols:
            title, width = e_headings[col]
            self.eplus_tree.heading(col, text=title, anchor=tk.W)
            self.eplus_tree.column(col, width=width, minwidth=width, stretch=(col == "status"), anchor=tk.W)
        self.eplus_tree.tag_configure("odd", background="#ffffff")
        self.eplus_tree.tag_configure("even", background="#f3f4f6")

        e_vsb = ttk.Scrollbar(res_table_frame, orient=tk.VERTICAL, command=self.eplus_tree.yview)
        e_hsb = ttk.Scrollbar(res_table_frame, orient=tk.HORIZONTAL, command=self.eplus_tree.xview)
        self.eplus_tree.configure(yscrollcommand=e_vsb.set, xscrollcommand=e_hsb.set)
        res_table_frame.rowconfigure(0, weight=1)
        res_table_frame.columnconfigure(0, weight=1)
        self.eplus_tree.grid(row=0, column=0, sticky="nsew")
        e_vsb.grid(row=0, column=1, sticky="ns")
        e_hsb.grid(row=1, column=0, sticky="ew")

    def _build_payment_tab(self) -> None:
        canvas = tk.Canvas(self.tab_payment, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(self.tab_payment, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        container = ttk.Frame(canvas, padding=(0, 0, 6, 6))
        win_id = canvas.create_window((0, 0), window=container, anchor="nw")

        container.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

        box = ttk.LabelFrame(container, text="Управление способами оплаты Google", padding=8)
        box.pack(fill=tk.X, pady=(0, 6))

        btns = ttk.Frame(box)
        btns.pack(fill=tk.X)

        ttk.Button(
            btns,
            text="Открыть способы оплаты в эмуляторе",
            command=lambda: self._open_url_in_emulator(
                "https://play.google.com/store/account/paymentmethods",
                "Способы оплаты Play Store",
            ),
        ).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 4))

        ttk.Button(
            btns,
            text="Открыть payments.google.com",
            command=lambda: self._open_url_in_emulator(
                "https://payments.google.com",
                "payments.google.com",
            ),
        ).grid(row=0, column=1, sticky="w", padx=(0, 8), pady=(0, 4))

        ttk.Button(
            btns,
            text="Отвязать карты (payments.google.com)",
            command=lambda: self._open_url_in_emulator(
                "https://payments.google.com/payments/home#paymentMethods",
                "Отвязка карт (payments.google.com)",
            ),
        ).grid(row=1, column=0, sticky="w", padx=(0, 8))

        ttk.Button(
            btns,
            text="Аккаунты Google в Android",
            command=self._open_android_accounts_settings,
        ).grid(row=1, column=1, sticky="w")

        autofill = ttk.LabelFrame(
            container,
            text="Быстрое заполнение формы карты",
            padding=8,
        )
        autofill.pack(fill=tk.X, pady=(0, 6))

        form = ttk.Frame(autofill)
        form.pack(fill=tk.X, pady=(0, 6))

        self.card_num_var = tk.StringVar()
        self.card_exp_var = tk.StringVar()
        self.card_cvv_var = tk.StringVar()

        ttk.Label(form, text="Номер карты:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(form, textvariable=self.card_num_var, width=24, show="•").grid(row=0, column=1, padx=(0, 16))

        ttk.Label(form, text="Срок (MMYY):").grid(row=0, column=2, sticky="w", padx=(0, 6))
        ttk.Entry(form, textvariable=self.card_exp_var, width=8).grid(row=0, column=3, padx=(0, 16))

        ttk.Label(form, text="CVV:").grid(row=0, column=4, sticky="w", padx=(0, 6))
        ttk.Entry(form, textvariable=self.card_cvv_var, width=6, show="•").grid(row=0, column=5)

        act = ttk.Frame(autofill)
        act.pack(fill=tk.X)
        ttk.Button(act, text="Заполнить в эмуляторе", command=self._autofill_card_in_emulator).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(act, text="Очистить поля", command=self._clear_card_fields).pack(side=tk.LEFT)

        auth_box = ttk.LabelFrame(container, text="Быстрая авторизация карты", padding=8)
        auth_box.pack(fill=tk.X)

        ttk.Button(
            auth_box,
            text="Авторизовать карту",
            command=self._authorize_card_sequence,
        ).pack(side=tk.LEFT, padx=(0, 14))

        self.card_auth_status_var = tk.StringVar(value="")
        self.card_auth_status_lbl = ttk.Label(auth_box, textvariable=self.card_auth_status_var, style="Subtitle.TLabel")
        self.card_auth_status_lbl.pack(side=tk.LEFT)

    def _clear_card_fields(self) -> None:
        self.card_num_var.set("")
        self.card_exp_var.set("")
        self.card_cvv_var.set("")

    def _autofill_card_in_emulator(self) -> None:
        self._start_card_fill(open_payment_first=False)

    def _authorize_card_sequence(self) -> None:
        self.card_auth_status_var.set("Открытие способов оплаты и заполнение…")
        self.card_auth_status_lbl.configure(style="Subtitle.TLabel")
        self._start_card_fill(open_payment_first=True)

    def _start_card_fill(self, open_payment_first: bool) -> None:
        self._refresh_adb_status()
        if not self.current_serial:
            messagebox.showwarning("Нет устройства", "Сначала подключите эмулятор по ADB.")
            return
        try:
            card, exp, cvv = normalize_card_fields(
                self.card_num_var.get(),
                self.card_exp_var.get(),
                self.card_cvv_var.get(),
            )
        except ValueError as exc:
            messagebox.showerror("Проверьте данные", str(exc))
            return

        serial = self.current_serial
        adb_exe = self.adb_exe
        self._append_log("[Оплата] Заполнение формы карты в эмуляторе…\n")

        def set_auth_status(text: str, style_name: str) -> None:
            self.root.after(0, lambda: (
                self.card_auth_status_var.set(text),
                self.card_auth_status_lbl.configure(style=style_name),
            ))

        def worker() -> None:
            import re
            import time
            import xml.etree.ElementTree as ET

            def dump_nodes() -> list[ET.Element]:
                dump_proc = subprocess.run(
                    [adb_exe, "-s", serial, "exec-out", "uiautomator", "dump", "/dev/tty"],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                xml_match = re.search(r"<\?xml.*?</hierarchy>", dump_proc.stdout or "", re.S)
                if not xml_match:
                    return []
                root_xml = ET.fromstring(xml_match.group(0))
                return list(root_xml.iter("node"))

            def tap_bounds(bounds: str) -> bool:
                m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
                if not m:
                    return False
                x = (int(m.group(1)) + int(m.group(3))) // 2
                y = (int(m.group(2)) + int(m.group(4))) // 2
                subprocess.run([adb_exe, "-s", serial, "shell", "input", "tap", str(x), str(y)], check=True, timeout=5)
                return True

            try:
                if open_payment_first:
                    subprocess.run(
                        [
                            adb_exe, "-s", serial, "shell", "am", "start",
                            "-a", "android.intent.action.VIEW",
                            "-d", "https://play.google.com/store/account/paymentmethods",
                            "-p", "com.android.vending",
                        ],
                        check=True,
                        timeout=8,
                    )
                    self.log_queue.put(("log", "[Оплата] Открыты способы оплаты в Play Store, жду загрузку экрана…\n"))
                    nodes = []
                    for _ in range(10):
                        time.sleep(1.0)
                        nodes = dump_nodes()
                        if any(
                            "add credit or debit card" in (n.attrib.get("text") or "").lower()
                            or "добавить банковскую карту" in (n.attrib.get("text") or "").lower()
                            for n in nodes
                        ) or len([
                            n for n in nodes
                            if any(cls in (n.attrib.get("class") or "") for cls in ("EditText", "AutoCompleteTextView"))
                            and n.attrib.get("enabled") == "true"
                        ]) >= 3:
                            break
                else:
                    nodes = dump_nodes()

                # If "Add credit or debit card" button is visible, tap it and wait for fields
                for node in nodes:
                    txt = (node.attrib.get("text") or "").lower()
                    if "add credit or debit card" in txt or "добавить банковскую карту" in txt:
                        if tap_bounds(node.attrib.get("bounds", "")):
                            for _ in range(6):
                                time.sleep(0.8)
                                nodes = dump_nodes()
                                if len([
                                    n for n in nodes
                                    if any(cls in (n.attrib.get("class") or "") for cls in ("EditText", "AutoCompleteTextView"))
                                    and n.attrib.get("enabled") == "true"
                                ]) >= 3:
                                    break
                        break

                edit_fields = [
                    n for n in nodes
                    if any(cls in (n.attrib.get("class") or "") for cls in ("EditText", "AutoCompleteTextView"))
                    and n.attrib.get("enabled") == "true"
                ]
                if len(edit_fields) < 3:
                    self.log_queue.put((
                        "log",
                        "[Оплата] Поля формы карты не найдены на экране эмулятора "
                        "(либо экран защищён FLAG_SECURE). Откройте «Add credit or debit card» вручную.\n",
                    ))
                    if open_payment_first:
                        set_auth_status("Форма карты не найдена — откройте вручную", "StatusErr.TLabel")
                    return

                for field_node, value in zip(edit_fields[:3], (card, exp, cvv)):
                    if not tap_bounds(field_node.attrib.get("bounds", "")):
                        raise RuntimeError("Не удалось нажать на поле ввода карты.")
                    time.sleep(0.2)
                    subprocess.run([adb_exe, "-s", serial, "shell", "input", "text", value], check=True, timeout=6)
                    time.sleep(0.25)

                self.log_queue.put((
                    "log",
                    "[Оплата] Поля заполнены. Проверьте данные в эмуляторе, нажмите Save card и пройдите 3D-Secure вручную.\n",
                ))
                if open_payment_first:
                    set_auth_status("Пройдите 3D-Secure", "StatusOk.TLabel")
            except Exception as exc:
                self.log_queue.put(("log", f"[Оплата] Ошибка автозаполнения: {exc}\n"))
                if open_payment_first:
                    set_auth_status(f"Ошибка: {exc}", "StatusErr.TLabel")

        threading.Thread(target=worker, daemon=True).start()

    def _open_android_accounts_settings(self) -> None:
        self._refresh_adb_status()
        if not self.current_serial:
            messagebox.showwarning("Нет устройства", "Сначала подключите эмулятор по ADB.")
            return
        cmd = [
            self.adb_exe,
            "-s",
            self.current_serial,
            "shell",
            "am",
            "start",
            "-a",
            "android.settings.SYNC_SETTINGS",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            out = (proc.stdout + proc.stderr).strip()
            self._append_log(f"[Оплата] Открыты настройки аккаунтов Android ({self.current_serial}): {out or 'OK'}\n")
        except Exception as exc:
            self._append_log(f"[Оплата] Ошибка открытия настроек аккаунтов: {exc}\n")

    def _open_url_in_emulator(self, url: str, label: str) -> None:
        self._refresh_adb_status()
        if not self.current_serial:
            messagebox.showwarning("Нет устройства", "Сначала подключите эмулятор по ADB.")
            return
        cmd = [
            self.adb_exe,
            "-s",
            self.current_serial,
            "shell",
            "am",
            "start",
            "-a",
            "android.intent.action.VIEW",
            "-d",
            url,
        ]
        if url.startswith("https://play.google.com/"):
            cmd.extend(["-p", "com.android.vending"])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            out = (proc.stdout + proc.stderr).strip()
            self._append_log(f"[Эмулятор] {label} ({self.current_serial}): {out or 'OK'}\n")
        except Exception as exc:
            self._append_log(f"[Эмулятор] Ошибка ({label}): {exc}\n")
            messagebox.showerror("Ошибка ADB", f"Не удалось открыть в эмуляторе:\n{exc}")

    def _append_log(self, text: str) -> None:
        for widget in (self.log_text, self.console_text):
            if widget is not None and widget.winfo_exists():
                widget.configure(state=tk.NORMAL)
                widget.insert(tk.END, text)
                widget.see(tk.END)
                widget.configure(state=tk.DISABLED)

    def _clear_log(self) -> None:
        for widget in (self.log_text, self.console_text):
            if widget is not None and widget.winfo_exists():
                widget.configure(state=tk.NORMAL)
                widget.delete("1.0", tk.END)
                widget.configure(state=tk.DISABLED)

    def _copy_log(self) -> None:
        content = self.log_text.get("1.0", tk.END).rstrip("\n")
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.root.update_idletasks()
        self.busy_var.set("Консоль скопирована в буфер обмена")

    def _open_console_window(self) -> None:
        if self.console_window is not None and self.console_window.winfo_exists():
            self.console_window.lift()
            self.console_window.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("Консоль выполнения — Google AI Unified Toolkit")
        win.geometry("920x560")
        win.minsize(640, 360)

        top = ttk.Frame(win, padding=(10, 8, 10, 4))
        top.pack(fill=tk.X)
        ttk.Button(top, text="Скопировать консоль", command=self._copy_log).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(top, text="Очистить", command=self._clear_log).pack(side=tk.LEFT)

        body = ttk.Frame(win, padding=(10, 4, 10, 10))
        body.pack(fill=tk.BOTH, expand=True)
        txt = scrolledtext.ScrolledText(body, wrap=tk.WORD, font=("Menlo", 11))
        txt.pack(fill=tk.BOTH, expand=True)
        existing = self.log_text.get("1.0", tk.END)
        txt.insert(tk.END, existing)
        txt.see(tk.END)
        txt.configure(state=tk.DISABLED)

        self.console_window = win
        self.console_text = txt

        def on_close() -> None:
            self.console_text = None
            self.console_window = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", on_close)

    def _set_busy(self, busy: bool, label: str = "Готово") -> None:
        self.is_busy = busy
        self.busy_var.set(label)
        state = tk.DISABLED if busy else tk.NORMAL
        for btn in (
            self.btn_scan,
            self.btn_ultra,
            self.btn_open_offer,
            self.btn_eplus_step0,
            self.btn_eplus_step1,
            self.btn_eplus_run,
        ):
            btn.configure(state=state)
        self.stop_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)

    def _refresh_adb_status(self) -> None:
        try:
            proc = subprocess.run([self.adb_exe, "devices"], capture_output=True, text=True, timeout=5)
            devices = parse_adb_devices(proc.stdout)
            online = [serial for serial, state in devices if state == "device"]
            if online:
                self.current_serial = online[0]
                self.adb_status_var.set(f"Подключено: {', '.join(online)}")
                self.adb_status_lbl.configure(style="StatusOk.TLabel")
            elif devices:
                self.current_serial = None
                self.adb_status_var.set(f"Не готово: {devices[0][0]} ({devices[0][1]})")
                self.adb_status_lbl.configure(style="StatusErr.TLabel")
            else:
                self.current_serial = None
                self.adb_status_var.set("Устройство не найдено (включите MuMu / ADB)")
                self.adb_status_lbl.configure(style="StatusErr.TLabel")
        except Exception as exc:
            self.current_serial = None
            self.adb_status_var.set(f"Ошибка ADB: {exc}")
            self.adb_status_lbl.configure(style="StatusErr.TLabel")

    def _connect_adb_port(self) -> None:
        port = self.port_var.get().strip()
        if not port.isdigit():
            messagebox.showerror("Ошибка порта", "Укажите числовой порт ADB (например, 26624 или 5555).")
            return
        target = f"127.0.0.1:{port}"
        try:
            proc = subprocess.run([self.adb_exe, "connect", target], capture_output=True, text=True, timeout=6)
            self._append_log(f"[ADB] connect {target}: {(proc.stdout + proc.stderr).strip()}\n")
        except Exception as exc:
            self._append_log(f"[ADB] ошибка: {exc}\n")
        self._refresh_adb_status()

    def _run_subprocess(
        self,
        cmd: list[str],
        cwd: Path,
        label: str,
        on_done=None,
        env_extra: dict[str, str] | None = None,
        live_eplus: bool = False,
    ) -> None:
        if self.is_busy:
            return
        self._current_proc_lines = []
        self._live_eplus_update = live_eplus
        self._set_busy(True, label)
        self._append_log(f"\n=== {label} ===\n")

        def worker() -> None:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8:backslashreplace"
            env["PYTHONUTF8"] = "1"
            if env_extra:
                env.update(env_extra)
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(cwd),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                )
                self.active_proc = proc
                assert proc.stdout is not None
                collected: list[str] = []
                for line in proc.stdout:
                    collected.append(line)
                    self.log_queue.put(("log", line))
                rc = proc.wait()
                self._last_proc_output = "".join(collected)
                self.log_queue.put(("done", (rc, on_done)))
            except Exception as exc:
                self.log_queue.put(("log", f"Ошибка запуска: {exc}\n"))
                self.log_queue.put(("done", (1, None)))
            finally:
                self.active_proc = None

        threading.Thread(target=worker, daemon=True).start()

    def _stop_active(self) -> None:
        if self.active_proc and self.active_proc.poll() is None:
            self.active_proc.terminate()
            self._append_log("\n[Остановлено пользователем]\n")

    def _poll_queue(self) -> None:
        while not self.log_queue.empty():
            kind, payload = self.log_queue.get_nowait()
            if kind == "log":
                line = str(payload)
                self._append_log(line)
                if self._live_eplus_update:
                    self._current_proc_lines.append(line)
                    self._update_eplus_results("".join(self._current_proc_lines))
            elif kind == "done":
                rc, callback = payload  # type: ignore[misc]
                self._live_eplus_update = False
                self._set_busy(False, f"Завершено (код {rc})")
                self._refresh_adb_status()
                if callback:
                    callback(rc)
        self.root.after(100, self._poll_queue)

    def _catalog_base_cmd(self, action: str, out_file: Path) -> list[str]:
        cmd = [
            self.catalog_python,
            str(CATALOG_BRIDGE),
            "--action",
            action,
            "--work",
            str(WORK_DIR),
            "--out",
            str(out_file),
        ]
        if self.current_serial:
            cmd.extend(["--serial", self.current_serial, "--adb", self.adb_exe])
        return cmd

    def _run_catalog_scan(self) -> None:
        out_file = WORK_DIR / "catalog-scan.json"

        def on_done(rc: int) -> None:
            if rc == 0 and out_file.exists():
                data = json.loads(out_file.read_text(encoding="utf-8"))
                self.catalog_rows = data.get("offers") or []
                self._apply_catalog_filter()
            else:
                messagebox.showerror("Ошибка сканирования", "Не удалось получить каталог. Проверьте журнал выполнения.")

        self._run_subprocess(
            self._catalog_base_cmd("scan", out_file),
            ROOT_DIR,
            "Сканирование каталога Google Play (124+ SKU)",
            on_done=on_done,
        )

    def _run_ultra_check(self) -> None:
        out_file = WORK_DIR / "ultra-check.json"

        def on_done(rc: int) -> None:
            if rc == 0 and out_file.exists():
                data = json.loads(out_file.read_text(encoding="utf-8"))
                extra = data.get("offers") or []
                known = {r.get("key") for r in self.catalog_rows}
                added = [r for r in extra if r.get("key") not in known]
                if added:
                    self.catalog_rows.extend(added)
                    self._apply_catalog_filter()
                messagebox.showinfo("Ultra Check", f"Найдено Ultra-вариантов: {len(extra)} (добавлено новых: {len(added)}).")
            else:
                messagebox.showerror("Ошибка Ultra Check", "Проверка Ultra завершилась с ошибкой. Смотрите журнал.")

        self._run_subprocess(
            self._catalog_base_cmd("ultra-check", out_file),
            ROOT_DIR,
            "Проверка Ultra-SKU (/ultra-check)",
            on_done=on_done,
        )

    def _apply_catalog_filter(self) -> None:
        self.filtered_rows = filter_catalog_rows(
            self.catalog_rows,
            search=self.search_var.get(),
            kind_filter=self.kind_var.get(),
            ultra_only=self.ultra_only_var.get(),
        )
        for item in self.tree.get_children():
            self.tree.delete(item)
        for idx, row in enumerate(self.filtered_rows, 1):
            sku_label = f"{row.get('product', '')} ({row.get('offer') or 'base'})"
            row_tag = "even" if idx % 2 == 0 else "odd"
            self.tree.insert(
                "",
                tk.END,
                iid=str(idx - 1),
                tags=(row_tag,),
                values=(
                    idx,
                    f"| {row.get('plan', '')}",
                    f"| {row.get('kind', '')}",
                    f"| {row.get('ui_price', '')}",
                    f"| {row.get('ui_time', '')}",
                    f"| {row.get('ui_renew', '')}",
                    f"| {sku_label}",
                ),
            )
        self.catalog_count_var.set(f"Показано: {len(self.filtered_rows)} из {len(self.catalog_rows)}")

    def _open_selected_offer(self) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Выбор тарифа", "Выберите строку в таблице каталога.")
            return
        row = self.filtered_rows[int(selected[0])]
        confirm_text = (
            f"Открыть окно оплаты Google Play для выбранного тарифа?\n\n"
            f"Тариф: {row.get('plan')}\n"
            f"Тип: {row.get('kind')}\n"
            f"Цена: {row.get('ui_price')} ({row.get('ui_time')})\n"
            f"Далее: {row.get('ui_renew')}\n"
            f"SKU: {row.get('product')} · Оффер: {row.get('offer') or 'нет'}\n\n"
            f"ВНИМАНИЕ: Окончательная сумма и списание подтверждаются в окне Google Play в эмуляторе."
        )
        if not messagebox.askyesno("Подтверждение открытия оплаты", confirm_text, icon="warning"):
            return

        offer_file = WORK_DIR / "selected-offer.json"
        out_file = WORK_DIR / "open-offer-result.json"
        offer_file.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = self._catalog_base_cmd("open-offer", out_file) + ["--offer-json", str(offer_file)]

        def on_done(rc: int) -> None:
            if rc == 0 and out_file.exists():
                res = json.loads(out_file.read_text(encoding="utf-8")).get("result") or {}
                if res.get("code") == 0:
                    messagebox.showinfo(
                        "Окно оплаты открыто",
                        "Окно Google Play открыто в эмуляторе. Проверьте сумму и подтвердите вручную.",
                    )
                else:
                    messagebox.showwarning(
                        "Не удалось открыть окно оплаты",
                        f"Код {res.get('code')}: {res.get('message', '')}\nПроверьте журнал выполнения.",
                    )

        self._run_subprocess(cmd, ROOT_DIR, f"Открытие оплаты: {row.get('plan')}", on_done=on_done)

    def _update_eplus_results(self, output_text: str) -> None:
        parsed = parse_eplus_output(output_text)
        self.eplus_device_var.set(f"Устройство: {parsed['device']}")
        self.eplus_account_var.set(f"Аккаунт: {parsed['account']}")
        self.eplus_offer_var.set(f"Выбранный оффер: {parsed['selected_offer']}")
        self.eplus_warn_var.set(parsed["warning"])
        self.eplus_next_var.set(parsed["next_step"])
        for item in self.eplus_tree.get_children():
            self.eplus_tree.delete(item)
        for idx, offer in enumerate(parsed["offers"], 1):
            tag = "even" if idx % 2 == 0 else "odd"
            self.eplus_tree.insert(
                "",
                tk.END,
                tags=(tag,),
                values=(
                    offer["offer_id"],
                    f"| {offer['micros']}",
                    f"| {offer['period']}",
                    f"| {offer['status']}",
                ),
            )

    def _run_eplus_step(self, step: int) -> None:
        if is_paid_eplus_step(step):
            ok = messagebox.askyesno(
                f"Подтверждение Шага {step}",
                f"Шаг {step} может открыть оформление Google Play и инициировать реальное списание средств.\n\n"
                "Убедитесь, что ранее выполнен Шаг 1, проверен активный Google-аккаунт и условия подписки.\n\n"
                "Продолжить выполнение?",
                icon="warning",
            )
            if not ok:
                return
            cmd = [
                self.eplus_python,
                str(EPLUS_RUNNER),
                "--step",
                str(step),
                "--confirmed",
            ]
            if step in (3, 4, 5):
                cmd.append("--active-confirmed")
        else:
            cmd = [self.eplus_python, str(EPLUS_RUNNER), "--step", str(step)]

        if self.current_serial:
            cmd.extend(["--expected-device", self.current_serial])

        def on_done(rc: int) -> None:
            self._update_eplus_results(getattr(self, "_last_proc_output", ""))

        self._run_subprocess(cmd, ROOT_DIR / "eplus_engine", f"ePlus Шаг {step}", on_done=on_done, live_eplus=True)


def main() -> int:
    root = tk.Tk()
    UnifiedApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
