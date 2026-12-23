"""AI 共同開発スタジオの CLI。AI は GUI を操作せず、これで 1 場面ずつ小さく読み書きする。

  python aicollab.py report
  python aicollab.py next --colors red,yellow --status 未分析
  python aicollab.py show S123
  python aicollab.py frames S123 --n 6
  python aicollab.py set S123 --status 方針あり --policy "…"
  python aicollab.py note S123 "…"
  python aicollab.py ask S123 "…" --frame 2104.5
  python aicollab.py attempt S123 --result fail --packet packets/fail_…
  python aicollab.py build            # 差し込みで coverage.json を作り直す

作業フォルダーは --ws、無ければ環境変数 AICOLLAB_WS、無ければ settings.json の default_workspace。
"""
import argparse
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from plugin_api import load_plugin  # noqa: E402
from workbook import COLOR_NAMES, STATUS_LEVELS, Workspace, load_json  # noqa: E402

COLOR_ALIASES = {"緑": "green", "黄": "yellow", "赤": "red", "g": "green", "y": "yellow", "r": "red"}


def default_workspace():
    if os.environ.get("AICOLLAB_WS"):
        return os.environ["AICOLLAB_WS"]
    path = (load_json(os.path.join(HERE, "settings.json"), {}) or {}).get("default_workspace")
    return os.path.normpath(os.path.join(HERE, path)) if path else os.getcwd()


def split_list(value):
    return [x.strip() for x in value.split(",") if x.strip()] if value else None


def filters_from(args):
    colors = split_list(getattr(args, "colors", None))
    if colors:
        colors = [COLOR_ALIASES.get(c, c) for c in colors]
    return {"colors": colors, "statuses": split_list(getattr(args, "status", None)),
            "group": getattr(args, "group", None), "text": getattr(args, "text", None)}


def steps_label(scene):
    steps = scene.get("legacy_steps") or []
    if not steps:
        return "-"
    short = ["%s_%s" % (s[0], s[-3:]) if len(s) > 4 else s for s in steps]
    return short[0] if len(short) == 1 else "%s〜%s" % (short[0], short[-1].split("_")[-1])


def brief(ws, sc):
    e = ws.entry(sc)
    open_q = sum(1 for q in e["questions"] if not q.get("answer"))
    hard = [g for g in sc.get("segments", []) if g["prediction"] != "green"]
    reason = "；".join(sorted({g["reason"].split("（")[0] for g in hard}))[:60]
    return "%s %s %.1f+%.1f秒 %s %s 直し%d 試行%d%s %s" % (
        sc["id"], steps_label(sc), sc["start"], sc["end"] - sc["start"], COLOR_NAMES.get(sc.get("prediction"), "?"),
        e["status"], sc.get("fix_count", 0), len(e["attempts"]), " 質問%d" % open_q if open_q else "", reason)


def show_text(ws, sc):
    e = ws.entry(sc)
    restart = sc.get("restart") or {}
    lines = ["%s  キー %s  Step %s  %.1f〜%.1f（%.1f 秒）  予測 %s  状態 %s  直し %d  試行 %d" % (
        sc["id"], sc["key"], steps_label(sc), sc["start"], sc["end"], sc["end"] - sc["start"],
        COLOR_NAMES.get(sc.get("prediction"), "?"), e["status"], sc.get("fix_count", 0), len(e["attempts"])),
        "やり直しの起点: %s %s%s" % (restart.get("kind", "-"), restart.get("key") or "",
                                 "（再開行 %s）" % restart["resume_row"] if restart.get("resume_row") else ""),
        "小区間:"]
    greens = []

    def flush():
        if greens:
            lines.append("  …緑 %d 区間（%.1f 秒: %s）" % (
                len(greens), sum(g["end"] - g["start"] for g in greens),
                "・".join(sorted({g["kind"] for g in greens}))))
            del greens[:]
    funcs, timed = {}, 0
    for g in sc.get("segments", []):
        for f in g.get("handled_by", []):
            funcs[f] = funcs.get(f, 0) + 1
        timed += g.get("timed_rows", 0)
        if g["prediction"] == "green":
            greens.append(g)
            continue
        flush()
        extra = []
        if g.get("buttons"):
            extra.append("ボタン " + "・".join(g["buttons"]))
        if g.get("handled_by"):
            extra.append("関数 " + "・".join(g["handled_by"]))
        if g.get("timed_rows"):
            extra.append("時間どおり %d 行" % g["timed_rows"])
        lines.append("  %.1f-%.1f %s %s %s%s" % (g["start"], g["end"], g["kind"], COLOR_NAMES[g["prediction"]],
                                                 g["reason"], "  [%s]" % "、".join(extra) if extra else ""))
    flush()
    lines.append("v2 の行（重なり）: 関数 %s／時間どおり %d" % (
        "・".join("%s×%d" % kv for kv in sorted(funcs.items())) or "-", timed))
    lines.append("方針: %s" % (e["policy"] or "-"))
    for n in e["notes"][-5:]:
        lines.append("メモ[%s %s]: %s" % (n.get("by"), (n.get("at") or "")[:16], n.get("text")))
    for q in e["questions"]:
        lines.append("質問 %s[%s]: %s%s" % (q["id"], "回答あり" if q.get("answer") else "未回答", q["text"],
                                         " → %s" % q["answer"] if q.get("answer") else ""))
    for a in e["attempts"][-3:]:
        lines.append("試行[%s %s]: %s %s" % (a.get("by"), (a.get("at") or "")[:16], a["result"], a.get("note") or ""))
    if e["patches"]:
        from patches import patches_for
        for p in patches_for(ws, sc):
            lines.append("差し替え: " + patch_line(p))
    return "\n".join(lines)


def cmd_report(ws, args):
    r = ws.report()
    print("場面 %d" % r["scenes"])
    print("色＼状態 " + " ".join(s for s in STATUS_LEVELS))
    for c, row in r["table"].items():
        print("%s %s" % (COLOR_NAMES[c], " ".join("%d" % row[s] for s in STATUS_LEVELS)))
    print("要ユーザー録画: %s" % (" ".join(r["need_recording"]) or "-"))
    for sid, qid, text in r["unanswered"]:
        print("未回答 %s %s: %s" % (sid, qid, text))
    if r["orphans"]:
        print("行き先なしの記録: %s" % " ".join(r["orphans"]))


def cmd_list(ws, args):
    rows = ws.filtered(**filters_from(args))
    for sc in rows[:args.limit]:
        print(brief(ws, sc))
    if len(rows) > args.limit:
        print("…ほか %d 場面" % (len(rows) - args.limit))


def cmd_next(ws, args):
    sc = ws.neighbor(args.after, -1 if args.reverse else 1, **filters_from(args))
    if sc is None:
        print("条件に合う場面はありません")
        return 1
    print(show_text(ws, sc))


def cmd_show(ws, args):
    print(show_text(ws, ws.resolve(args.scene)))


def cmd_frames(ws, args):
    from frames import extract_scene_frames
    plugin = load_plugin(ws.dir, ws.config)
    times = [float(t) for t in split_list(args.times)] if args.times else None
    for t, path in extract_scene_frames(ws, plugin, ws.resolve(args.scene), n=args.n, width=args.width, times=times):
        print("%.2f %s" % (t, path))


def cmd_set(ws, args):
    ws.set_fields(args.scene, by=args.by, status=args.status, policy=args.policy)
    print(brief(ws, ws.resolve(args.scene)))


def cmd_note(ws, args):
    ws.add_note(args.scene, args.text, by=args.by)
    print("メモを書きました: %s" % args.scene)


def cmd_ask(ws, args):
    qid = ws.ask(args.scene, args.text, by=args.by, frames=args.frame or ())
    print("質問 %s を受け箱に入れました: %s" % (qid, args.scene))


def cmd_answer(ws, args):
    ws.answer(args.scene, args.qid, args.text, by=args.by)
    print("回答を書きました: %s %s" % (args.scene, args.qid))


def cmd_attempt(ws, args):
    changed = ws.add_attempt(args.scene, args.result, by=args.by, packet=args.packet, note=args.note)
    print("試行を記録しました: %s %s%s" % (args.scene, args.result, "（状態を %s にしました）" % changed if changed else ""))


def parse_range(value):
    if not value:
        return None
    a, b = [float(x) for x in value.split(",")]
    if b <= a:
        raise ValueError("区間は 始め,終わり（始め < 終わり）: %s" % value)
    return [a, b]


def patch_line(p):
    oks = sum(1 for r in p["replays"] if r["ok"])
    return "%s %s 場面 %s 元 %.1f〜%.1f ← 差し替え %s %.1f〜%.1f 再生確認 %d/%d" % (
        p["id"], p["status"], p.get("scene_id"), p["base_range"][0], p["base_range"][1],
        p["patch"]["session_id"], p["patch"]["range"][0], p["patch"]["range"][1], oks, len(p["replays"]))


def cmd_patch_add(ws, args):
    from patches import add_patch, get_patch
    pid = add_patch(ws, args.scene, args.session, base_range=parse_range(args.base),
                    patch_range=parse_range(args.patch), by=args.by, note=args.note)
    print(patch_line(get_patch(ws, pid)))


def cmd_patch_list(ws, args):
    from patches import load_composition, patches_for
    rows = patches_for(ws, ws.resolve(args.scene)) if args.scene else list(load_composition(ws)["patches"].values())
    for p in rows:
        print(patch_line(p))
    if not rows:
        print("差し替えはありません")


def cmd_patch_range(ws, args):
    from patches import get_patch, set_ranges
    set_ranges(ws, args.pid, base_range=parse_range(args.base), patch_range=parse_range(args.patch))
    print(patch_line(get_patch(ws, args.pid)))


def cmd_replay(ws, args):
    from replay_check import run_check
    plugin = load_plugin(ws.dir, ws.config)
    results = run_check(ws, plugin, args.pid, times=args.times, pane=args.pane, load=not args.no_load)
    return 0 if results and all(r.get("ok") for r in results) else 1


def cmd_build(ws, args):
    plugin = load_plugin(ws.dir, ws.config)
    data = plugin.build_coverage()
    ws.write_coverage(data)
    counts = {}
    for sc in ws.scenes:
        counts[sc.get("prediction")] = counts.get(sc.get("prediction"), 0) + 1
    print("coverage.json を作り直しました: 場面 %d（%s）／行き先なしの記録 %d" % (
        len(ws.scenes), "・".join("%s %d" % (COLOR_NAMES[c], counts.get(c, 0)) for c in ("green", "yellow", "red")),
        len(ws.orphans())))


def make_parser():
    ap = argparse.ArgumentParser(description="AI 共同開発スタジオの CLI")
    ap.add_argument("--ws", default=None, help="作業フォルダー")
    sub = ap.add_subparsers(dest="command", required=True)

    def with_filters(p):
        p.add_argument("--colors", help="red,yellow など（赤,黄 も可）")
        p.add_argument("--status", help="状態（カンマ区切り）。未完了＝実機安定以外")
        p.add_argument("--group", help="章（例 1_STORY）")
        p.add_argument("--text", help="文字で絞り込み")
        return p

    sub.add_parser("report").set_defaults(func=cmd_report)
    p = with_filters(sub.add_parser("list"))
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_list)
    p = with_filters(sub.add_parser("next"))
    p.add_argument("--after", default=None, help="この場面の次から探す")
    p.add_argument("--reverse", action="store_true", help="前へ探す")
    p.set_defaults(func=cmd_next)
    p = sub.add_parser("show")
    p.add_argument("scene")
    p.set_defaults(func=cmd_show)
    p = sub.add_parser("frames")
    p.add_argument("scene")
    p.add_argument("--n", type=int, default=6)
    p.add_argument("--width", type=int, default=640)
    p.add_argument("--times", default=None, help="時刻を指定（カンマ区切り）")
    p.set_defaults(func=cmd_frames)
    p = sub.add_parser("set")
    p.add_argument("scene")
    p.add_argument("--status", choices=STATUS_LEVELS)
    p.add_argument("--policy")
    p.add_argument("--by", default="ai")
    p.set_defaults(func=cmd_set)
    for name, func in (("note", cmd_note), ("ask", cmd_ask)):
        p = sub.add_parser(name)
        p.add_argument("scene")
        p.add_argument("text")
        p.add_argument("--by", default="ai")
        if name == "ask":
            p.add_argument("--frame", type=float, action="append", help="見てほしい時刻（複数可）")
        p.set_defaults(func=func)
    p = sub.add_parser("answer")
    p.add_argument("scene")
    p.add_argument("qid")
    p.add_argument("text")
    p.add_argument("--by", default="user")
    p.set_defaults(func=cmd_answer)
    p = sub.add_parser("attempt")
    p.add_argument("scene")
    p.add_argument("--result", required=True, choices=("ok", "fail"))
    p.add_argument("--packet")
    p.add_argument("--note")
    p.add_argument("--by", default="ai")
    p.set_defaults(func=cmd_attempt)
    sub.add_parser("build").set_defaults(func=cmd_build)
    p = sub.add_parser("patch-add", help="差し替え録画（操作記録のフォルダー）を場面に取り込む")
    p.add_argument("scene")
    p.add_argument("session", help="操作記録のフォルダー（inputs.jsonl のある所）")
    p.add_argument("--base", help="元録画の区間 始め,終わり（既定は場面の全体）")
    p.add_argument("--patch", help="差し替え録画の区間 始め,終わり（既定は全体）")
    p.add_argument("--note")
    p.add_argument("--by", default="user")
    p.set_defaults(func=cmd_patch_add)
    p = sub.add_parser("patch-list")
    p.add_argument("scene", nargs="?")
    p.set_defaults(func=cmd_patch_list)
    p = sub.add_parser("patch-range", help="差し替えの区間を直す（再生確認はやり直し）")
    p.add_argument("pid")
    p.add_argument("--base")
    p.add_argument("--patch")
    p.set_defaults(func=cmd_patch_range)
    p = sub.add_parser("replay", help="実機で再生確認（起点の読み込み → 入力の再生 → 終わりの画面の照合）")
    p.add_argument("pid")
    p.add_argument("--times", type=int, default=3)
    p.add_argument("--pane", default="main", help="main か 2（副画面）")
    p.add_argument("--no-load", action="store_true", help="起点を読み込まずに今の画面から始める")
    p.set_defaults(func=cmd_replay)
    return ap


def main(argv=None):
    if not os.environ.get("PYTHONIOENCODING") and isinstance(sys.stdout, io.TextIOWrapper) and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    args = make_parser().parse_args(argv)
    ws = Workspace(args.ws or default_workspace())
    try:
        return args.func(ws, args) or 0
    except (KeyError, ValueError, IOError, RuntimeError) as exc:
        print("エラー: %s" % (exc.args[0] if exc.args else exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
