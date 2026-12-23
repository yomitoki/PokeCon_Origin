"""Keep only the most recent hours of recordings (録画の時間保持).

Recording session folders live under the InputSet's output directory as
``YYYYmmdd_HHMMSS_ffffff`` (plain sessions), ``..._Commands_merged`` (protected
merged Commands recordings) and ``..._Commands_merged.building-<id>`` (a merge
still being written).  ``scan_recordings`` lists the session folders older than
the retention window and ``prune_recordings`` deletes them; the caller passes
the folders that must survive regardless of age (the active recording, chunks
still waiting for a merge, pending YouTube uploads).  Folders whose names do not
carry a session stamp are never touched.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil

DEFAULT_RETENTION_HOURS = 3.0
FINALIZE_MANIFEST_NAME = "mp4_finalize_job.json"     # Recording.FINALIZE_MANIFEST_NAME
IN_PROGRESS_MARKER = ".building-"
MERGED_SUFFIX = "_Commands_merged"
SESSION_STAMP = re.compile(r"^(?P<stamp>\d{8}_\d{6}_\d{6})(?P<suffix>.*)$")
SECONDARY_SUBDIR = "secondary"
UPLOAD_DONE_STATUSES = ("completed", "cancelled", "invalid")


def normalize_path(path):
    return os.path.normcase(os.path.abspath(str(path)))


def session_started_at(name):
    """The start time encoded in a session folder name, or None when it has none."""
    match = SESSION_STAMP.match(str(name))
    if not match:
        return None
    try:
        return datetime.datetime.strptime(match.group("stamp"), "%Y%m%d_%H%M%S_%f")
    except ValueError:
        return None


def session_kind(name):
    if IN_PROGRESS_MARKER in name:
        return "in_progress"
    if name.endswith(MERGED_SUFFIX):
        return "merged"
    return "session"


def recording_roots(output_dirs):
    """The output directories plus their ``secondary`` (companion pane) sub-folders that exist."""
    roots = []
    for output_dir in output_dirs:
        base = os.path.abspath(str(output_dir or "Recordings"))
        for candidate in (base, os.path.join(base, SECONDARY_SUBDIR)):
            if os.path.isdir(candidate) and normalize_path(candidate) not in {normalize_path(root) for root in roots}:
                roots.append(candidate)
    return roots


def folder_bytes(path):
    total = 0
    for directory, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(directory, name))
            except OSError:
                pass
    return total


def scan_recordings(output_dirs, keep_hours, now=None, excluded=None):
    """Plan a prune: session folders older than ``keep_hours`` that nothing protects.

    ``excluded`` maps a folder path to the reason it must stay.  ``keep_hours``
    of 0 or less disables pruning (the plan is empty and says so).
    """
    now = now or datetime.datetime.now()
    try:
        keep_hours = float(keep_hours)
    except (TypeError, ValueError):
        keep_hours = DEFAULT_RETENTION_HOURS
    excluded = {normalize_path(path): reason for path, reason in (excluded or {}).items() if path}
    roots = recording_roots(output_dirs)
    plan = {"keep_hours": keep_hours, "now": now.isoformat(timespec="seconds"),
            "cutoff": (now - datetime.timedelta(hours=max(0.0, keep_hours))).isoformat(timespec="seconds"),
            "roots": roots, "disabled": keep_hours <= 0, "candidates": [], "skipped": [], "recent": 0,
            "ignored": 0, "candidate_bytes": 0}
    if plan["disabled"]:
        return plan
    for root in roots:
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name = entry.name
            started = session_started_at(name)
            if started is None:
                plan["ignored"] += 1          # not a recording session folder: never touched
                continue
            path = os.path.join(root, name)
            kind = session_kind(name)
            if kind == "in_progress":
                plan["skipped"].append({"path": path, "reason": "in_progress"})
                continue
            reason = excluded.get(normalize_path(path))
            if reason:
                plan["skipped"].append({"path": path, "reason": reason})
                continue
            if os.path.isfile(os.path.join(path, FINALIZE_MANIFEST_NAME)):
                plan["skipped"].append({"path": path, "reason": "finalizing"})
                continue
            age_hours = (now - started).total_seconds() / 3600.0
            if age_hours < keep_hours:
                plan["recent"] += 1
                continue
            size = folder_bytes(path)
            plan["candidates"].append({"path": path, "name": name, "kind": kind,
                                       "started_at": started.isoformat(timespec="seconds"),
                                       "age_hours": round(age_hours, 2), "bytes": size})
            plan["candidate_bytes"] += size
    plan["candidates"].sort(key=lambda item: item["started_at"])
    return plan


def prune_recordings(plan, dry_run=False, remover=shutil.rmtree):
    """Delete the plan's candidates (unless ``dry_run``) and report what happened."""
    result = {"dry_run": bool(dry_run), "keep_hours": plan.get("keep_hours"), "cutoff": plan.get("cutoff"),
              "deleted": [], "freed_bytes": 0, "errors": [], "skipped": list(plan.get("skipped", [])),
              "recent": plan.get("recent", 0), "disabled": bool(plan.get("disabled"))}
    for item in plan.get("candidates", []):
        if dry_run:
            result["deleted"].append(dict(item))
            result["freed_bytes"] += item.get("bytes", 0)
            continue
        try:
            remover(item["path"])
        except Exception as error:   # keep going; report every failure
            result["errors"].append({"path": item["path"], "error": str(error)})
            continue
        result["deleted"].append(dict(item))
        result["freed_bytes"] += item.get("bytes", 0)
    return result


def pending_upload_dirs(queue_dir):
    """Session folders referenced by YouTube upload jobs that are not finished yet."""
    protected = {}
    try:
        names = [name for name in os.listdir(queue_dir) if name.endswith(".json")]
    except (OSError, TypeError):
        return protected
    for name in names:
        try:
            with open(os.path.join(queue_dir, name), "r", encoding="utf-8") as handle:
                job = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(job, dict):
            continue
        status = str(job.get("status", "") or "")
        if status in UPLOAD_DONE_STATUSES:
            continue
        for key in ("session_dir", "media_path"):
            value = job.get(key)
            if value:
                folder = value if key == "session_dir" else os.path.dirname(str(value))
                protected[normalize_path(folder)] = "youtube_upload:" + (status or "pending")
    return protected


def describe(result, reason=""):
    """One Japanese line for the Output panel / log."""
    head = "[録画の時間保持]" + ("（{}）".format(reason) if reason else "")
    if result.get("disabled"):
        return head + " 保持時間 0 のため削除しません"
    count = len(result.get("deleted", []))
    freed = result.get("freed_bytes", 0) / (1024.0 ** 3)
    body = "{}{} 件 {:.2f} GB（{:g} 時間より古い録画）".format(
        "削除候補 " if result.get("dry_run") else "削除 ", count, freed, result.get("keep_hours") or 0)
    if result.get("deleted"):
        body += ": " + "、".join(os.path.basename(item["path"]) for item in result["deleted"][:6])
        if count > 6:
            body += " ほか{}件".format(count - 6)
    skipped = result.get("skipped", [])
    if skipped:
        body += " ／ 残した {} 件（{}）".format(len(skipped), "、".join(sorted({item["reason"] for item in skipped})))
    if result.get("errors"):
        body += " ／ 失敗 {} 件: {}".format(len(result["errors"]), result["errors"][0].get("error", ""))
    return head + " " + body
