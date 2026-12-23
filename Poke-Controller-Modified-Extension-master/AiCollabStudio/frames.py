"""動画のコマを取り出す（場面パケット・GUI の動画表示で共用）。cv2 は使うときだけ読み込む。"""
import os


class VideoReader(object):
    def __init__(self, path):
        import cv2
        self.cv2 = cv2
        self.path = path
        self.cap = cv2.VideoCapture(path)
        if not self.cap.isOpened():
            raise IOError("動画を開けません: %s" % path)
        self.fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 60.0)
        self.count = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.next_index = 0

    @property
    def duration(self):
        return self.count / self.fps if self.fps else 0.0

    def seek(self, seconds):
        index = max(0, int(round(seconds * self.fps)))
        self.cap.set(self.cv2.CAP_PROP_POS_FRAMES, index)
        self.next_index = index

    def read(self):
        ok, frame = self.cap.read()
        if not ok:
            return None, None
        t = self.next_index / self.fps
        self.next_index += 1
        return t, frame

    def grab(self):
        ok = self.cap.grab()
        if ok:
            self.next_index += 1
        return ok

    def frame_at(self, seconds):
        self.seek(seconds)
        return self.read()[1]

    def close(self):
        self.cap.release()


def resize_width(frame, width):
    import cv2
    h, w = frame.shape[:2]
    if not width or w <= width:
        return frame
    return cv2.resize(frame, (int(width), int(round(h * width / float(w)))), interpolation=cv2.INTER_AREA)


def write_jpeg(path, frame, quality=80):
    """日本語を含むパスでも書けるように imencode を使う。"""
    import cv2
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    if not ok:
        raise IOError("JPEG にできません: %s" % path)
    with open(path, "wb") as f:
        f.write(buf.tobytes())


def extract_scene_frames(ws, plugin, scene, n=6, width=640, times=None):
    """場面パケットのコマを packets/scenes/<場面>/ に書き出し、[(時刻, パス)] を返す。"""
    video = ws.video_path()
    if not video or not os.path.exists(video):
        raise IOError("動画がありません: %s" % video)
    times = list(times) if times else plugin.scene_frame_times(scene, n)
    out_dir = os.path.join(ws.packets_dir, "scenes", scene["id"])
    os.makedirs(out_dir, exist_ok=True)
    reader = VideoReader(video)
    paths = []
    try:
        for t in times:
            frame = reader.frame_at(plugin.video_time(float(t)))
            if frame is None:
                continue
            path = os.path.join(out_dir, "%s_%08.2f.jpg" % (scene["id"], float(t)))
            write_jpeg(path, resize_width(frame, width))
            paths.append((float(t), path))
    finally:
        reader.close()
    return paths
