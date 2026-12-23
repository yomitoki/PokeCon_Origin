# -*- coding: utf-8 -*-
"""異次元ひずみの調査を実機で流しっぱなしにする起動ファイル。

使い方（Poke-Controller-Modified-Extension-master で）:
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\run_survey.py --hours 3
止める: tools\\za_rift_survey\\stop.flag を作る、または Ctrl+C
結果: tools\\za_rift_survey\\results\\report.md
"""
import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(HERE))

LOCK = Path.home() / ".claude" / "pokecon_console.lock"
STOP = HERE / "stop.flag"
RUNNING = HERE / "results" / "running.lock"       # 主画面を動かしている実行が握る（同時に2つ動かさない）


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="ZA 異次元ひずみの未調査地点を確認する")
    parser.add_argument("--hours", type=float, default=3.0, help="時間の上限（既定 3 時間）")
    parser.add_argument("--limit", type=int, default=None, help="調べる地点数の上限（試運転用）")
    parser.add_argument("--check-rifts", action="store_true",
                        help="ベンチに座らず、地図を開いてひずみが出ているかだけ確かめる")
    parser.add_argument("--include-repeats", action="store_true",
                        help="同じ止まり方で一旦外した地点も、もう一度試す（F047）")
    parser.add_argument("--retry", default="",
                        help="試し済みでも、もう一度試す地点の番号（カンマ区切り）。動きを直した後の確かめ用（F057）")
    parser.add_argument("--pid", default=None, help="PokeCon が複数ある時の対象")
    parser.add_argument("--profile", default=None, help="PokeCon が複数ある時の対象")
    args = parser.parse_args()
    if LOCK.exists():
        print("実機ロック中なので開始しません。実機が空いたらロックを解除してください: {}".format(LOCK))
        return 3

    from survey_console import alone

    return alone(RUNNING, lambda: drive(args))


def drive(args):
    """調べる・教える・確かめる（主画面だけ）。"""
    import pokecon_ctl as ctl
    import survey_core as core
    from survey_console import BridgeConsole

    if STOP.exists():
        STOP.unlink()
    target = ctl.choose_target(argparse.Namespace(pid=args.pid, profile=args.profile))
    client = ctl.Client(target, timeout=15.0)     # 主画面だけ。副画面には触らない
    console = BridgeConsole(client, LOCK, errors=(ctl.RequestFailed, ctl.Unreachable))
    console.neutral(reset=True)                   # 前の実行が途中で切れても、入力が届く状態に戻してから始める（F041）

    def should_stop():
        if STOP.exists():
            return "停止の指示"
        if LOCK.exists():
            return "実機ロックが有効になった"
        return None

    retry = [int(text) for text in args.retry.split(",") if text.strip()]
    survey = core.Survey(console, should_stop=should_stop, hours=args.hours, limit=args.limit,
                         include_repeats=args.include_repeats, retry=retry)
    import fixed_tour
    survey.headings = lambda: fixed_tour.view_headings(survey.console)      # 屋上の経由点を歩くために、視点の向きを読む
    if args.check_rifts:
        import json
        try:
            print(json.dumps(survey.check_rifts(), ensure_ascii=False))
        except core.StopSurvey as exc:
            console.neutral()
            print("止めました: {}".format(exc))
        return 0
    try:
        print("結果: {}".format(survey.run()))
    except KeyboardInterrupt:
        console.neutral()
        survey.write_report()
        print("Ctrl+C で止めました")
    print("一覧: {}".format(core.RESULTS / "report.md"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
