import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def seg(start, end, kind, prediction, reason="r"):
    return {"start": start, "end": end, "kind": kind, "prediction": prediction, "reason": reason,
            "buttons": [], "legs": 0, "handled_by": [], "timed_rows": 0}


SCENES = [
    {"id": "S001", "start": 0.0, "end": 40.0, "boundary": "start", "restart": {"kind": "new_game"},
     "legacy_steps": ["1_STORY_001"], "prediction": "yellow", "fix_count": 2,
     "segments": [seg(0.0, 10.0, "dialogue", "green", "会話送り"), seg(10.0, 40.0, "move", "yellow", "移動（30 秒）")]},
    {"id": "S002", "start": 40.0, "end": 70.0, "boundary": "autosave",
     "restart": {"kind": "autosave", "key": "auto_1_STORY_001_040000", "resume_row": "1_STORY_001_0050"},
     "legacy_steps": ["1_STORY_001", "1_STORY_002"], "prediction": "green", "fix_count": 0,
     "segments": [seg(40.0, 70.0, "dialogue", "green", "会話送り")]},
    {"id": "S003", "start": 70.0, "end": 200.0, "boundary": "blank",
     "restart": {"kind": "previous_autosave", "key": "auto_1_STORY_001_040000"},
     "legacy_steps": ["2_STORY_001"], "prediction": "red", "fix_count": 0,
     "segments": [seg(70.0, 72.0, "blank", "green", "暗転"), seg(72.0, 200.0, "move", "red", "長い・折れの多い移動（128 秒）")]},
]


def make_workspace(path, scenes=None, config=None):
    os.makedirs(path, exist_ok=True)
    cfg = {"schema": "ai_collab_workspace/1", "title": "テスト"}
    cfg.update(config or {})
    with open(os.path.join(path, "collab.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    with open(os.path.join(path, "coverage.json"), "w", encoding="utf-8") as f:
        json.dump({"scenes": scenes if scenes is not None else json.loads(json.dumps(SCENES))}, f, ensure_ascii=False)
    import workbook
    return workbook.Workspace(path)
