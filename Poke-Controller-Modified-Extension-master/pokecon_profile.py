#!/usr/bin/env python3
"""pokecon_profile.py - prepare a PokeCon profile folder without starting PokeCon.

InputSets live per profile in ``SerialController/profiles/<profile>/input_sets.json``.
A second PokeCon process (``Window.py --profile switch_no3``) therefore starts
with no InputSet of its own.  This tool copies one from another profile, adds the
combined set the startup code looks for, and sets that combined set as the
startup default so the second PokeCon opens its camera and Serial right away,
without the startup prompt.

Examples
--------
  python pokecon_profile.py list
  python pokecon_profile.py list --profile switch_no3
  python pokecon_profile.py copy-input-set Switch_No3 --from default --to switch_no3 --startup
  python pokecon_profile.py copy-input-set Switch_No3 --from default --to switch_no3 --startup --copy-settings

Standard library only.  It never deletes anything and refuses to overwrite an
existing InputSet unless ``--force`` is given.

注記（2026-11-02 15:05）: ユーザー判断で PokeCon を 2 つ起動する運用はしない（PC のスペック不足。
主側の「2画面」が同じカメラを掴み、2 台目が「CameraはほかのPokeConで使用中」になった）。
このツールと PokeCon_2台目起動.bat は参考として残す。実機未確認。
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
PROFILES_DIR = os.path.join(ROOT, "SerialController", "profiles")
EMPTY_INPUT_SETS = {"schema_version": 1, "input_sets": {}, "combined_sets": {}, "startup": {}, "command_debug_tools": {}}


def profile_dir(profile, profiles_dir=None):
    return os.path.join(profiles_dir or PROFILES_DIR, str(profile))


def input_sets_path(profile, profiles_dir=None):
    return os.path.join(profile_dir(profile, profiles_dir), "input_sets.json")


def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return copy.deepcopy(default)
    if not isinstance(data, dict):
        raise ValueError("{} is not a JSON object".format(path))
    return data


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = "{}.{}.tmp".format(path, os.getpid())
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def load_input_sets(profile, profiles_dir=None):
    data = read_json(input_sets_path(profile, profiles_dir), EMPTY_INPUT_SETS)
    for key, default in EMPTY_INPUT_SETS.items():
        data.setdefault(key, copy.deepcopy(default))
    return data


def describe_profile(profile, profiles_dir=None):
    data = load_input_sets(profile, profiles_dir)
    sets = {}
    for name, item in data.get("input_sets", {}).items():
        camera = item.get("camera", {}) if isinstance(item, dict) else {}
        serial = item.get("serial", {}) if isinstance(item, dict) else {}
        recording = item.get("recording", {}) if isinstance(item, dict) else {}
        sets[name] = {"camera": camera.get("device_value") or camera.get("source_type", ""),
                      "serial": serial.get("port") if serial.get("enabled") else None,
                      "recording_dir": recording.get("output_dir", "")}
    return {"profile": profile, "path": input_sets_path(profile, profiles_dir),
            "exists": os.path.isfile(input_sets_path(profile, profiles_dir)),
            "input_sets": sets,
            "combined_sets": {name: item.get("input_set") for name, item in data.get("combined_sets", {}).items()
                              if isinstance(item, dict)},
            "startup": data.get("startup", {}),
            "settings_ini": os.path.isfile(os.path.join(profile_dir(profile, profiles_dir), "settings.ini"))}


def list_profiles(profiles_dir=None):
    base = profiles_dir or PROFILES_DIR
    try:
        names = sorted(name for name in os.listdir(base)
                       if os.path.isfile(os.path.join(base, name, "input_sets.json")))
    except OSError:
        names = []
    return names


def copy_input_set(name, source, target, combined=None, startup=True, prompt=False, force=False,
                   copy_settings=False, profiles_dir=None):
    """Copy InputSet ``name`` from profile ``source`` into profile ``target``.

    Adds (or reuses) a combined set pointing at it, copies the recording preset
    that combined set references, and optionally makes it the startup default.
    """
    if source == target:
        raise ValueError("--from and --to must differ")
    source_data = load_input_sets(source, profiles_dir)
    item = source_data.get("input_sets", {}).get(name)
    if not isinstance(item, dict):
        raise KeyError("profile {!r} has no InputSet {!r}; available: {}".format(
            source, name, sorted(source_data.get("input_sets", {}))))
    target_path = input_sets_path(target, profiles_dir)
    target_data = load_input_sets(target, profiles_dir)
    if name in target_data["input_sets"] and not force:
        raise FileExistsError("profile {!r} already has InputSet {!r} (use --force to replace it)".format(target, name))
    target_data["schema_version"] = max(int(target_data.get("schema_version", 1) or 1),
                                        int(source_data.get("schema_version", 1) or 1))
    target_data["input_sets"][name] = copy.deepcopy(item)
    # The startup code selects a *combined* set (InputSet + recording preset).
    existing = [key for key, value in source_data.get("combined_sets", {}).items()
                if isinstance(value, dict) and value.get("input_set") == name]
    combined_name = combined or (existing[0] if existing else "PokeCon_" + name)
    combined_item = copy.deepcopy(source_data.get("combined_sets", {}).get(combined_name)) \
        if combined_name in source_data.get("combined_sets", {}) else None
    if not isinstance(combined_item, dict) or combined_item.get("input_set") != name:
        combined_item = {"input_set": name, "recording_set": ""}
    target_data["combined_sets"][combined_name] = combined_item
    copied_preset = False
    preset_name = str(combined_item.get("recording_set", "") or "")
    if preset_name:
        source_presets = read_json(os.path.join(profile_dir(source, profiles_dir), "recording_presets.json"), {})
        if preset_name in source_presets:
            target_presets_path = os.path.join(profile_dir(target, profiles_dir), "recording_presets.json")
            target_presets = read_json(target_presets_path, {})
            if preset_name not in target_presets:
                target_presets[preset_name] = copy.deepcopy(source_presets[preset_name])
                write_json(target_presets_path, target_presets)
                copied_preset = True
    if startup:
        updated = dict(target_data.get("startup", {}))
        updated.update({"prompt": bool(prompt), "default": combined_name,
                        "maximized": bool(updated.get("maximized", False))})
        target_data["startup"] = updated
    write_json(target_path, target_data)
    settings_copied = False
    if copy_settings:
        source_settings = os.path.join(profile_dir(source, profiles_dir), "settings.ini")
        target_settings = os.path.join(profile_dir(target, profiles_dir), "settings.ini")
        if os.path.isfile(source_settings) and not os.path.isfile(target_settings):
            shutil.copy2(source_settings, target_settings)
            settings_copied = True
    return {"ok": True, "input_set": name, "from": source, "to": target, "path": target_path,
            "combined_set": combined_name, "recording_set": preset_name, "recording_preset_copied": copied_preset,
            "startup": target_data.get("startup", {}), "settings_copied": settings_copied,
            "note": "start it with: PokeCon_2台目起動.bat {}  (Window.py --profile {})".format(target, target)}


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profiles-dir", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--pretty", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="profiles, or one profile's InputSets / combined sets / startup")
    listing.add_argument("--profile", default=None)
    copy_cmd = commands.add_parser("copy-input-set", help="copy an InputSet into another profile and make it the startup default")
    copy_cmd.add_argument("name", help="InputSet name, e.g. Switch_No3")
    copy_cmd.add_argument("--from", dest="source", default="default", help="source profile (default: default)")
    copy_cmd.add_argument("--to", dest="target", required=True, help="target profile, e.g. switch_no3")
    copy_cmd.add_argument("--combined", default=None, help="combined set name (default: the source's, or PokeCon_<name>)")
    copy_cmd.add_argument("--startup", dest="startup", action="store_true", default=True,
                          help="make it the startup default without the startup prompt (default)")
    copy_cmd.add_argument("--no-startup", dest="startup", action="store_false", help="do not touch the startup section")
    copy_cmd.add_argument("--prompt", action="store_true", help="keep the startup InputSet prompt on")
    copy_cmd.add_argument("--force", action="store_true", help="replace an existing InputSet of the same name")
    copy_cmd.add_argument("--copy-settings", action="store_true", help="also copy settings.ini when the target has none")
    return parser


def run(args):
    if args.command == "list":
        if args.profile:
            return describe_profile(args.profile, args.profiles_dir)
        return {"profiles_dir": args.profiles_dir or PROFILES_DIR, "profiles": list_profiles(args.profiles_dir)}
    if args.command == "copy-input-set":
        return copy_input_set(args.name, args.source, args.target, combined=args.combined, startup=args.startup,
                              prompt=args.prompt, force=args.force, copy_settings=args.copy_settings,
                              profiles_dir=args.profiles_dir)
    raise SystemExit("unknown command")


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    args = build_parser().parse_args(argv)
    try:
        result = run(args)
    except (KeyError, ValueError, FileExistsError, OSError) as error:
        print(json.dumps({"ok": False, "error": type(error).__name__, "message": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
