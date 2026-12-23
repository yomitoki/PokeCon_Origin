"""Pick the start Step and the debug items of PokeCon's start dialogs for the Claude Code bridge.

Used by the bridge's ``POST /run-dialog/select``, ``GET /run-dialog/steps`` and
``POST /command/start`` with ``step`` / ``debug`` (2026-11-10).  Everything that
touches widgets must run on the Tk thread.  ``plan()`` validates the whole
request before ``apply()`` changes anything, so an unknown Step or debug name
leaves the dialog exactly as it was and nothing is pressed.

``mode`` (2026-12-06 F134) picks an extra start tab of the Command's
``COMMAND_RUN_MODES`` (the main pane's tab, the companion pane's 「実行内容」)
instead of a Step, so starting e.g. SSR3_Story_v3's trade needs no screen click.
A tab starts at the Command's default, so ``mode`` goes without ``step`` / ``debug``.

Targets
-------
* ``QuickRunTarget``: ``CommandQuickRun`` (「開始位置・その他の操作」), in the
  Commands tab or in its dialog placement (``CommandStartPanelHost``).
* ``StepSettingsTarget``: the Toplevel 「〈Command〉 - Step実行設定」 of
  ``Window._prompt_command_run_settings``, through the ``controls`` dict it
  attaches to ``app._command_run_dialog`` right before ``present()``.
* ``SourceOptions``: a Command's discovered run options without any dialog
  (listing the candidates, and the companion pane, which has no start dialog).
"""
from __future__ import annotations

import copy
import difflib

DESCRIPTION_LIMIT = 160
LIST_DESCRIPTION_LIMIT = 80
NEAR_MATCH_LIMIT = 15
_TRUE = {"1", "true", "on", "yes", "y"}
_FALSE = {"0", "false", "off", "no", "n"}
# Quick-run choices that are not a Step: --step current / first / default (or the GUI text).
SPECIAL_STEP_ALIASES = {"current": "CURRENT", "first": "FIRST", "default": "DEFAULT"}
# --mode for the panel's own Story tab (key "" in CommandQuickRun.mode), 2026-12-07 F134.
STORY_MODE_ALIASES = ("story", "ストーリー")


class SelectionError(Exception):
    """Reported to the bridge client as ``status`` / ``code`` / ``message`` (+ ``details``)."""

    def __init__(self, status, code, message="", details=None):
        super().__init__(message or code)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message or code)
        self.details = dict(details or {})


# ------------------------------------------------------------------ parsing
def parse_debug_value(name, value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value if value is not None else "").strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise SelectionError(400, "bad_debug", "debug {!r} needs 1/0 (on/off, true/false), not {!r}".format(name, value))


def parse_debug(values):
    """``{"ResetDebug": true}`` / ``["ResetDebug=1", "BATTLE_DEBUG=0"]`` / ``"A=1,B=0"`` -> ``{name: bool}``."""
    if values is None or values == "" or values == [] or values == {}:
        return {}
    if isinstance(values, dict):
        items = [(str(name).strip(), raw) for name, raw in values.items()]
    else:
        if isinstance(values, str):
            values = values.split(",")
        if not isinstance(values, (list, tuple)):
            raise SelectionError(400, "bad_debug", "debug must be an object or a list of NAME=1|0")
        items = []
        for entry in values:
            name, separator, raw = str(entry).partition("=")
            if not separator or not name.strip():
                raise SelectionError(400, "bad_debug", "debug must be NAME=1|0 (e.g. ResetDebug=1), not {!r}".format(entry))
            items.append((name.strip(), raw))
    result = {}
    for name, raw in items:
        if not name:
            raise SelectionError(400, "bad_debug", "a debug item has no name")
        result[name] = parse_debug_value(name, raw)
    return result


def parse_step(value):
    text = str(value if value is not None else "").strip()
    return text or None


def parse_mode(value):
    """``None`` / ``""``: no tab asked.  Blank text is refused (it would otherwise start the shown tab)."""
    if value is None or value == "":
        return None
    text = str(value).strip()
    if not text:
        raise SelectionError(400, "bad_mode", "mode is blank: give a start tab key or label (or story)")
    return text


def selection_requested(body):
    """Does a ``/command/start`` body ask for the Step / debug / tab selection flow?"""
    return isinstance(body, dict) and (
        body.get("step") not in (None, "") or body.get("debug") not in (None, "", [], {})
        or body.get("mode") not in (None, "")
        or str(body.get("confirm", "")).strip().lower() in _TRUE)


# ------------------------------------------------------------- start tabs
def run_modes(owners, companion_only=False):
    """``[(key, label)]`` of the start tabs: the first owner's ``COMMAND_RUN_MODES``, as
    ``CommandQuickRun.refresh_modes`` builds them (``companion_only``: the entries marked
    ``"companion": True``, as ``CompanionPane.companion_run_modes`` lists the 「実行内容」)."""
    specs = next((getattr(owner, "COMMAND_RUN_MODES", ()) for owner in owners or ()
                  if owner is not None and getattr(owner, "COMMAND_RUN_MODES", ())), ())
    result = []
    for spec in tuple(specs or ()):
        if not isinstance(spec, dict) or not spec.get("key"):
            continue
        if companion_only and not spec.get("companion"):
            continue
        result.append((str(spec["key"]), str(spec.get("label", spec["key"]))))
    return result


def match_run_mode(modes, wanted, command=""):
    """The tab key for ``wanted`` (its key, or its label); ``""`` for the Story tab (``story`` /
    「ストーリー」, the panel's first tab: a tab chosen by an earlier ``--mode`` stays until changed);
    409 / 404 with the available tabs."""
    text = str(wanted).strip()
    if text.lower() in STORY_MODE_ALIASES:
        return ""
    available = [{"key": key, "label": label} for key, label in modes]
    if not modes:
        raise SelectionError(409, "no_run_modes", "{!r} has no start tabs (COMMAND_RUN_MODES); nothing was "
                                                  "pressed".format(command), {"available": []})
    for key, _label in modes:
        if key == text:
            return key
    lowered = text.lower()
    hits = sorted({key for key, label in modes if key.lower() == lowered or label == text})
    if len(hits) == 1:
        return hits[0]
    raise SelectionError(404, "unknown_mode", "no start tab {!r} for {!r}; nothing was pressed".format(text, command),
                         {"available": available})


# ---------------------------------------------------------------- locations
def step_name(location):
    """What ``--step`` takes for a location: its state name (``3_STORY_CANARI_28``), else its label."""
    value = location.get("value")
    if isinstance(value, str) and value:
        return value
    return str(location.get("label", value if value is not None else ""))


def _short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _json_value(value):
    return value if isinstance(value, (str, int, float, bool)) or value is None else str(value)


def location_summary(location, display="", limit=DESCRIPTION_LIMIT):
    if not location:
        return None
    row = {"name": step_name(location), "id": str(location.get("id", "")),
           "label": str(location.get("label", "")), "variable": str(location.get("variable", "")),
           "value": _json_value(location.get("value")),
           "description": _short(location.get("description", ""), limit)}
    if display:
        row["display"] = display
    return row


def _location_keys(location, displays):
    keys = [step_name(location), str(location.get("value", "")), str(location.get("id", "")),
            str(location.get("label", ""))]
    for display in displays:
        try:
            text = display(location)
        except Exception:
            text = ""
        if text:
            keys.append(str(text))
    return [key for key in keys if key]


def match_location(locations, wanted, displays=()):
    """The one location ``wanted`` names (its state / Step name, id, label or shown text).

    Exact match first, then case-insensitive.  No match -> 404 ``step_not_found``
    with near candidates; several -> 409 ``ambiguous_step`` with their ids.
    """
    wanted = str(wanted or "").strip()
    if not wanted:
        raise SelectionError(400, "bad_step", "step is empty")
    locations = [item for item in locations if isinstance(item, dict)]
    found = [item for item in locations if wanted in _location_keys(item, displays)]
    if not found:
        folded = wanted.casefold()
        found = [item for item in locations if folded in [key.casefold() for key in _location_keys(item, displays)]]
    unique, seen = [], set()
    for item in found:
        key = (item.get("id"), item.get("variable"), str(item.get("value")))
        if key not in seen:
            seen.add(key)
            unique.append(item)
    if len(unique) == 1:
        return unique[0]
    if len(unique) > 1:
        ids = [str(item.get("id", "")) for item in unique]
        raise SelectionError(409, "ambiguous_step", "several start Steps are named {!r}; pass the id: {}".format(wanted, ids),
                             {"candidates": ids})
    folded = wanted.casefold()
    near = [step_name(item) for item in locations
            if folded in " ".join(_location_keys(item, ()) + [str(item.get("description", ""))]).casefold()]
    if not near:   # a typo: the closest names instead
        names = {step_name(item).casefold(): step_name(item) for item in locations}
        near = [names[key] for key in difflib.get_close_matches(folded, list(names), n=NEAR_MATCH_LIMIT, cutoff=0.75)]
    raise SelectionError(404, "step_not_found",
                         "no start Step named {!r} among {} candidates (run-dialog --list-steps --filter TEXT)".format(
                             wanted, len(locations)),
                         {"near": near[:NEAR_MATCH_LIMIT], "near_count": len(near), "candidates_total": len(locations)})


def debug_attribute(option):
    return str(option.get("attribute") or option.get("id") or "")


def resolve_debug_names(options, wanted):
    """Map the requested names onto the dialog's debug attributes (exact, else case-insensitive)."""
    attributes = [debug_attribute(option) for option in options if debug_attribute(option)]
    resolved, unknown = {}, []
    for name, value in wanted.items():
        if name in attributes:
            resolved[name] = bool(value)
            continue
        folded = [attribute for attribute in attributes if attribute.casefold() == name.casefold()]
        if len(folded) == 1:
            resolved[folded[0]] = bool(value)
        else:
            unknown.append(name)
    if unknown:
        raise SelectionError(404, "unknown_debug_option", "no debug item {} here; available: {}".format(unknown, attributes),
                             {"unknown": unknown, "available": attributes})
    return resolved


def filter_locations(locations, text):
    needle = str(text or "").strip().casefold()
    if not needle:
        return list(locations)
    return [item for item in locations
            if needle in " ".join(_location_keys(item, ()) + [str(item.get("description", ""))]).casefold()]


# ------------------------------------------------------------------ targets
class _Target:
    source = ""
    allows_special = False

    def prepare(self):
        """Bring the target up to date before reading it (Tk thread)."""

    def command(self):
        return ""

    def locations(self):
        return []

    def debug_options(self):
        return []

    def display_of(self, location):
        return ""

    def special_choice(self, step):
        return None

    def run_modes(self):
        return []

    def match_mode(self, mode):
        return match_run_mode(self.run_modes(), mode, self.command())

    def plan(self, step=None, debug=None, mode=None):
        """Validate ``step`` / ``debug`` / ``mode``; returns what ``apply`` will set.  Changes nothing."""
        plan = {"step": None, "special": None, "debug": {}, "mode": None}
        if mode is not None:
            if step is not None or debug:
                raise SelectionError(400, "mode_with_step",
                                     "a start tab (mode) starts at the Command's default: give it without step / "
                                     "debug (the GUI's tab has no Step or debug check boxes either)")
            plan["mode"] = self.match_mode(mode)
            return plan
        if step is not None:
            special = self.special_choice(step)
            if special is not None:
                plan["special"] = special
            else:
                plan["step"] = match_location(self.locations(), step, (self.display_of,))
        if debug:
            plan["debug"] = resolve_debug_names(self.debug_options(), debug)
            missing = [name for name in plan["debug"] if name not in self.debug_vars()]
            if missing:
                raise SelectionError(409, "debug_not_shown", "the dialog shows no check box for {}".format(missing),
                                     {"unknown": missing, "available": sorted(self.debug_vars())})
        return plan

    def debug_vars(self):
        return {}

    def debug_values(self):
        values = {}
        for name, var in self.debug_vars().items():
            try:
                values[name] = bool(var.get())
            except Exception:
                values[name] = None
        return values


class QuickRunTarget(_Target):
    """``CommandQuickRun``: the 開始位置 panel in the Commands tab or in its dialog."""

    allows_special = True

    def __init__(self, panel, source="quick_run_panel"):
        self.panel = panel
        self.source = source

    @staticmethod
    def _choices():
        import CommandQuickRun as quick
        return {"CURRENT": quick.CURRENT, "FIRST": quick.FIRST, "DEFAULT": quick.DEFAULT}

    def prepare(self):
        # Start does the same first (capture_before_start): a no-op unless the
        # selected Command or the InputSet changed since the panel was built.
        refresh = getattr(self.panel, "refresh", None)
        if callable(refresh):
            refresh()

    def command(self):
        return str(getattr(self.panel, "name", "") or "")

    def locations(self):
        return list(getattr(self.panel, "locations", None) or [])

    def debug_options(self):
        return list((getattr(self.panel, "options", None) or {}).get("debug_options", []) or [])

    def debug_vars(self):
        return dict(getattr(self.panel, "debug_vars", None) or {})

    def display_of(self, location):
        display = getattr(self.panel, "display", None)
        return str(display(location)) if callable(display) else ""

    def special_choice(self, step):
        choices = self._choices()
        alias = SPECIAL_STEP_ALIASES.get(str(step).strip().lower())
        if alias:
            return choices[alias]
        return step if step in choices.values() else None

    def run_modes(self):
        specs = getattr(self.panel, "mode_specs", None) or {}
        return [(str(key), str((spec or {}).get("label", key))) for key, spec in specs.items()]

    def match_mode(self, mode):
        try:
            return super().match_mode(mode)
        except SelectionError as error:
            # Not among the panel's tabs.  If the Command's COMMAND_RUN_MODES has no such tab either,
            # say so (unknown_mode / no_run_modes); otherwise the panel could not build it (its
            # builder failed, or the tabs changed since the Command was selected).
            reader = getattr(getattr(self.panel, "app", None), "_command_classes", None)
            try:
                owners = list(reader(self.command()) or []) if callable(reader) and self.command() else []
            except Exception:
                owners = []
            match_run_mode(run_modes(owners), mode, self.command())    # raises when the Command lacks it too
            raise SelectionError(409, "mode_not_shown", "the 開始位置 panel shows no tab {!r} ({}); see its status "
                                                        "line".format(str(mode), error.message), error.details)

    def apply(self, plan):
        panel = self.panel
        if plan.get("mode") is not None:
            panel.mode.set(plan["mode"])
            show = getattr(panel, "show_mode", None)
            if callable(show):
                show()
        if plan["step"] is not None or plan["special"] is not None:
            mode = getattr(panel, "mode", None)
            if mode is not None and mode.get():
                # A Step belongs to the Story tab; leave an extra start tab (おくりものループ).
                mode.set("")
                show = getattr(panel, "show_mode", None)
                if callable(show):
                    show()
            panel.choice.set(plan["special"] if plan["special"] is not None else self.display_of(plan["step"]))
            # Keeps a Step hidden by the search/scope filter (refresh_choices appends it) and describes it.
            panel.refresh_choices()
        variables = self.debug_vars()
        for name, value in plan["debug"].items():
            variables[name].set(bool(value))

    def snapshot(self):
        panel = self.panel
        choices = self._choices()
        choice = str(panel.choice.get())
        location = None
        try:
            if choice == choices["CURRENT"]:
                location = panel.current()
            elif choice == choices["FIRST"]:
                locations = self.locations()
                location = locations[0] if locations else None
            else:
                location = (getattr(panel, "mapping", None) or {}).get(choice)
        except Exception:
            location = None
        mode_var = getattr(panel, "mode", None)
        mode = str(mode_var.get()) if mode_var is not None else ""
        specs = getattr(panel, "mode_specs", None) or {}
        status = getattr(panel, "status", None)
        return {"command": self.command(), "choice": choice,
                "start": location_summary(location, self.display_of(location) if location else ""),
                "debug": self.debug_values(),
                "status_text": str(status.get()) if status is not None else "",
                "tab": "ストーリー" if not mode else str((specs.get(mode) or {}).get("label", mode)),
                "run_mode": mode or None}


class StepSettingsTarget(_Target):
    """``Window._prompt_command_run_settings``'s Toplevel, through its ``controls``."""

    source = "step_settings"

    def __init__(self, controls):
        self.controls = controls

    def command(self):
        return str(self.controls.get("command", "") or "")

    def locations(self):
        return list(self.controls.get("locations") or [])

    def debug_options(self):
        return list(self.controls.get("debug_options") or [])

    def debug_vars(self):
        return dict(self.controls.get("debug") or {})

    def display_of(self, location):
        find = self.controls.get("display")
        return str(find(location) or "") if callable(find) else ""

    def special_choice(self, step):
        if str(step).strip().lower() in SPECIAL_STEP_ALIASES:
            raise SelectionError(400, "unsupported_step",
                                 "current / first / default are choices of the 開始位置 panel; the Step実行設定 "
                                 "dialog takes a Step name (its 「Commands既定で開始」 is a separate button)")
        return None

    def apply(self, plan):
        if plan["step"] is not None:
            display = self.display_of(plan["step"])
            if not display:
                raise SelectionError(409, "step_not_shown", "the dialog cannot show {!r}".format(step_name(plan["step"])))
            self.controls["start"].set(display)
            refresh = self.controls.get("refresh")
            if callable(refresh):
                refresh()
        variables = self.debug_vars()
        for name, value in plan["debug"].items():
            variables[name].set(bool(value))

    def snapshot(self):
        display = str(self.controls["start"].get())
        location = (self.controls.get("mapping") or {}).get(display)
        description = self.controls.get("description")
        return {"command": self.command(), "choice": display,
                "start": location_summary(location, display if location else ""),
                "debug": self.debug_values(),
                "status_text": str(description.get()) if description is not None else "",
                "tab": None}


class SourceOptions(_Target):
    """A Command's discovered run options with no dialog (listing, companion pane)."""

    def __init__(self, command, options, debug_values=None, source="command_source", allow_special=False,
                 run_modes=None):
        self._command = str(command or "")
        self.options = options or {}
        self.source = source
        self.allows_special = bool(allow_special)
        self._run_modes = list(run_modes or [])
        self._debug = {debug_attribute(option): bool(option.get("default", False))
                       for option in self.debug_options() if debug_attribute(option)}
        for name, value in (debug_values or {}).items():
            if name in self._debug:
                self._debug[name] = bool(value)

    def command(self):
        return self._command

    def locations(self):
        return list(self.options.get("locations") or [])

    def debug_options(self):
        return list(self.options.get("debug_options") or [])

    def debug_vars(self):
        return {name: _Value(value) for name, value in self._debug.items()}

    def run_modes(self):
        return list(self._run_modes)

    def special_choice(self, step):
        if self.allows_special:
            alias = SPECIAL_STEP_ALIASES.get(str(step).strip().lower())
            if alias:
                return alias
        elif str(step).strip().lower() in SPECIAL_STEP_ALIASES:
            raise SelectionError(400, "unsupported_step", "current / first / default need the 開始位置 panel; "
                                                          "pass a Step name")
        return None

    def snapshot(self, plan=None):
        plan = plan or {"step": None, "special": None, "debug": {}, "mode": None}
        values = dict(self._debug)
        values.update(plan.get("debug") or {})
        mode = plan.get("mode")
        return {"command": self._command, "choice": plan.get("special"),
                "start": location_summary(plan.get("step")), "debug": values,
                "status_text": "",
                "tab": None if mode is None else "ストーリー" if mode == "" else dict(self._run_modes).get(mode, mode),
                "run_mode": mode or None}

    def run_config(self, plan):
        """The ``command_start_overrides``-style config ``apply_command_run_options`` takes
        (with ``run_mode`` for a start tab: the companion pane's 「実行内容」, CompanionPane.apply_start_run_config)."""
        config = {"start": copy.deepcopy(plan.get("step") or {}), "end": {},
                  "debug": dict(plan.get("debug") or {}), "confirm": False,
                  "retry_on_failure": False, "max_retries": 1, "save_delete_user_number": 0,
                  "command_options": {}}
        if plan.get("mode"):
            config["run_mode"] = plan["mode"]
        return config


class _Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


# ------------------------------------------------------------------ results
def selection_changes(before, after):
    before = before or {}
    debug_before = before.get("debug") or {}
    changed_debug = [name for name, value in (after.get("debug") or {}).items() if debug_before.get(name) != value]
    return {"start": (before.get("start") or {}).get("id") != (after.get("start") or {}).get("id")
            or before.get("choice") != after.get("choice"),
            "debug": changed_debug}


def step_listing(target, text="", limit=100):
    locations = target.locations()
    matched = filter_locations(locations, text)
    limit = max(1, min(5000, int(limit or 100)))
    values = target.debug_values()
    return {"source": target.source, "command": target.command(), "total": len(locations),
            "matched": len(matched), "truncated": len(matched) > limit, "filter": str(text or ""),
            "steps": [location_summary(item, limit=LIST_DESCRIPTION_LIMIT) for item in matched[:limit]],
            "debug_options": [{"attribute": debug_attribute(option), "label": str(option.get("label", "")),
                               "default": bool(option.get("default", False)),
                               "value": values.get(debug_attribute(option))}
                              for option in target.debug_options() if debug_attribute(option)],
            "special_steps": sorted(SPECIAL_STEP_ALIASES) if target.allows_special else []}


def describe_selection(result):
    """One Output#2 line for a selection (and the button pressed with it)."""
    start = result.get("start") or {}
    debug = result.get("debug") or {}
    flags = " ".join("{}={}".format(name, int(bool(value))) for name, value in debug.items() if value is not None)
    text = "[Claude Codeブリッジ] 開始位置（{}）: {} 開始「{}」 デバッグ {}".format(
        result.get("source") or "-", result.get("command") or "-",
        start.get("name") or result.get("choice") or "Commands既定", flags or "-")
    if result.get("run_mode"):
        text += " タブ「{}」".format(result.get("tab") or result["run_mode"])
    pressed = result.get("pressed")
    if isinstance(pressed, dict) and pressed.get("button"):
        text += " → 「{}」を押しました（{}）".format(pressed["button"].get("text"),
                                                "閉じた" if pressed.get("closed") else "まだ開いている")
    elif result.get("start_pressed"):
        text += " → Start を押しました"
    else:
        text += "（開始ボタンは押していません）"
    return text
