#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""テンプレート画像の重複・同名別内容・未使用候補を一覧にする（読み取り専用）。

画像もソースも変更・削除しない。結果を見て、消すかどうかは人が決める。

使い方（Poke-Controller-Modified-Extension-master で）:
    .venv314\\Scripts\\python.exe DevStudio\\TemplateImageAudit.py
    .venv314\\Scripts\\python.exe DevStudio\\TemplateImageAudit.py --out reports\\template_image_audit.md

未使用の判定は「ファイル名がどのソース・JSON にも書かれていない」こと。
"num_" + str(i) + ".png" のように実行時に組み立てる名前や、フォルダーを
os.listdir / glob で読む使い方は検出できないので、未使用「候補」として扱う。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import re
import sys

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp")
SOURCE_EXTENSIONS = (".py", ".pyw", ".pyfrag", ".json")
# CLAUDE.md「読まないもの」と同じ、実行時の記録・退避・キャッシュ。
SKIP_DIRECTORIES = frozenset(name.lower() for name in (
    "__pycache__", "log", "Controller_Log", "Captures", "Captures_Area", "Recordings",
    "OperationSessions", "CommandsRecording", "ExecutionPaths", "Debug_A_Check",
    "AiAssist", "DetectionMargin", "_archive", "bk", "Backups", "test_results",
    "run_reports", "frames", "evidence", ".codex_tmp", "_codex_tmp", ".codex_backups",
    ".pytest_cache", ".video_analysis", ".git", "profiles", "db",
))
SKIP_DIRECTORY_PREFIXES = (".venv", "za_story_reset_audit_")
MAX_SOURCE_BYTES = 20 * 1024 * 1024
# 拡張子を先に見つけてから前へたどる。「区切り以外の連続+拡張子」を 1 本の正規表現で
# 書くと、空白のない巨大 JSON で後戻りが増えて数分かかる。
_IMAGE_SUFFIX = re.compile(r"\.(?:png|jpe?g|bmp)(?![A-Za-z0-9_])", re.IGNORECASE)
_NAME_BREAK = re.compile(r"""[\s"'<>|*?:,()\[\]{}=;/\\]""")
MAX_NAME_LENGTH = 200
_WORD = re.compile(r"[^\W\d]\w{3,}")
_TRAILING_DIGITS = re.compile(r"\d+$")


def _skip_directory(name):
    lowered = name.lower()
    return lowered in SKIP_DIRECTORIES or lowered.startswith(SKIP_DIRECTORY_PREFIXES)


def walk_files(root, extensions):
    """root 以下の対象拡張子のファイルを、除外フォルダーを避けて列挙する。"""
    for directory, names, files in os.walk(root):
        names[:] = sorted(name for name in names if not _skip_directory(name))
        for name in sorted(files):
            lowered = name.lower()
            if lowered.endswith(extensions) and not lowered.endswith(".project.json"):
                yield os.path.join(directory, name)


def file_digest(path):
    digest = hashlib.sha1()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def template_tail(path):
    """最後の Template フォルダーより後ろの相対パス。Template 配下でなければ None。"""
    parts = os.path.normpath(path).split(os.sep)
    for index in range(len(parts) - 2, -1, -1):
        if parts[index].lower() == "template":
            return "/".join(parts[index + 1:]).lower()
    return None


def referenced_names(text):
    """ソース文字列に現れる画像ファイル名（小文字・フォルダーなし）の集合。"""
    names = set()
    for match in _IMAGE_SUFFIX.finditer(text):
        start = max(0, match.start() - MAX_NAME_LENGTH)
        stem = _NAME_BREAK.split(text[start:match.start()])[-1]
        if stem:
            names.add((stem + match.group(0)).lower())
    return names


def built_at_runtime(file_name, names, words):
    """f"{place}_name.png" や "digit_" + str(i) のように組み立てている可能性があるか。"""
    lowered = file_name.lower()
    if any(lowered != name and lowered.endswith(name)
           for name in names if name[0] in "_-"):
        return True
    stem = os.path.splitext(lowered)[0]
    prefix = _TRAILING_DIGITS.sub("", stem)
    return prefix != stem and len(prefix) >= 4 and prefix in words


def collect_references(source_roots):
    names, words, scanned, skipped = set(), set(), 0, []
    for root in source_roots:
        for path in walk_files(root, SOURCE_EXTENSIONS):
            try:
                if os.path.getsize(path) > MAX_SOURCE_BYTES:
                    skipped.append(path)
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as stream:
                    text = stream.read()
                names |= referenced_names(text)
                if not path.lower().endswith(".json"):
                    words.update(word.lower() for word in _WORD.findall(text))
                scanned += 1
            except OSError:
                skipped.append(path)
    return names, words, scanned, skipped


def audit(image_roots, source_roots):
    images = []
    for root in image_roots:
        for path in walk_files(root, IMAGE_EXTENSIONS):
            try:
                images.append({"path": path, "size": os.path.getsize(path),
                               "digest": file_digest(path)})
            except OSError:
                continue
    by_digest, by_tail = {}, {}
    for image in images:
        by_digest.setdefault(image["digest"], []).append(image)
        tail = template_tail(image["path"])
        if tail is not None:
            by_tail.setdefault(tail, []).append(image)
    duplicates = sorted(
        (group for group in by_digest.values() if len(group) > 1),
        key=lambda group: (-group[0]["size"] * (len(group) - 1), group[0]["path"]))
    conflicts = sorted(
        (group for group in by_tail.values()
         if len({image["digest"] for image in group}) > 1),
        key=lambda group: group[0]["path"])
    names, words, scanned, skipped = collect_references(source_roots)
    unused, maybe_built = [], []
    for image in sorted(images, key=lambda image: image["path"]):
        file_name = os.path.basename(image["path"])
        if file_name.lower() in names:
            continue
        (maybe_built if built_at_runtime(file_name, names, words) else unused).append(image)
    return {
        "images": images, "duplicates": duplicates, "conflicts": conflicts,
        "unused": unused, "maybe_built": maybe_built,
        "sources_scanned": scanned, "sources_skipped": skipped,
        "wasted_bytes": sum(group[0]["size"] * (len(group) - 1) for group in duplicates),
    }


def _megabytes(size):
    return "{:.1f}MB".format(size / (1024.0 * 1024.0))


def format_summary(result):
    return "\n".join((
        "画像 {} 件 / 確認したソース・JSON {} 件".format(
            len(result["images"]), result["sources_scanned"]),
        "同じ内容の重複: {} 組（余分 {} 件、{}）".format(
            len(result["duplicates"]),
            sum(len(group) - 1 for group in result["duplicates"]),
            _megabytes(result["wasted_bytes"])),
        "Template 配下で同じ相対パスなのに内容が違う: {} 組".format(len(result["conflicts"])),
        "未使用候補（ファイル名がどのソースにもない）: {} 件（{}）".format(
            len(result["unused"]), _megabytes(sum(image["size"] for image in result["unused"]))),
        "名前を実行時に組み立てている可能性があり、未使用候補から外したもの: {} 件".format(
            len(result["maybe_built"])),
    ))


def format_report(result, base, limit=0):
    def relative(path):
        return os.path.relpath(path, base).replace(os.sep, "/")

    def clipped(rows):
        return rows if limit <= 0 else rows[:limit]

    lines = ["# テンプレート画像の監査",
             "", "作成: {}".format(datetime.datetime.now().strftime("%Y-%m-%d %H:%M")),
             "", format_summary(result).replace("\n", "  \n"), "",
             "このレポートは一覧だけで、画像は変更・削除していない。", "",
             "## 同じ内容の重複", ""]
    for group in clipped(result["duplicates"]):
        lines.append("- {} バイト × {} 件".format(group[0]["size"], len(group)))
        lines.extend("  - `{}`".format(relative(image["path"])) for image in group)
    lines += ["", "## Template 配下で同じ相対パスなのに内容が違う", "",
              "片方だけ更新された可能性がある。どちらが使われるかは Commands のテンプレートパス設定による。", ""]
    for group in clipped(result["conflicts"]):
        lines.append("- `{}`".format(template_tail(group[0]["path"])))
        for image in group:
            modified = datetime.datetime.fromtimestamp(
                os.path.getmtime(image["path"])).strftime("%Y-%m-%d %H:%M")
            lines.append("  - `{}`（{} バイト、更新 {}、sha1 {}）".format(
                relative(image["path"]), image["size"], modified, image["digest"][:8]))
    lines += ["", "## 未使用候補", "",
              "ファイル名がどのソース・JSON にも書かれていない画像。実行時に組み立てる名前や、"
              "フォルダーごと読み込む使い方は検出できない。", ""]
    def by_directory_lines(images):
        by_directory = {}
        for image in images:
            by_directory.setdefault(os.path.dirname(image["path"]), []).append(image)
        for directory in clipped(sorted(by_directory)):
            group = by_directory[directory]
            yield "- `{}/`（{} 件、{}）: {}".format(
                relative(directory), len(group),
                _megabytes(sum(image["size"] for image in group)),
                ", ".join(os.path.basename(image["path"]) for image in group))

    lines.extend(by_directory_lines(result["unused"]))
    lines += ["", "## 名前を実行時に組み立てている可能性があるもの", "",
              "ファイル名そのものはソースにないが、末尾（例: `_name.png`）や連番の前の部分"
              "（例: `digit_`）がソースにある。未使用候補には入れていない。", ""]
    lines.extend(by_directory_lines(result["maybe_built"]))
    if result["sources_skipped"]:
        lines += ["", "## 読まなかったソース（20MB 超または読み取り失敗）", ""]
        lines.extend("- `{}`".format(relative(path)) for path in result["sources_skipped"])
    return "\n".join(lines) + "\n"


def default_roots():
    project = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    serial = os.path.join(project, "SerialController")
    image_roots = [os.path.join(serial, "Template"),
                   os.path.join(serial, "Commands", "PythonCommands")]
    source_roots = [serial] + [os.path.join(project, name) for name in (
        "DevStudio", "PokeConStudio", "AiCollabStudio", "VideoAnalysisStudio")]
    return project, image_roots, [root for root in source_roots if os.path.isdir(root)]


def main(argv=None):
    project, image_roots, source_roots = default_roots()
    parser = argparse.ArgumentParser(description="テンプレート画像の重複・未使用候補を一覧にする（読み取り専用）")
    parser.add_argument("--image-root", action="append",
                        help="画像を探すフォルダー（複数指定可。既定は Template と PythonCommands）")
    parser.add_argument("--source-root", action="append",
                        help="参照を探すフォルダー（複数指定可。既定は SerialController と各 Studio）")
    parser.add_argument("--out", help="詳細レポート（Markdown）の保存先")
    parser.add_argument("--limit", type=int, default=0, help="各節の表示件数の上限（0 は全件）")
    options = parser.parse_args(argv)
    result = audit(options.image_root or image_roots, options.source_root or source_roots)
    print(format_summary(result))
    if options.out:
        with open(options.out, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(format_report(result, project, options.limit))
        print("詳細: " + os.path.abspath(options.out))
    else:
        print("詳細は --out で Markdown に保存できます。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
