"""差し替えの再生確認を回す（実機・ブリッジ）。

1 回ごとに: 起点の読み込み（差し込みの load_checkpoint。SSR3 は手動セーブ）→ 依頼を書く →
ブリッジで PokeCon の Command「AiCollab_ReplayPatch」を開始 → 結果を待つ → 差し替えと場面に記録。
開始の画面が合わなかったとき（起点に戻れていない）は、そこでやめる。

  python aicollab.py replay p3 --times 3 --pane main
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
POKECON = os.path.dirname(HERE)
PY = os.path.join(POKECON, ".venv314", "Scripts", "python.exe")
CTL = os.path.join(POKECON, "pokecon_ctl.py")
REQUEST = os.path.join(HERE, "replay", "request.json")
COMMAND = "AiCollab_ReplayPatch"


class Bridge(object):
    def __init__(self, pane=None, runner=subprocess.run):
        self.pane = None if pane in (None, "", "main") else str(pane)
        self.runner = runner

    def call(self, *args, timeout=60):
        cmd = [PY, CTL] + (["--pane", self.pane] if self.pane else []) + list(args)
        r = self.runner(cmd, cwd=POKECON, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def commands(self):
        code, out = self.call("commands")
        if code == 2:
            raise RuntimeError("ブリッジに届きません（PokeCon の「Claude Code操作を許可」を ON にしてください）")
        try:
            return json.loads(out)
        except ValueError:
            return {"raw": out}

    def running(self):
        data = self.commands()
        if "running" in data:
            return bool(data["running"])
        return '"running": true' in json.dumps(data)

    def ensure_command(self):
        if COMMAND in json.dumps(self.commands(), ensure_ascii=False):
            return
        code, out = self.call("reload", timeout=120)
        if COMMAND not in json.dumps(self.commands(), ensure_ascii=False):
            raise RuntimeError("PokeCon に %s がありません（reload の結果: %s）" % (COMMAND, out.strip()[:200]))

    def start(self):
        code, out = self.call("start", COMMAND)
        if code != 0:
            raise RuntimeError("Start できません: %s" % out.strip()[:300])

    def answer_record_dialog(self):
        code, out = self.call("dialogs")
        if code == 0 and "録画" in out:
            self.call("dialog-answer", "--button", "yes")


def wait_result(result_path, timeout, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + timeout
    while clock() < deadline:
        if os.path.exists(result_path):
            with open(result_path, encoding="utf-8") as f:
                return json.load(f)
        sleep(0.5)
    return None


def run_check(ws, plugin, pid, times=3, pane=None, load=True, bridge=None, log=print,
              wait=wait_result, sleep=time.sleep):
    from patches import build_replay_request, record_replay
    bridge = bridge or Bridge(pane)
    bridge.ensure_command()
    results = []
    for i in range(times):
        if bridge.running():
            raise RuntimeError("PokeCon で Command が実行中です。止まってからやり直してください")
        if load:
            log("[%d/%d] 起点を読み込みます: %s" % (i + 1, times, plugin.checkpoint().get("note") or "-"))
            plugin.load_checkpoint(pane)
        request = build_replay_request(ws, plugin, pid, REQUEST)
        log("[%d/%d] 再生確認を開始します（%d 入力・%.1f 秒）" % (i + 1, times, len(request["packets"]), request["duration"]))
        bridge.start()
        result = wait(os.path.join(request["result_dir"], "result.json"),
                      timeout=request["duration"] + request["end_wait"] + 240)
        if result is None:
            result = {"ok": False, "status": "timeout", "result_path": request["result_dir"]}
        changed = record_replay(ws, pid, result)
        results.append(result)
        log("[%d/%d] %s（開始 %s・終わり %s）%s" % (
            i + 1, times, result.get("status"), _fmt(result.get("start_score")), _fmt(result.get("end_score")),
            "→ 差し替えを採用・場面を実機安定にしました" if changed == "採用" else ""))
        sleep(2.0)
        bridge.answer_record_dialog()
        if result.get("status") in ("start_mismatch", "timeout", "error", "stopped"):
            log("起点に戻れていない・Command が動いていないので、ここでやめます")
            break
    return results


def _fmt(value):
    return "-" if value is None else "%.2f" % value
