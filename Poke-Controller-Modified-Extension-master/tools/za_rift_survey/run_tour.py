# -*- coding: utf-8 -*-
"""fixed_tour.py を動かし続ける（F068）。主画面だけを動かす。

- swap.flag を置くと、次の朝の切れ目で、直した版の fixed_tour.py で始め直す（実機を止めて待たせない）。
- 入力を送れなくなった時（PokeCon を開き直した・PokeCon の送信が詰まった など）は、時間の上限まで、つながるまで待つ。
- 例外で落ちた時は、少し待って始め直す。1時間に CRASH_LIMIT 回を超えたら、長く待ってから始め直す（CRASH_STOP 回まで）。
- 停止の指示（stop.flag）・実機ロック・Ctrl+C・仕上がった時は、そこで終わる。
- 始め直した時は、最初につないだのと同じ PokeCon（profile）にだけつなぐ。この run_tour.py 自身を直した時は、止めて始め直す。

使い方（Poke-Controller-Modified-Extension-master で）:
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\run_tour.py --hours 8
"""
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STOP = HERE / "stop.flag"
SWAP_CODE = 75                    # fixed_tour.py が、入れ替えのために終わった時の終了コード
LOST_CODE = 76                    # fixed_tour.py が、入力を送れなくなって終わった時の終了コード
LOST_LIMIT, LOST_WAIT = 1800.0, 20.0     # つながらない間、こまめに試す長さと、その間隔（秒）
LOST_SLOW = 60.0                  # それを過ぎてもつながらない時に、試す間隔（秒）。30分で終わったら、直っても始まらなかった（11/30 17:06）
LOST_RESET = 180.0                # これより長く動いた後に切れたら、待つ長さを数え直す
CRASH_LIMIT = 3                   # 1時間に、すぐ始め直す回数
CRASH_WAIT = 20.0                 # 落ちた後、始め直すまでの秒
CRASH_SLOW, CRASH_STOP = 600.0, 12       # 落ちることが続く時に、始め直すまでの秒と、その回数（直している途中の版を読んだ時など）
ONLY_FIRST = ("--now", "--forget")      # 始め直した時には渡さない指定（今出ているひずみで始める・教え直す）


def wait_child(child):
    """子が終わるまで待つ。Ctrl+C は子にも届くので、子の片付けが終わるのを待つ。(終了コード, Ctrl+C だったか)。"""
    stopped = False
    while True:
        try:
            return child.wait(), stopped
        except KeyboardInterrupt:
            stopped = True


def rest_for(seconds, clock, pause):
    """待つ。停止の指示が出たら、すぐ戻る。"""
    end = clock() + seconds
    while clock() < end and not STOP.exists():
        pause(max(0.0, min(LOST_WAIT, end - clock())))


def again_args(rest):
    """始め直す時の引数（最初の1回だけの指定を除く）。"""
    out, skip = ["--again"], False
    for item in rest:
        if skip:
            skip = False
        elif item.split("=")[0] in ONLY_FIRST:
            skip = item == "--forget"
        else:
            out.append(item)
    return out


def main(argv=None, start=subprocess.Popen, clock=time.monotonic, pause=time.sleep, say=print):
    argv = list(sys.argv[1:] if argv is None else argv)
    hours, rest = 8.0, []
    while argv:
        item = argv.pop(0)
        if item == "--hours":
            hours = float(argv.pop(0))
        else:
            rest.append(item)
    until, crashes, slow, lost, first = clock() + hours * 3600.0, [], 0, None, True
    while True:
        left = (until - clock()) / 3600.0
        if not first and left < 0.2:
            say("時間の上限に近いので終わります。", flush=True)
            return 0
        began = clock()
        child = start([sys.executable, str(HERE / "fixed_tour.py"), "--hours", "{:.2f}".format(left)] + (rest if first else again_args(rest)))
        code, stopped = wait_child(child)
        first = False
        if stopped:
            return code or 130
        if code in (0, 2, 3):                        # 終わった・引数が違う・実機ロックかほかの実行
            return code
        if code == SWAP_CODE:
            say("直した版で始め直します。", flush=True)
            lost = None
        elif code == LOST_CODE:
            lost = clock() if lost is None or clock() - began > LOST_RESET else lost
            say("入力を送れないので、つながるまで待ちます。", flush=True)
            rest_for(LOST_WAIT if clock() - lost <= LOST_LIMIT else LOST_SLOW, clock, pause)
        else:
            crashes = [t for t in crashes if clock() - t < 3600.0] + [clock()]
            slow = slow + 1 if len(crashes) > CRASH_LIMIT else 0
            if slow > CRASH_STOP:
                say("落ちることが続いたので終わります（終了コード {}）。".format(code), flush=True)
                return code
            say("落ちたので{}始め直します（終了コード {}・1時間に {} 回目）。".format("、しばらく待って" if slow else "", code, len(crashes)), flush=True)
            rest_for(CRASH_SLOW if slow else CRASH_WAIT, clock, pause)
        if STOP.exists():
            say("停止の指示があるので終わります。", flush=True)
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Ctrl+C で終わります。", flush=True)
        sys.exit(130)
