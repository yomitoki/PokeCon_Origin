"""Embedded Step picker. No modal dialogs, constructors or controller I/O."""
import copy
import queue
import threading
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from CommandRunOptions import apply_command_run_options


CURRENT = "現在のStep（開始時に確定）"
FIRST = "先頭から"
DEFAULT = "Commands既定"
FRESH = "タイトル→はじめから実行"


def location_choices(locations, current=None, radius=3, all_steps=False):
    """Keep current neighbours in the same public state table/Step sequence."""
    locations = list(locations)
    if all_steps or not current:
        return locations
    group = [item for item in locations if item.get("variable") == current.get("variable")]
    index = next((n for n, item in enumerate(group) if item.get("id") == current.get("id")), None)
    return group[max(0, index - radius):index + radius + 1] if index is not None else locations


def observed_location(command, locations):
    if command is None:
        return None
    worker = getattr(command, "thread", None)
    if not getattr(command, "alive", False) and getattr(worker, "ident", None) is None:
        return None
    vision = getattr(command, "_vision_current_state", None)
    if vision:
        found = next((item for item in locations if item.get("value") == vision), None)
        if found:
            return found
    from CommandMonitorRecording import runtime_state_snapshot, relevant_state_path
    path = relevant_state_path(runtime_state_snapshot(command))
    return next((item for value in reversed(path) for item in locations
                 if str(item.get("value")) == value), None)


PANEL_PLACES = (("tab", "Commandsタブに表示（AI操作向け）"),
                ("dialog", "Startを押した時に表示（従来のPokeCon）"))


class CommandQuickRun(ttk.LabelFrame):
    def __init__(self, parent, app, host=None):
        super().__init__(parent, text="開始位置・その他の操作")
        # host: CommandStartPanelHost。"dialog" の時はこの欄は Start を押した時の画面に入る
        self.host, self._dialog_accepted = host, False
        self.app, self.name, self.locations = app, "", []
        self.options, self.last_location, self.prepared = {}, {}, None
        self._display_current_id = None
        self.profile = None
        self.observed_command, self.observed_profile = None, None
        self.choice = tk.StringVar(self, CURRENT)
        # 2026-11-21 ユーザー指定: 既定は全Step（気にせず Start しても一覧が絞られないように）
        self.scope = tk.StringVar(self, "全Step")
        self.search = tk.StringVar(self)
        self.status = tk.StringVar(self, "現在のStepが未取得のときはCommands既定で開始")
        self.end = tk.StringVar(self, "終了指定なし")
        self.debug_vars = {}
        self.retry = tk.BooleanVar(self, False)
        self.retry_count = tk.StringVar(self, "1")
        self.delete_user = tk.StringVar(self, "0")
        self.favorite = tk.StringVar(self)
        self.delete_authorization = None
        self.collect = tk.BooleanVar(self, False)
        self.supplemental = tk.BooleanVar(self, False)
        self.language = tk.StringVar(self)
        # Commands may declare extra start modes (COMMAND_RUN_MODES). Each mode is
        # a tab next to the normal Story start; Start follows the selected tab.
        self.mode = tk.StringVar(self, "")
        self.mode_panels, self.mode_specs = {}, {}
        self.prepared_mode, self.mode_authorization = None, None
        self.mode_bar = ttk.Frame(self)
        self.story_frame = ttk.Frame(self)
        self.story_frame.pack(fill="x")
        row = ttk.Frame(self.story_frame)
        row.pack(fill="x", padx=5, pady=3)
        ttk.Label(row, text="開始").pack(side="left")
        self.start_cb = ttk.Combobox(row, textvariable=self.choice, state="readonly", width=38)
        self.start_cb.pack(side="left", fill="x", expand=True, padx=4)
        self.start_cb.bind("<<ComboboxSelected>>", self.describe)
        scope = ttk.Combobox(row, textvariable=self.scope, state="readonly", width=10,
                             values=("前後3Step", "全Step"))
        scope.pack(side="left", padx=3)
        scope.bind("<<ComboboxSelected>>", lambda *_: self.refresh_choices())
        ttk.Button(row, text="オプション", width=10, command=self.toggle_options).pack(side="left")
        # 2026-11-07: Commands may declare their own start options (COMMAND_START_OPTIONS). They are
        # shown under the start position, saved with the other start settings (InputSet/favorites)
        # and handed to the command as command_start_options (SSR3 v2: データ番号・復旧の上限).
        self.command_options_frame = ttk.Frame(self.story_frame)
        self.command_options_frame.pack(fill="x", padx=5)
        self.command_option_specs, self.command_option_vars = (), {}
        self.option_frame = ttk.Frame(self.story_frame)
        filters = ttk.Frame(self.option_frame)
        filters.pack(fill="x")
        ttk.Label(filters, text="Step検索").pack(side="left")
        ttk.Entry(filters, textvariable=self.search, width=24).pack(side="left", padx=3)
        ttk.Label(filters, text="終了").pack(side="left")
        self.end_cb = ttk.Combobox(filters, textvariable=self.end, state="readonly", width=30)
        self.end_cb.pack(side="left", fill="x", expand=True, padx=3)
        self.debug_frame = ttk.Frame(self.option_frame)
        self.debug_frame.pack(fill="x", pady=2)
        recovery = ttk.Frame(self.option_frame)
        recovery.pack(fill="x", pady=2)
        self.retry_widget = ttk.Checkbutton(recovery, text="失敗時に再実行", variable=self.retry)
        self.retry_widget.pack(side="left")
        ttk.Label(recovery, text="上限回数").pack(side="left")
        ttk.Entry(recovery, textvariable=self.retry_count, width=4).pack(side="left", padx=3)
        ttk.Label(recovery, text="セーブ削除ユーザー番号（0=無効）").pack(side="left")
        self.delete_widget = ttk.Combobox(recovery, textvariable=self.delete_user, width=3,
                                          values=list(range(9)), state="readonly")
        self.delete_widget.pack(side="left", padx=3)
        favorites = ttk.Frame(self.option_frame)
        favorites.pack(fill="x", pady=2)
        ttk.Label(favorites, text="お気に入り名").pack(side="left")
        self.favorite_cb = ttk.Combobox(favorites, textvariable=self.favorite, width=24)
        self.favorite_cb.pack(side="left", padx=3)
        for text, action in (("登録・更新", self.save_favorite), ("呼出", self.load_favorite), ("削除", self.delete_favorite)):
            ttk.Button(favorites, text=text, command=action).pack(side="left", padx=2)
        native = ttk.Frame(self.option_frame)
        native.pack(fill="x", pady=2)
        ttk.Checkbutton(native, text="今回のみ画像収集", variable=self.collect).pack(anchor="w")
        ttk.Checkbutton(native, text="今回のみ補足画像チェック", variable=self.supplemental).pack(anchor="w")
        language_row = ttk.Frame(native)
        language_row.pack(anchor="w")
        ttk.Label(language_row, text="言語").pack(side="left")
        ttk.Entry(language_row, textvariable=self.language, width=12).pack(side="left")
        ttk.Button(self.option_frame, text="オプションをInputSetへ保存", command=self.save_options).pack(anchor="w")
        self.status_label = ttk.Label(self, textvariable=self.status, width=65, wraplength=650)
        self.status_label.pack(fill="x", padx=5, pady=3)
        self.confirmation = ttk.Frame(self)
        self.confirm_text = tk.StringVar(self)
        ttk.Label(self.confirmation, textvariable=self.confirm_text, wraplength=620).pack(fill="x")
        self.confirm_button = ttk.Button(self.confirmation, text="内容を確認して実行")
        self.confirm_button.pack(side="left", padx=4)
        ttk.Button(self.confirmation, text="キャンセル", command=self.confirmation.pack_forget).pack(side="left")
        self.search.trace_add("write", lambda *_: self.refresh_choices())

    def toggle_options(self):
        if self.option_frame.winfo_manager():
            self.option_frame.pack_forget()
        else:
            self.option_frame.pack(fill="x", padx=5, pady=3)

    def reveal(self, box, focus=None):
        """Scroll the Commands page so an embedded prompt is visible.

        These prompts are packed at the bottom of a scrolling page; when they
        were off-screen, Start looked unresponsive while waiting for them.
        """
        try:
            canvas = box.master
            while canvas is not None and not isinstance(canvas, tk.Canvas):
                canvas = canvas.master
            if canvas is not None:
                canvas.update_idletasks()
                content = canvas.nametowidget(canvas.itemcget(canvas.find_all()[0], "window"))
                total = max(1, content.winfo_height())
                # Prefer the action button: a tall preview image can push it out of view.
                target = focus if focus is not None else box
                top = target.winfo_rooty() - content.winfo_rooty() - max(0, canvas.winfo_height() - target.winfo_height() - 8)
                canvas.yview_moveto(max(0.0, min(1.0, top / float(total))))
            if focus is not None:
                focus.focus_set()
        except (tk.TclError, IndexError, KeyError):
            pass

    def _in_dialog(self):
        return self.host is not None and self.host.dialog_mode()

    def _problem(self, text):
        """開始できない理由を表示する（Start時の画面なら画面を出して見せる）。"""
        self.status.set(text)
        if self._in_dialog():
            self.host.show_dialog()
        return False

    def start_accepted(self, action):
        """確認済みの Start。この1回だけ、Start時の画面を出し直さない（始まらずに戻った時も、次はまた出す）。"""
        self._dialog_accepted = True
        try:
            action()
        finally:
            self._dialog_accepted = False

    def confirm(self, message, action):
        self.confirm_text.set(message)
        def accepted():
            self.confirmation.pack_forget()
            if self._in_dialog():
                self.host.hide_dialog()
            self.start_accepted(action)
        self.confirm_button.configure(command=accepted)
        self.confirmation.pack(fill="x", padx=5, pady=4)
        if self._in_dialog():
            self.host.show_dialog()
        self.after_idle(lambda: self.reveal(self.confirmation, self.confirm_button))

    def refresh(self, force=False):
        name = self.app._selected_command_name()
        profile = str(getattr(self.app, "_active_input_set_name", "") or "")
        if name == self.name and profile == self.profile and not force:
            return
        self.name, self.profile = name, profile
        self.options = self.app._command_run_options(name) if name else {}
        self.locations = list(self.options.get("locations", []))
        self.choice.set(self.default_choice())
        self.collect.set(False)
        self.supplemental.set(False)
        saved = self.app.command_start_overrides.get(name, {})
        available = bool(self.options.get("save_recovery", {}).get("available"))
        self.retry.set(bool(available and saved.get("retry_on_failure", False)))
        self.retry_count.set(str(saved.get("max_retries", 1)))
        self.delete_user.set(str(saved.get("save_delete_user_number", 0) if available else 0))
        self.retry_widget.configure(state="normal" if available else "disabled")
        self.delete_widget.configure(state="readonly" if available else "disabled")
        self.refresh_favorites()
        for child in self.debug_frame.winfo_children():
            child.destroy()
        # Tk は子が無くなった枠を縮めないので、項目の無い Command に替えても前の大きさが残った（F130 確認役の指摘）
        self.debug_frame.configure(width=1, height=1)
        self.debug_vars = {}
        for item in self.options.get("debug_options", []):
            key = item.get("attribute", "")
            if not key:
                continue
            var = tk.BooleanVar(self, saved.get("debug", {}).get(key, item.get("default", False)))
            self.debug_vars[key] = var
            # 2026-11-21 ユーザー指定: 横に並べると画面が横に伸びるので縦に並べる
            ttk.Checkbutton(self.debug_frame, text=item.get("label", key), variable=var).pack(anchor="w", padx=3)
        self.end.set(next((self.display(item) for item in self.locations
                           if item.get("id") == (saved.get("end") or {}).get("id")), "終了指定なし"))
        self.refresh_modes()
        self.refresh_command_options()
        self.refresh_choices()

    def default_choice(self):
        """開始位置の既定。コマンドが COMMAND_RUN_DEFAULT_START = "first" を宣言していれば「先頭から」。

        2026-11-14（ZA_story）: 既定の「現在のStep」は、配布先で初めて動かす時に途中から始まって困るため、
        コマンドごとに「先頭から（終了指定なし＝最後まで）」を既定にできるようにした。宣言の無いコマンドは従来どおり。
        """
        owners = self.app._command_classes(self.name) if self.name else []
        start = next((getattr(owner, "COMMAND_RUN_DEFAULT_START", None) for owner in owners
                      if getattr(owner, "COMMAND_RUN_DEFAULT_START", None)), None)
        return FIRST if start == "first" else CURRENT

    # 開始の画面で Command の項目（COMMAND_START_OPTIONS）を 1 行に並べる数。2026-12-06 F130: SSR3 v3 の 6 項目を
    # 1 行に並べると横に長すぎた（ユーザー「CommandStart時の画面が横長すぎ」）。v2 の 3 項目は 1 行のまま
    COMMAND_OPTIONS_PER_ROW = 3

    def _choice_width(self, labels):
        """選択肢のいちばん長い文が欠けない Combobox の幅（"0" の幅の何個分か）。

        2026-12-06 F130: len(文字) + 2 では、かな・漢字（"0" のほぼ 2 倍の幅）の選択肢が欠けた（実機で「設定どお」）。
        """
        try:
            measure = tkfont.nametofont("TkDefaultFont", root=self).measure
        except (tk.TclError, TypeError):
            return max(len(label) for label in labels) + 2
        zero = max(1, measure("0"))
        return max(-(-measure(label) // zero) for label in labels) + 2

    def refresh_command_options(self):
        """Rebuild the selected command's COMMAND_START_OPTIONS rows (COMMAND_OPTIONS_PER_ROW per row).

        Each spec is {"key", "label", "choices": ((value, text), ...), "default"}. Values are
        stored as strings so they survive the InputSet/favorite JSON unchanged.
        """
        for widget in self.command_options_frame.winfo_children():
            widget.destroy()
        # Tk は子が無くなった枠を縮めないので、項目の無い Command に替えると前の Command の項目の幅・高さが残り、
        # 開始の画面がその幅で開いた（2026-12-06 F130 確認役の指摘）。子を置けば grid が大きさを決め直す
        self.command_options_frame.configure(width=1, height=1)
        owners = self.app._command_classes(self.name) if self.name else []
        specs = next((getattr(owner, "COMMAND_START_OPTIONS", ()) for owner in owners
                      if getattr(owner, "COMMAND_START_OPTIONS", ())), ())
        saved = (self.app.command_start_overrides.get(self.name, {}) or {}).get("command_options", {}) if self.name else {}
        self.command_option_specs, self.command_option_vars = tuple(specs), {}
        for spec in self.command_option_specs:
            choices = [(str(value), str(text)) for value, text in spec.get("choices", ())]
            if not spec.get("key") or not choices:
                continue
            current = str(saved.get(spec["key"], spec.get("default", choices[0][0])))
            text = next((label for value, label in choices if value == current), choices[0][1])
            row, column = divmod(len(self.command_option_vars), self.COMMAND_OPTIONS_PER_ROW)
            ttk.Label(self.command_options_frame, text=spec.get("label", spec["key"])).grid(
                row=row, column=column * 2, sticky="w", pady=1)
            var = tk.StringVar(self, text)
            ttk.Combobox(self.command_options_frame, textvariable=var, state="readonly",
                         values=[label for _, label in choices],
                         width=self._choice_width([label for _, label in choices])).grid(
                row=row, column=column * 2 + 1, sticky="w", padx=(3, 10), pady=1)
            self.command_option_vars[spec["key"]] = (var, choices)

    def command_options(self):
        """The chosen COMMAND_START_OPTIONS values ({key: value string})."""
        return {key: next((value for value, label in choices if label == var.get()), choices[0][0])
                for key, (var, choices) in self.command_option_vars.items()}

    def refresh_modes(self):
        """Rebuild the tabs for the selected command's COMMAND_RUN_MODES."""
        for widget in list(self.mode_bar.winfo_children()) + list(self.mode_panels.values()):
            widget.destroy()
        self.mode_panels, self.mode_specs = {}, {}
        self.prepared_mode, self.mode_authorization = None, None
        owners = self.app._command_classes(self.name) if self.name else []
        modes = next((getattr(owner, "COMMAND_RUN_MODES", ()) for owner in owners
                      if getattr(owner, "COMMAND_RUN_MODES", ())), ())
        for spec in modes:
            try:
                panel = spec["builder"](self, self)
            except Exception as error:
                self.status.set("開始タブ「{}」を表示できません: {}".format(spec.get("label", ""), error))
                continue
            self.mode_panels[spec["key"]], self.mode_specs[spec["key"]] = panel, spec
        self.mode.set("")
        if self.mode_panels:
            for key, label in [("", "ストーリー")] + [(k, s.get("label", k)) for k, s in self.mode_specs.items()]:
                ttk.Radiobutton(self.mode_bar, text=label, value=key, variable=self.mode,
                                style="Toolbutton", command=self.show_mode).pack(side="left", padx=2)
        self.show_mode()

    def show_mode(self):
        # Re-pack in a fixed order above the status line. Packing relative to
        # a hidden sibling raises "isn't packed" (Reload while a tab was open).
        key = self.mode.get()
        for widget in [self.mode_bar, self.story_frame] + list(self.mode_panels.values()):
            widget.pack_forget()
        if self.mode_panels:
            self.mode_bar.pack(fill="x", padx=5, pady=(3, 0), before=self.status_label)
        if key in self.mode_panels:
            self.mode_panels[key].pack(fill="x", padx=5, pady=3, before=self.status_label)
        else:
            self.story_frame.pack(fill="x", before=self.status_label)

    @staticmethod
    def display(item):
        # IDs avoid ambiguity when two chapters use the same label.
        return "{} [{}]".format(item.get("label", item.get("value", "")), item.get("id", ""))

    def current(self):
        profile = str(getattr(self.app, "_active_input_set_name", "") or "")
        if profile != self.profile:
            self.refresh()
        command = getattr(self.app, "cur_command", None)
        key = (self.profile, self.name)
        if command is self.observed_command and self.observed_profile != self.profile:
            return self.last_location.get(key)
        if getattr(command, "NAME", "") == self.name:
            current = observed_location(command, self.locations)
            if current:
                self.observed_command, self.observed_profile = command, self.profile
                self.last_location[key] = copy.deepcopy(current)
        saved = self.last_location.get(key)
        return next((item for item in self.locations if saved and
                     all(item.get(field) == saved.get(field) for field in ("id", "mode", "variable", "value"))), None)

    def refresh_choices(self):
        current = self.current()
        self._display_current_id = (current or {}).get("id")
        rows = location_choices(self.locations, current, all_steps=self.scope.get() == "全Step")
        term = self.search.get().casefold().strip()
        if term:
            rows = [item for item in self.locations if term in (self.display(item) + str(item.get("description", ""))).casefold()]
        self.mapping = {self.display(item): item for item in self.locations}
        values = [CURRENT, FIRST, DEFAULT] + [self.display(item) for item in rows]
        owners = self.app._command_classes(self.name) if self.name else []
        if any(isinstance(getattr(owner, "POKECON_FRESH_START", None), dict) for owner in owners):
            values.append(FRESH)
        selected = self.choice.get()
        if selected not in values and selected in self.mapping:
            values.append(selected)
        self.start_cb.configure(values=values)
        if selected not in values:
            self.choice.set(self.default_choice())
        self.end_cb.configure(values=["終了指定なし"] + list(self.mapping))
        self.describe()

    def describe(self, *_):
        selected = self.choice.get()
        item = self.current() if selected == CURRENT else self.mapping.get(selected)
        if selected == FRESH:
            text = "対応ゲームのみ。データ1のオートセーブ上書きを実行前にこの欄で確認します。"
        elif item:
            text = "開始: {} {}".format(item.get("label", ""), item.get("description", ""))
        else:
            text = "現在位置未取得: Commands既定で開始" if selected == CURRENT else selected
        self.status.set(text)

    def capture_before_start(self):
        self.refresh()
        if self._in_dialog() and not self._dialog_accepted:
            # 従来の PokeCon と同じく、Start を押した時に開始位置・タブを選ぶ画面を出す。
            # 「この内容で開始」で Start をやり直す（CommandStartPanelHost.accept_dialog）
            self.refresh_choices()
            self.host.show_dialog()
            return False
        self._dialog_accepted = False
        key = self.mode.get()
        if key in self.mode_panels:
            return self.capture_mode_before_start(key)
        self.prepared_mode = None
        selected = self.choice.get()
        if selected == FRESH:
            self.app.fresh_start_current_command()
            return False
        location = (self.current() if selected == CURRENT else
                    self.locations[0] if selected == FIRST and self.locations else
                    self.mapping.get(selected))
        try:
            config = self.config(location)
        except ValueError as error:
            return self._problem(str(error))
        authorization = (self.profile, self.name, repr(config))
        if config["save_delete_user_number"] and self.delete_authorization != authorization:
            def confirmed():
                self.delete_authorization = authorization
                self.app.startPlay()
            self.confirm("ユーザー{}のセーブ削除を含む設定で実行します。対象データを確認してください。".format(
                config["save_delete_user_number"]), confirmed)
            return False
        self.prepared = (self.name, copy.deepcopy(location))
        return True

    def capture_mode_before_start(self, key):
        """Start on an extra tab: the panel validates and returns its settings."""
        try:
            values, message = self.mode_panels[key].prepare_start()
        except ValueError as error:
            return self._problem(str(error))
        authorization = (self.profile, self.name, key, repr(values))
        if message and self.mode_authorization != authorization:
            def confirmed():
                self.mode_authorization = authorization
                self.app.startPlay()
            self.confirm(message, confirmed)
            return False
        self.mode_authorization = None
        self.prepared_mode = (self.name, key, copy.deepcopy(values))
        self.prepared = (self.name, None)
        return True

    def config(self, location):
        retries = int(self.retry_count.get())
        user = int(self.delete_user.get())
        if not 1 <= retries <= 100 or not 0 <= user <= 8:
            raise ValueError("再実行上限は1～100、削除ユーザーは0～8で指定してください")
        recovery = bool(self.options.get("save_recovery", {}).get("available"))
        return {"start": copy.deepcopy(location or {}),
                "end": copy.deepcopy(self.mapping.get(self.end.get(), {})),
                "debug": {key: var.get() for key, var in self.debug_vars.items()},
                "confirm": False, "retry_on_failure": bool(recovery and self.retry.get()), "max_retries": retries,
                "save_delete_user_number": user if recovery else 0,
                "command_options": self.command_options()}

    def save_options(self):
        location = self.current() if self.choice.get() == CURRENT else self.mapping.get(self.choice.get())
        try:
            self.app.command_start_overrides[self.name] = self.config(location)
        except ValueError as error:
            self.status.set(str(error))
            return
        saved = self.app._sync_command_start_overrides_to_active_input_set()
        self.status.set("オプションを保存しました" if saved else "作業中設定へ保存しました。InputSet登録時に保存されます")

    def refresh_favorites(self):
        favorites = getattr(self.app, "command_run_favorites", {})
        self.favorite_cb.configure(values=[item.get("name", "") for item in favorites.get(self.name, [])])

    def save_favorite(self):
        name = self.favorite.get().strip()
        if not name:
            self.status.set("お気に入り名を入力してください")
            return
        favorites = self.app.command_run_favorites.setdefault(self.name, [])
        existing = next((item for item in favorites if item.get("name") == name), None)
        if existing is None and len(favorites) >= 10:
            self.status.set("お気に入りはCommandsごとに最大10件です")
            return
        location = (self.current() if self.choice.get() == CURRENT else
                    self.locations[0] if self.choice.get() == FIRST and self.locations else self.mapping.get(self.choice.get()))
        try:
            config = self.config(location)
        except ValueError as error:
            self.status.set(str(error))
            return
        if existing is None:
            favorites.append({"name": name, "config": config})
        else:
            existing["config"] = config
        self.app._sync_command_start_overrides_to_active_input_set()
        self.refresh_favorites()
        self.status.set("お気に入りを保存しました: " + name)

    def load_favorite(self):
        item = next((item for item in self.app.command_run_favorites.get(self.name, []) if item.get("name") == self.favorite.get()), None)
        if item:
            self.use_config(item.get("config", {}))

    def use_config(self, config):
        self.app.command_start_overrides[self.name] = copy.deepcopy(config)
        self.refresh(force=True)
        start = config.get("start", {})
        selected = next((text for text, row in self.mapping.items() if row.get("id") == start.get("id")), DEFAULT)
        self.choice.set(selected)
        self.refresh_choices()

    def delete_favorite(self):
        items = self.app.command_run_favorites.get(self.name, [])
        name = self.favorite.get()
        self.app.command_run_favorites[self.name] = [item for item in items if item.get("name") != name]
        self.app._sync_command_start_overrides_to_active_input_set()
        self.refresh_favorites()
        self.status.set("お気に入りを削除しました: " + name)

    def prepare(self, command, initial_config=None):
        name = getattr(command, "NAME", "")
        if name != self.name:
            # Numbered legacy command shortcuts must never inherit another command's Step.
            config = copy.deepcopy(self.app.command_start_overrides.get(name, {}))
            config["confirm"] = False
        else:
            location = self.prepared[1] if self.prepared and self.prepared[0] == name else None
            if initial_config is not None:
                config = copy.deepcopy(initial_config)
                config["confirm"] = False
            else:
                try:
                    config = self.config(location)
                except ValueError as error:
                    self.status.set(str(error))
                    return False
        self.prepared = None
        if self.prepared_mode and self.prepared_mode[0] == name:
            # An extra tab starts at the command default and never uses the
            # Story tab's save-delete recovery.
            config["start"], config["end"] = {}, {}
            config["save_delete_user_number"] = 0
        authorization = (self.profile, name, repr(config))
        if config.get("save_delete_user_number") and (
                name != self.name or self.delete_authorization != authorization):
            self.status.set("セーブ削除を含む設定はCommandsタブのStartから内容を確認して開始してください")
            return False
        self.delete_authorization = None
        available = self.locations if name == self.name else self.app._command_run_options(name).get("locations", [])
        if getattr(command, "COMMAND_RUN_SETTINGS", False) and not available:
            self.status.set("開始位置を取得できません。ソースを確認してReloadしてください")
            return False
        self.app.command_start_overrides[name] = config
        return True

    def apply(self, command):
        config = copy.deepcopy(self.app.command_start_overrides.get(getattr(command, "NAME", ""), {}))
        try:
            assignments = apply_command_run_options(command, config)
            from pathlib import Path
            from CommandImageCollection import arm_native_image_collection, CollectionOptions
            arm_native_image_collection(command, str(Path(__file__).resolve().parent),
                CollectionOptions(collect=bool(self.collect.get()),
                                  supplemental=bool(self.supplemental.get()),
                                  language=self.language.get().strip()[:80]))
        except (AttributeError, TypeError, ValueError) as error:
            self.status.set("開始位置を適用できません: " + str(error))
            return False
        finally:
            self.collect.set(False)
            self.supplemental.set(False)
        options = dict(config.get("command_options") or {})
        command.command_start_options = options
        options_hook = getattr(command, "apply_command_start_options", None)
        if callable(options_hook):
            options_hook(dict(options))
        mode, self.prepared_mode = self.prepared_mode, None
        hook = getattr(command, "apply_command_run_mode", None)
        if callable(hook):
            if mode and mode[0] == getattr(command, "NAME", ""):
                hook(mode[1], copy.deepcopy(mode[2]))
            else:
                hook(None, None)
        start = config.get("start") or {}
        command._command_start_override_context = {
            "variable": start.get("variable", ""), "state": str(start.get("value", "")),
            "assignments": assignments, "start": start, "end": config.get("end") or {}, "end_seen": False}
        return True

    def show_start_preview(self, source_root, context, provider):
        """Show an opt-in Commands reference image inside Commands, with no grab."""
        box = ttk.LabelFrame(self, text="開始画面の確認")
        box.pack(fill="x", padx=5, pady=4)
        # The Claude Code bridge (/start-preview) finds the pending confirmation
        # here and presses its キャンセル / 確認して実行 buttons on the Tk thread.
        self.start_preview_box = box
        if self._in_dialog():
            self.host.show_dialog()
        else:
            self.app.controller_nb.select(self.app.commands_tab)
        done = tk.BooleanVar(self, False)
        status = tk.StringVar(self, "開始画像を読み込み中…")
        state = {"accepted": False, "closed": False, "photo": None, "poll": None}
        messages = queue.Queue()
        command = self.app.cur_command
        binding = self.app._command_debug_binding()
        # 2026-11-07: どのデータを上書きするかは Command が決める（SSR3 v2 は開始の画面の「使うデータ」）。
        message = "タイトル画面からデータ1を『はじめから』で開始します。既存オートセーブは上書きされます。"
        describe = getattr(command, "start_preview_message", None)
        if callable(describe):
            try:
                message = str(describe() or message)
            except Exception as error:
                message = "{}（データの確認に失敗: {}）".format(message, error)
        ttk.Label(box, text=message, wraplength=620).pack(fill="x", padx=4)
        image_label = ttk.Label(box)
        image_label.pack(fill="x", padx=4, pady=3)
        ttk.Label(box, textvariable=status, wraplength=620).pack(fill="x", padx=4)
        actions = ttk.Frame(box)
        actions.pack(fill="x", padx=4, pady=3)

        def finish(accepted=False):
            state["accepted"], state["closed"] = accepted, True
            done.set(True)

        # 2026-11-07: 「開始をやめる」・× で画面を隠したときに、この確認の待ちも取り消す（残ると次の Start が何もしなかった）
        self._cancel_start_preview = finish

        def submit(kind, callback):
            confirm.configure(state="disabled")
            def worker():
                try:
                    messages.put((kind, callback(), None))
                except Exception as error:
                    messages.put((kind, None, str(error)))
            threading.Thread(target=worker, daemon=True, name="EmbeddedCommandPreview").start()

        def accept():
            if self.app.cur_command is not command or binding != self.app._command_debug_binding():
                status.set("入力先／Commandsが変わりました。キャンセルしてやり直してください")
                return
            status.set("開始設定を再確認中…")
            submit("verify", lambda: provider.verify_start_context(source_root, context))

        confirm = ttk.Button(actions, text="確認して実行", command=accept, state="disabled")
        confirm.pack(side="left", padx=3)
        ttk.Button(actions, text="キャンセル", command=finish).pack(side="left")

        self.after_idle(lambda: self.reveal(box))

        def poll():
            if state["closed"]:
                return
            try:
                kind, value, error = messages.get_nowait()
            except queue.Empty:
                state["poll"] = self.after(60, poll)
                return
            if kind == "frame":
                if error:
                    status.set("参考画像を読み込めません: " + error)
                    confirm.configure(text="画像なしで実行", state="normal")
                    self.after_idle(lambda: self.reveal(box, confirm))
                else:
                    from PIL import ImageTk
                    pixels = value.image.copy()
                    pixels.thumbnail((620, 240))
                    state["photo"] = ImageTk.PhotoImage(pixels, master=self)
                    image_label.configure(image=state["photo"])
                    status.set("元録画の参考画像です。現在の入力映像と開始位置を確認してください")
                    confirm.configure(state="normal")
                    self.after_idle(lambda: self.reveal(box, confirm))
            elif error:
                status.set("開始しません: " + error)
                confirm.configure(state="normal")
            elif self.app.cur_command is command and binding == self.app._command_debug_binding():
                finish(True)
                return
            else:
                status.set("入力先／Commandsが変わったため開始しません")
            state["poll"] = self.after(60, poll)

        submit("frame", lambda: provider.read_reference_frame(context["reference"], context["recording"]))
        state["poll"] = self.after(60, poll)
        destroy_binding = self.bind("<Destroy>", lambda event: finish() if event.widget is self else None, add="+")
        try:
            self.wait_variable(done)
            return context if state["accepted"] else None
        finally:
            state["closed"] = True
            self.start_preview_box = None
            self._cancel_start_preview = None
            try:
                if state["poll"]:
                    self.after_cancel(state["poll"])
                self.unbind("<Destroy>", destroy_binding)
                box.destroy()
                if self._in_dialog():
                    self.host.hide_dialog()
            except tk.TclError:
                pass


class CommandStartPanelHost(ttk.Frame):
    """Commands タブの「開始位置・その他の操作」の置き場所を切り替える。

    - "tab": Commands タブに常時表示（生成AIの操作では常に見えている方が扱いやすい）
    - "dialog": 従来の PokeCon と同じく Start を押した時に画面を出す
    設定は settings.ini の [Commands Start] panel に保存する。Tk のウィジェットは親を
    変えられないため、切り替え時は欄を作り直す（選択中の Commands の設定は読み直す）。
    """

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.window, self.panel = None, None
        self.place = tk.StringVar(self, "tab")
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, text="開始位置・その他の操作:").pack(side="left")
        for key, label in PANEL_PLACES:
            ttk.Radiobutton(bar, text=label, value=key, variable=self.place,
                            command=self.switch).pack(side="left", padx=4)
        self._build()

    def dialog_mode(self):
        return self.place.get() == "dialog"

    def apply_saved_mode(self):
        """settings.ini の読込後に呼ぶ（画面を作る時点ではまだ読み込まれていない）。"""
        saved = str(getattr(getattr(self.app, "settings", None), "command_start_panel", "tab") or "tab")
        if saved in dict(PANEL_PLACES) and saved != self.place.get():
            self.place.set(saved)
            self._rebuild()

    def switch(self):
        settings = getattr(self.app, "settings", None)
        if settings is not None:
            settings.command_start_panel = self.place.get()
            try:
                settings.save()
            except Exception:
                pass
        self._rebuild()
        try:
            self.panel.refresh(force=True)
        except Exception:
            pass

    def _rebuild(self):
        old, window = self.panel, self.window
        self.window = None
        self._build()
        for widget in (old, window):
            if widget is not None:
                try:
                    widget.destroy()
                except tk.TclError:
                    pass

    def _build(self):
        if self.dialog_mode():
            window = tk.Toplevel(self)
            window.title("Commands - 開始位置・その他の操作")
            window.withdraw()
            window.protocol("WM_DELETE_WINDOW", self.cancel_dialog)
            ttk.Label(window, text="Startが押されました。開始位置・タブを選んで開始してください。",
                      foreground="#174a7e").pack(anchor="w", padx=10, pady=(8, 2))
            # 2026-11-14: 中身をそのまま並べていたため、タブ（おくりものループなど）が画面より高いと
            # 下の「この内容で開始」が切れた。ボタンは常に下に出し、中身は縦スクロールの枠に入れる。
            buttons = ttk.Frame(window)
            buttons.pack(side="bottom", fill="x", padx=8, pady=(0, 8))
            ttk.Button(buttons, text="開始をやめる", command=self.cancel_dialog).pack(side="right", padx=4)
            ttk.Button(buttons, text="この内容で開始", command=self.accept_dialog).pack(side="right", padx=4)
            body = self._dialog_scroll_body(window)
            panel = CommandQuickRun(body, self.app, host=self)
            panel.pack(fill="both", expand=True)
            # 入力独占（grab）中は、開始画面の外（PokeCon の Start など）のクリックも開始画面へ届く。
            # その時は開始画面を前へ出す（隠れていても気付けるように）。
            window.bind("<ButtonPress>", self._on_dialog_click, add="+")
            self.window = window
        else:
            panel = CommandQuickRun(self, self.app, host=self)
            panel.pack(fill="x", pady=(3, 0))
        self.panel = panel
        self.app.command_quick_run = panel

    # 開始画面の見出し・下のボタン・タイトルバー・タスクバーの分（中身の枠はこれを引いた高さまで）
    DIALOG_SCREEN_MARGIN = 200
    # ホイールをその欄自身に任せる部品（一覧は自分で動く。選択・数字の欄は値が変わる）
    DIALOG_WHEEL_OWN_CLASSES = ("Treeview", "Listbox", "Text", "TCombobox", "TSpinbox", "Spinbox", "Canvas")

    def _dialog_scroll_body(self, window):
        """開始画面の中身を入れる縦スクロールの枠を作り、中身を置く Frame を返す。

        枠の高さは中身と（画面の高さ - DIALOG_SCREEN_MARGIN）の小さい方。
        ホイールは開始画面のどこでも枠を動かす（自分で動く一覧・選択の欄の上を除く）。
        """
        area = ttk.Frame(window)
        area.pack(fill="both", expand=True, padx=8, pady=4)
        canvas = tk.Canvas(area, highlightthickness=0, borderwidth=0)
        try:
            background = ttk.Style(window).lookup("TFrame", "background")
            if background:
                canvas.configure(background=background)
        except tk.TclError:
            pass
        bar = ttk.Scrollbar(area, orient="vertical", command=canvas.yview)
        body = ttk.Frame(canvas)
        item = canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        # スクロールバーは常に出す（出し入れすると幅が変わり、中身の右端が欠けるため）
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        def fit(_event=None):
            limit = max(300, canvas.winfo_screenheight() - self.DIALOG_SCREEN_MARGIN)
            canvas.configure(scrollregion=canvas.bbox("all"), width=body.winfo_reqwidth(),
                             height=min(body.winfo_reqheight(), limit))

        def stretch(event):
            canvas.itemconfigure(item, width=max(event.width, body.winfo_reqwidth()))
            fit()

        def wheel(event):
            widget = event.widget
            try:
                if (isinstance(widget, str) or widget.winfo_toplevel() is not window
                        or widget.winfo_class() in self.DIALOG_WHEEL_OWN_CLASSES):
                    return None
            except (tk.TclError, AttributeError):
                return None
            first, last = canvas.yview()
            if first <= 0.0 and last >= 1.0:
                return None
            canvas.yview_scroll((-1 if event.delta > 0 else 1) * max(1, abs(int(event.delta)) // 120), "units")
            return "break"

        def refit(_event=None):
            fit()
            # タブを切り替えて中身が伸びた時も、開始画面が画面の下からはみ出さないようにする
            window.after_idle(self._fit_dialog_to_screen)

        def reset_width():
            # F130: 前に開いた時の幅（中身の Frame・枠の幅）を捨て、今の中身の幅へ戻す
            canvas.itemconfigure(item, width=body.winfo_reqwidth())
            fit()

        body.bind("<Configure>", refit, add="+")
        canvas.bind("<Configure>", stretch, add="+")
        # 開始画面の Toplevel に付けると、中のどの部品の上でも（部品の処理の後に）呼ばれる
        window.bind("<MouseWheel>", wheel, add="+")
        self.dialog_canvas = canvas
        self.dialog_reset_width = reset_width
        return body

    def show_dialog(self):
        if self.window is None:
            return
        try:
            self._reset_dialog_size()
            self.window.transient(self.winfo_toplevel())
            self.window.deiconify()
            self.bring_dialog_front()
            self._fit_dialog_to_screen()
            # 表示の直後は大きさが決まりきっていないことがあるため、少し後にもう一度合わせる
            self.window.after(200, self._fit_dialog_to_screen)
            self.window.grab_set()
        except tk.TclError:
            pass
        self._watch_app_focus()

    def _reset_dialog_size(self):
        """開くたびに、前に開いた時の大きさを捨てて今の中身の大きさへ戻す。

        2026-12-06 F130（ユーザー「CommandStart時の画面が横長すぎ」）: 開始画面は窓を使い回すため、一度広い
        中身で開くと、_fit_dialog_to_screen・_center_dialog_on_app が決めた大きさ（geometry）と中身の枠の幅の
        まま、狭い中身でも横長に開いた（実機 2082px・画面 1920px）。
        """
        window = self.window
        if window is None:
            return
        try:
            if str(window.state()) == "normal":
                return      # 開いている最中に出し直す時（reveal_pending など）は、今の大きさのまま
            window.update_idletasks()
            reset = getattr(self, "dialog_reset_width", None)
            if callable(reset):
                reset()
            window.geometry("")
        except tk.TclError:
            pass

    DIALOG_BOTTOM_RESERVE = 60   # 画面の下のタスクバーの分（ここより下に開始画面を出さない）
    DIALOG_SIDE_MARGIN = 40      # 開始画面の幅が（画面の幅 - これ）を超えたら画面に収める（窓の枠の分の余白）

    def _fit_dialog_to_screen(self):
        """開始画面の下端が画面（タスクバーの上）からはみ出していれば上へずらし、入らなければ高さを縮める。

        2026-11-14: 中身を縦スクロールにして高さを抑えても、開始画面が出た位置（上端）によっては下の
        「この内容で開始」が画面の外に出た。ボタンは一番下に詰めてあるので、高さを縮めても見えたまま。
        2026-12-06 F130: 中身が画面より広いと右の「この内容で開始」が画面の外に出た。開始画面の幅が
        （主モニターの幅 - DIALOG_SIDE_MARGIN）を超え、左端が主モニターにある時だけ、幅を縮めて主モニターに収める。
        それより狭い時（2 つのモニターの境目に置いた時も）・左端がほかのモニターにある時は、横の位置・幅を変えない。
        """
        window = self.window
        if window is None:
            return
        try:
            if str(window.state()) != "normal":
                return
            window.update_idletasks()
            bottom = window.winfo_screenheight() - self.DIALOG_BOTTOM_RESERVE
            x, y = window.winfo_x(), window.winfo_y()
            title = max(0, window.winfo_rooty() - y)   # タイトルバーの高さ
            w = max(window.winfo_width(), window.winfo_reqwidth())
            h = max(window.winfo_height(), window.winfo_reqheight())
            screen_w = window.winfo_screenwidth()
            limit = max(200, screen_w - self.DIALOG_SIDE_MARGIN)
            wide = w > limit and -self.DIALOG_SIDE_MARGIN <= x < screen_w   # 左へ寄せた窓は x が少し負になる
            if wide:
                w, x = limit, 0
            if y + title + h <= bottom and y >= 0:
                if not wide:
                    return
                new_y, new_h = y, h
            else:
                new_y = max(0, bottom - title - h)
                new_h = max(200, min(h, bottom - title - new_y))
            window.geometry("{}x{}+{}+{}".format(w, new_h, max(0, x), new_y))
        except tk.TclError:
            pass

    def bring_dialog_front(self):
        """開始画面を最前面へ出す（2026-11-12: 開いたまま見えず、Start を押しても何も起きないように見えた）。

        開始画面は入力を独占（grab）するため、隠れていると PokeCon 側のクリックはすべて無視される。
        画面の外・PokeCon と重ならない所にあれば PokeCon の上へ戻し、一瞬だけ最前面固定にして
        他のウィンドウ（副画面など）の後ろからも出す。
        """
        window = self.window
        if window is None:
            return
        try:
            if str(window.state()) != "normal":
                return
            if not self._dialog_on_screen():
                self._center_dialog_on_app()
            window.lift()
            window.attributes("-topmost", True)
            window.after(300, self._release_topmost)
            window.focus_force()
        except tk.TclError:
            pass

    def _release_topmost(self):
        try:
            if self.window is not None:
                self.window.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _dialog_on_screen(self):
        """開始画面が主モニター内か、PokeCon の画面と重なっていれば True。"""
        window, app = self.window, self.winfo_toplevel()
        window.update_idletasks()
        x, y = window.winfo_rootx(), window.winfo_rooty()
        w, h = max(1, window.winfo_width()), max(1, window.winfo_height())

        def overlaps(left, top, width, height):
            return x < left + width and left < x + w and y < top + height and top < y + h

        return (overlaps(0, 0, window.winfo_screenwidth(), window.winfo_screenheight())
                or overlaps(app.winfo_rootx(), app.winfo_rooty(), app.winfo_width(), app.winfo_height()))

    def _center_dialog_on_app(self):
        """PokeCon の画面の真ん中へ戻す。11/12 は (32762, 32767) に 492x213 と中身より小さく
        縮んでいたため、中身が収まる大きさ（画面に入る範囲）にも広げる。"""
        window, app = self.window, self.winfo_toplevel()
        window.update_idletasks()
        screen_w, screen_h = window.winfo_screenwidth(), window.winfo_screenheight()
        w = min(max(window.winfo_width(), window.winfo_reqwidth()), max(200, screen_w - 40))
        h = min(max(window.winfo_height(), window.winfo_reqheight()), max(200, screen_h - 80))
        x = app.winfo_rootx() + max(0, (app.winfo_width() - w) // 2)
        y = app.winfo_rooty() + max(0, (app.winfo_height() - h) // 2)
        x = min(max(0, x), max(0, screen_w - w))
        y = min(max(0, y), max(0, screen_h - h))
        window.geometry("{}x{}+{}+{}".format(w, h, x, y))

    def _watch_app_focus(self):
        """開始画面を出している間に PokeCon の画面が前に来たら、開始画面を前へ出し直す。"""
        if getattr(self, "_app_focus_bound", False):
            return
        try:
            self.winfo_toplevel().bind("<FocusIn>", self._on_app_focus, add="+")
            self._app_focus_bound = True
        except tk.TclError:
            pass

    def _on_dialog_click(self, event):
        """開始画面の外で押されたクリック（grab で開始画面へ回されたもの）なら前へ出す。"""
        window = self.window
        if window is None:
            return
        try:
            x, y = int(event.x_root), int(event.y_root)
            left, top = window.winfo_rootx(), window.winfo_rooty()
            inside = (left <= x < left + window.winfo_width()
                      and top <= y < top + window.winfo_height())
        except (AttributeError, TypeError, ValueError, tk.TclError):
            return
        if not inside:
            self._on_app_focus()

    def _on_app_focus(self, _event=None):
        window = self.window
        if window is None or getattr(self, "_raise_pending", False):
            return
        try:
            if str(window.state()) != "normal":
                return
        except tk.TclError:
            return
        self._raise_pending = True

        def raise_dialog():
            self._raise_pending = False
            self.bring_dialog_front()
        self.after_idle(raise_dialog)

    def hide_dialog(self):
        if self.window is None:
            return
        try:
            self.window.grab_release()
            self.window.withdraw()
        except tk.TclError:
            pass

    def accept_dialog(self):
        self.hide_dialog()
        self.panel.start_accepted(self.app.startPlay)

    def cancel_dialog(self):
        self.panel._dialog_accepted = False
        self.panel.confirmation.pack_forget()
        cancel_preview = getattr(self.panel, "_cancel_start_preview", None)
        if callable(cancel_preview):
            cancel_preview()    # 画面の中で待っている「開始画面の確認」も取り消す
        self.hide_dialog()
        self.panel.status.set("開始をやめました")

    def reveal_pending(self):
        """Start を押したとき、確認の途中の開始の画面を前に出す（2026-11-07: 隠れたまま Start が何もしなかった）。"""
        panel = self.panel
        box = getattr(panel, "start_preview_box", None)
        if box is None:
            return False
        if self.dialog_mode():
            self.show_dialog()
        else:
            try:
                self.app.controller_nb.select(self.app.commands_tab)
            except (AttributeError, tk.TclError):
                pass
        try:
            panel.reveal(box)
        except tk.TclError:
            pass
        return True
