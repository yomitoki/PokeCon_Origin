"""再生確認の中身（PokeCon の Command「AiCollab_ReplayPatch」から使う。PokeCon なしでテストできるように分けた）。

依頼（request.json）の入力の列を、録った時刻どおりに 1 パケットずつ「全部離してから今の状態」で送る
（SSR3 v2 の set_controls と同じ送り方）。送る前に今の画面と開始の参照コマを比べ、合わなければ何も押さずにやめる。
送り終わったら、終わりの参照コマと合うまで end_wait 秒だけ待って比べる。HOME / CAPTURE は送らない。
"""
import json
import os
import time

FORBIDDEN = {"HOME", "CAPTURE"}
ALLOWED_BUTTONS = ("Y", "B", "A", "X", "L", "R", "ZL", "ZR", "MINUS", "PLUS", "LCLICK", "RCLICK")
HATS = {"UP": "TOP", "UP_RIGHT": "TOP_RIGHT", "RIGHT": "RIGHT", "DOWN_RIGHT": "BTM_RIGHT",
        "DOWN": "BTM", "DOWN_LEFT": "BTM_LEFT", "LEFT": "LEFT", "UP_LEFT": "TOP_LEFT"}


class ReplayError(Exception):
    pass


def controls_for(keys_module, packet):
    controls = []
    for name in packet.get("buttons", []):
        if name in FORBIDDEN or name not in ALLOWED_BUTTONS:
            raise ReplayError("送れないボタンです: %s" % name)
        controls.append(getattr(keys_module.Button, name))
    hat = packet.get("hat") or "CENTER"
    if hat != "CENTER":
        if hat not in HATS:
            raise ReplayError("不正な方向キー: %s" % hat)
        controls.append(getattr(keys_module.Hat, HATS[hat]))
    for name, stick in (("left_stick", "LEFT"), ("right_stick", "RIGHT")):
        xy = packet.get(name)
        if xy is not None:
            # 記録は線上の生の値（Y が下向き）。Direction は数学の向き（Y が上向き）
            controls.append(keys_module.Direction(getattr(keys_module.Stick, stick), (int(xy[0]), 255 - int(xy[1]))))
    return controls


def similarity(frame, reference, region=None, size=(160, 120)):
    """2 つのコマの似ている度合い（-1〜1）。region は 1280x720 基準の (x0, y0, x1, y1)。"""
    import cv2

    def prep(img):
        if region:
            h, w = img.shape[:2]
            sx, sy = w / 1280.0, h / 720.0
            x0, y0, x1, y1 = region
            img = img[int(y0 * sy):int(y1 * sy), int(x0 * sx):int(x1 * sx)]
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        return cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
    a, b = prep(frame), prep(reference)
    if float(a.std()) < 1.0 and float(b.std()) < 1.0:
        return 1.0 if abs(float(a.mean()) - float(b.mean())) < 8.0 else 0.0
    return float(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0][0])


class Replayer(object):
    def __init__(self, request, keys, keys_module, read_frame, check_alive,
                 clock=time.perf_counter, sleep=time.sleep, log=print):
        self.request = request
        self.keys = keys
        self.keys_module = keys_module
        self.read_frame = read_frame
        self.check_alive = check_alive
        self.clock = clock
        self.sleep = sleep
        self.log = log

    def set_state(self, packet):
        controls = controls_for(self.keys_module, packet)
        keys = self.keys
        keys.holdButton = []
        keys.format.resetAllButtons()
        keys.format.unsetHat()
        keys.format.unsetDirection(list(self.keys_module.Tilt))
        keys.input(controls)

    def neutral(self):
        self.set_state({"buttons": [], "hat": "CENTER"})

    def _load(self, path):
        import cv2
        import numpy as np
        data = np.fromfile(path, dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            raise ReplayError("参照コマを読めません: %s" % path)
        return img

    def _save(self, name, frame):
        import cv2
        if frame is None:
            return None
        path = os.path.join(self.request["result_dir"], name)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if ok:
            with open(path, "wb") as f:
                f.write(buf.tobytes())
        return path

    def run(self):
        req = self.request
        region = req.get("region")
        threshold = float(req.get("threshold", 0.8))
        result = {"request_id": req["request_id"], "patch_id": req.get("patch_id"), "started_at": time.time()}
        for packet in req["packets"]:  # 送る前に全部確かめる（途中で禁止のボタンに当たらないように）
            controls_for(self.keys_module, packet)
        start_ref, end_ref = self._load(req["start_ref"]), self._load(req["end_ref"])
        frame = self.read_frame()
        result["start_score"] = similarity(frame, start_ref, region)
        self._save("start_actual.jpg", frame)
        if result["start_score"] < threshold:
            result.update(ok=False, status="start_mismatch")
            self.log("[ReplayPatch] 開始の画面が差し替えの始めと合いません（%.2f < %.2f）。何も押さずにやめます"
                     % (result["start_score"], threshold))
            return result
        t0 = self.clock()
        late = 0.0
        try:
            for packet in req["packets"]:
                target = t0 + float(packet["t"])
                while True:
                    remaining = target - self.clock()
                    if remaining <= 0:
                        break
                    self.check_alive()
                    self.sleep(min(0.004, remaining))
                late = max(late, self.clock() - target)
                self.set_state(packet)
            end_of_inputs = t0 + float(req.get("duration", 0.0))
            while self.clock() < end_of_inputs:
                self.check_alive()
                self.sleep(min(0.01, end_of_inputs - self.clock()))
        finally:
            self.neutral()
        result["max_late"] = round(late, 4)
        deadline = self.clock() + float(req.get("end_wait", 5.0))
        best, best_frame = -1.0, None
        while True:
            self.check_alive()
            frame = self.read_frame()
            score = similarity(frame, end_ref, region)
            if score > best:
                best, best_frame = score, frame
            if score >= threshold or self.clock() >= deadline:
                break
            self.sleep(0.02)  # 実機の read_frame は新しいコマを待つが、念のため回し続けない
        result["end_score"] = best
        self._save("end_actual.jpg", best_frame)
        result.update(ok=best >= threshold, status="ok" if best >= threshold else "end_mismatch",
                      finished_at=time.time())
        return result


def write_result(request, result):
    path = os.path.join(request["result_dir"], "result.json")
    result = dict(result, result_path=path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path
