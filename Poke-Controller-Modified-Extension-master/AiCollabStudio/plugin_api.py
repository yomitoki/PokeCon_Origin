"""ゲームごとの差し込み（plugin）の土台と読み込み。

作業フォルダーの collab.json の "plugin": {"path": "...py", "class": "..."} で指定する。
path は作業フォルダーからの相対パス。差し込みは `from plugin_api import GamePlugin` で継承する。
"""
import importlib.util
import os


class GamePlugin(object):
    """差し込みの既定の動き。ゲームごとに必要なものだけ上書きする。"""

    name = "generic"

    def __init__(self, workspace_dir, config):
        self.workspace_dir = workspace_dir
        self.config = config

    def build_coverage(self):
        """場面・小区間・予測の一覧（coverage）を作って dict で返す。"""
        raise NotImplementedError("この差し込みは coverage を作れません")

    def video_time(self, seconds):
        """録画の時刻 → 動画の秒（既定は同じ）。"""
        return seconds + float(self.config.get("video_offset", 0.0))

    def scene_frame_times(self, scene, n=6):
        """場面パケットに使う時刻: 最初・黄赤の小区間の中ほど（長い順）・最後。"""
        start, end = float(scene["start"]), float(scene["end"])
        times = [min(end, start + 0.5)]
        hard = [g for g in scene.get("segments", []) if g.get("prediction") != "green"]
        hard.sort(key=lambda g: (-{"red": 2, "yellow": 1}.get(g["prediction"], 0), -(g["end"] - g["start"])))
        for g in hard[:max(0, n - 2)]:
            times.append((g["start"] + g["end"]) / 2.0)
        if n >= 2:
            times.append(max(start, end - 0.5))
        out = []
        for t in sorted(times):
            if not out or t - out[-1] >= 0.3:
                out.append(round(t, 2))
        return out[:n]

    def related_rows(self, scene):
        """場面に重なる実行データの行（概要タブ用）。[{"id", "label", "kind", "enabled"}]"""
        return []

    def checkpoint(self):
        """起点の作り方の説明（GUI・再生確認のログに出す）。"""
        return {"kind": "none"}

    def load_checkpoint(self, pane=None):
        """再生確認の前に、起点（セーブ・巻き戻し）へ戻す。戻せないゲームは何もしない（--no-load と同じ）。"""
        return None

    def compare_region(self):
        """開始・終わりのコマを比べる範囲（1280x720 基準の (x0, y0, x1, y1)）。None は全体。"""
        return None


def load_plugin(workspace_dir, config):
    spec = config.get("plugin") or {}
    path = spec.get("path")
    if not path:
        return GamePlugin(workspace_dir, config)
    full = os.path.normpath(os.path.join(workspace_dir, path))
    module_spec = importlib.util.spec_from_file_location("aicollab_plugin_%d" % abs(hash(full)), full)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    cls = getattr(module, spec.get("class") or "Plugin")
    return cls(workspace_dir, config)
