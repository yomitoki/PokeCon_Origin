"""Commands の出力から図の材料を集める（Tk に触らない）。

``feed`` / ``detect`` / ``show`` / ``begin`` はどのスレッドから呼んでもよく、待ち行列に入れるだけ。
読み取りは ``digest`` が行い、画面側（Tk のスレッド）だけが呼ぶ。Commands の側は何も直さなくてよい。

    STATE_MAIN_FUNCTION :: MAIN_2 :: STEP_3        今の状態（変わるたびに「流れ」へ）
    timechangemiss_count::0/60、low:4/6 mid:0/0    進み具合
    battlecount::3、捕獲数: 12、12回目のリセット      数値
    コルサ戦開始                                     流れ（同じ文は回数も数える）
    12:34:56 [v3] 場面 2-4 研究所へ行く              行の頭の時刻と [印] は外して、同じように読む
"""
import collections
import re
import threading
import time
from dataclasses import dataclass, field

MAX_PENDING_CHARS = 16000    # 読み取り待ちの文字の上限（あふれたら古い方から捨てる。1回の読み取りは数ミリ秒）
MAX_LINE = 300
LINES_PER_STEP = 20          # digest_steps() が1歩で読む行の数
MAX_FACTS = 60
MAX_FLOW = 60
MAX_COUNTS = 60
MAX_DETECTIONS = 40
MAX_GRAPHICS = 24
MAX_FLOWS = 80
HISTORY = 120
IMAGE_WIDTH = 640            # show_graphic の画像は、この幅までに縮めた写しを持つ
DETECTION_SECONDS = 15.0     # これより長く調べられていない画像は一覧から外す
NOTICE_SECONDS = 20.0        # 本体の知らせを出しておく時間

_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_NAME = r"[^\s:：=/\[\]|,、（）()]{1,28}"
_FACT = re.compile(r"^([^\s:：\[\]#=-][^:：\[\]]{0,39}?)\s*::\s*(.*)$")
_STAMP = re.compile(r"^(?:(?:\d{4}[-/]\d\d[-/]\d\d[ T])?\d\d:\d\d:\d\d(?:[.,]\d+)?\s+)?(?:\[[^\]\[:：/]{1,12}\]\s+)?(?=[^\s\[])")
_STATE = re.compile(r"^(状態|ステップ|場面|STATE|State|STEP|Step)\s*[:：=]\s*(\S.*)$")
_SCENE = re.compile(r"^(場面)\s+(\S.*)$")
_RATIO = re.compile(r"^(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)$")
_PLAIN_NUMBER = re.compile(r"^" + _NUMBER + r"$")
_CELL = re.compile(r"\[\s*([^\s:：\[\]]{1,12})\s*[:：]\s*(\d+)\s*/\s*(\d+)\s*\]")
_NAMED_RATIO = re.compile(r"(" + _NAME + r")\s*[:：=]\s*(\d+)\s*/\s*(\d+)(?![\d/])")
_TRAILING_RATIO = re.compile(r"^(\S(?:.{0,37}\S)?)\s+(\d+)\s*/\s*(\d+)$")
_NAMED_NUMBER = re.compile(
    r"(" + _NAME + r")\s*[:：=]\s*(" + _NUMBER + r")\s*(%|％|回|匹|体|個|枚|秒|分|時間|点|円)?(?=$|[\s,、|）)])")
_COUNTED = re.compile(r"^(.{0,20}?)(\d+)\s*(回目|匹目|体目|個目|枚目|周目|戦目|人目)(.{0,20})$")
_SCORE = re.compile(
    r"^(.+?)\s+Z?NCC value:\s*(" + _NUMBER + r")(?:\s*/\s*threshold:\s*(" + _NUMBER + r"))?")
_LETTER = re.compile(r"[^\W\d_]")
_DIGIT = re.compile(r"\d")
_STATE_NAME = re.compile(r"STATE|STEP|状態|ステップ|場面", re.IGNORECASE)
_TROUBLE = re.compile(r"Interrupt|Traceback|Exception|Error\b|エラー|例外|失敗")


@dataclass
class Fact:
    """名前と今の値。value は数値・進み具合の時だけ、maximum は進み具合の時だけ入る。"""
    name: str
    text: str
    group: str = ""
    value: float = None
    maximum: float = None
    source: str = ""
    changed: float = 0.0
    seen: float = 0.0
    screen: int = 0
    history: collections.deque = field(default_factory=lambda: collections.deque(maxlen=HISTORY))


@dataclass
class Step:
    """流れの1つ。ended が None の間は続いている。"""
    text: str
    started: float
    ended: float = None
    name: str = ""
    group: str = ""
    times: int = 1

    @property
    def trouble(self):
        return bool(_TROUBLE.search(self.text))

    def seconds(self, now):
        return max(0.0, (now if self.ended is None else self.ended) - self.started)


@dataclass
class Graphic:
    """Commands が show_graphic() で自分で選んだ図。"""
    name: str
    kind: str
    data: object
    unit: str = ""
    changed: float = 0.0
    extends: bool = False


def chart_kind(value, kind=""):
    """渡された値の形から図の種類を決める（kind を書けばそれに従う）。"""
    if kind:
        return kind
    dimensions = getattr(value, "ndim", None)
    if dimensions in (2, 3) or hasattr(value, "getbands"):
        return "image"
    if dimensions == 1:
        return "line"
    if isinstance(value, dict):
        return "bars"
    if isinstance(value, tuple) and len(value) == 2 and all(_number(item) is not None for item in value):
        return "progress"
    if isinstance(value, (list, tuple)):
        return "line" if value and all(_number(item) is not None for item in value) else "table"
    if isinstance(value, str) and _RATIO.match(value.strip()):
        return "progress"
    return "number" if _number(value) is not None else "text"


def _number(value):
    if isinstance(value, bool) or isinstance(value, (list, tuple, dict)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _small_copy(image):
    """画像の写し。Commands が同じ配列を使い回しても図が変わらず、場所も取らない。"""
    if hasattr(image, "getbands"):
        image = image.copy()
        image.thumbnail((IMAGE_WIDTH, IMAGE_WIDTH))
        return image
    shape = getattr(image, "shape", ())
    if len(shape) not in (2, 3) or 0 in shape or len(shape) == 3 and shape[2] not in (1, 3, 4):
        raise ValueError("画像にできない値です（白黒・BGR・BGRA の配列か、PIL の画像を渡してください）")
    height, width = shape[:2]
    if width <= IMAGE_WIDTH:
        return image.copy()
    import cv2
    return cv2.resize(image, (IMAGE_WIDTH, max(1, height * IMAGE_WIDTH // width)), interpolation=cv2.INTER_AREA)


def _numbers(values, kind):
    values = [_number(value) for value in values]
    if any(value is None for value in values):
        raise ValueError("{} には数値を渡してください".format(kind))
    return values


def _chart_data(value, kind):
    """図に使う形へそろえる。形が合わない値は ValueError（図は前のまま）。"""
    if kind == "image":
        return _small_copy(value)
    if kind == "progress":
        pair = _numbers(value if isinstance(value, (list, tuple)) else str(value).split("/"), kind)
        if len(pair) != 2:
            raise ValueError("progress には (今の数, 全体の数) を渡してください")
        return tuple(pair)
    if kind == "bars":
        value = dict(value)
        return list(zip(map(str, value), _numbers(value.values(), kind)))[:40]
    if kind == "line":
        return _numbers(value if hasattr(value, "__len__") else [value], kind)[-HISTORY:]
    if kind == "table":
        rows = [[str(cell) for cell in row] if isinstance(row, (list, tuple)) else [str(row)] for row in value]
        return [row[:8] for row in rows[:40]]
    if kind == "number":
        return _numbers([value], kind)[0]
    if kind == "text":
        return str(value)[:2000]
    raise ValueError("図の種類は number・progress・bars・line・table・image・text です: " + str(kind))


class GraphicModel:
    """1つの画面（主画面か副画面）の Commands の出力。"""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._notice = ("", 0.0)
        self._forget()
        self._reset("", None)

    # ------------------------------------------------------------ どのスレッドからでも
    def _forget(self):
        self._texts = collections.deque()
        self._text_chars = 0
        self._shows = collections.OrderedDict()     # 名前 -> [図, 折れ線の続き...]
        self._seen_detections = {}
        self._begun = None

    def begin(self, name=""):
        """新しい Command が始まった。前の Command の図は残さない（名前なしは、空に戻すだけ）。"""
        with self._lock:
            self._forget()
            self._begun = (str(name or ""), self._clock() if name else None)

    def feed(self, text, source="stdout", clear=False):
        """出力した文字。clear=True はその出力欄を消してから書く時（print_t1b("w", …) など）。"""
        text = str(text or "")
        if not text and not clear:
            return
        with self._lock:
            self._texts.append((self._clock(), source, clear, text[-MAX_PENDING_CHARS:]))
            self._text_chars += len(text[-MAX_PENDING_CHARS:])
            while self._text_chars > MAX_PENDING_CHARS and len(self._texts) > 1:
                self._text_chars -= len(self._texts.popleft()[3])

    def detect(self, detail):
        """画像検知の結果（image_detection_event と同じ dict）。画像ごとに最新だけ残す。"""
        try:
            name = str(detail["name"])
            score = _number(detail.get("score"))
        except (KeyError, TypeError, AttributeError):
            return
        if score is None:
            return
        entry = {"name": name, "score": score, "threshold": _number(detail.get("threshold")),
                 "matched": bool(detail.get("matched")), "wanted": bool(detail.get("show_value")),
                 "at": self._clock()}
        with self._lock:
            self._seen_detections[name] = entry
            if len(self._seen_detections) > 200:
                del self._seen_detections[next(iter(self._seen_detections))]

    def show(self, name, value=None, kind="", unit="", maximum=None):
        """Commands が選んだ図。value=None でその図を消し、name="" と value=None で全部消す。"""
        name = str(name or "")
        graphic = Graphic(name, "", None)
        if value is not None:
            kind = chart_kind(value, str(kind or ""))
            if maximum is not None and kind == "number":
                kind, value = "progress", (value, maximum)
            # 折れ線に1つずつ渡された値は、続きの点として伸ばす（リストなら全体を置き換える）。
            graphic = Graphic(name, kind, _chart_data(value, kind), str(unit or ""), self._clock(),
                              extends=kind == "line" and not hasattr(value, "__len__"))
        with self._lock:
            if not name and value is None:
                self._shows.clear()
            earlier = self._shows.get(name, [])[-HISTORY:] if graphic.extends else []
            self._shows[name] = earlier + [graphic]
            if len(self._shows) > MAX_GRAPHICS:
                del self._shows[min(self._shows, key=lambda key: self._shows[key][-1].changed)]

    # ------------------------------------------------------------ 画面側（1つのスレッド）だけ
    def _reset(self, name, started):
        self.command = name
        self.started = started
        self.stopped = None
        self.facts = collections.OrderedDict()
        self.flows = {}                 # 状態の名前（文だけの流れは ""）-> deque[Step]
        self.counts = collections.OrderedDict()
        self.detections = collections.OrderedDict()
        self.graphics = collections.OrderedDict()
        self.last_output = None
        self._sentence = None
        self._partial = {}
        self._headings = {}
        self._screens = collections.Counter()

    def set_running(self, running):
        """Command が動いているか。止まった時刻を覚え、経過時間をそこで止める。"""
        if running:
            self.stopped = None
        elif self.stopped is None:
            self.stopped = self._clock()

    def now(self):
        return self._clock() if self.stopped is None else self.stopped

    def tell(self, text):
        """PokeCon 本体の知らせ（「停止してからReloadしてください」など）。図が枠を覆っていて Output に見えない時だけ使う。"""
        self._notice = (str(text).strip(), self._clock())

    def notice(self):
        """出してから NOTICE_SECONDS 以内の知らせ。無ければ空。"""
        text, at = self._notice
        return text if self._clock() - at < NOTICE_SECONDS else ""

    def digest(self):
        """待ち行列の分を、今すぐ全部読み取る。"""
        for _ in self.digest_steps():
            pass

    def digest_steps(self):
        """待ち行列の分（MAX_PENDING_CHARS まで）を少しずつ読み取る。

        yield のたびに、呼ぶ側はほかの処理を挟んでよい。終わりまで進めてから、次の digest を始めること。
        """
        with self._lock:
            begun, texts, shows, detections = self._begun, self._texts, self._shows, self._seen_detections
            self._forget()
        if begun is not None:
            self._reset(*begun)
        for at, source, clear, text in texts:
            yield from self._read_text(at, source, clear, text)
        for name, entry in detections.items():
            self.detections[name] = entry
        while len(self.detections) > MAX_DETECTIONS:
            del self.detections[min(self.detections, key=lambda key: self.detections[key]["at"])]
        for graphics in shows.values():
            for graphic in graphics:
                self._read_show(graphic)

    def _read_show(self, graphic):
        if not graphic.kind:
            if graphic.name:
                self.graphics.pop(graphic.name, None)
            else:
                self.graphics.clear()
            return
        old = self.graphics.get(graphic.name)
        if graphic.extends and old is not None and old.kind == "line":
            graphic.data = (old.data + graphic.data)[-HISTORY:]
        self.graphics[graphic.name] = graphic
        if len(self.graphics) > MAX_GRAPHICS:
            del self.graphics[min(self.graphics, key=lambda key: self.graphics[key].changed)]

    def _read_text(self, at, source, clear, text):
        self.last_output = at
        if clear:
            # 上書きの画面から消えた項目は、図からも消す（次の画面が来た時に、前の画面に無かった物を外す）。
            self._partial.pop(source, None)
            screen = self._screens[source]
            for name in [name for name, fact in self.facts.items()
                         if fact.source == source and fact.screen < screen]:
                self._end_flow(name, at)
                del self.facts[name]
            self._screens[source] += 1
        lines = (self._partial.pop(source, "") + text).replace("\r", "\n").split("\n")
        self._partial[source] = lines.pop()[-MAX_LINE:]
        lines = [line.strip()[:MAX_LINE] for line in lines if line.strip()]
        for index, line in enumerate(lines):
            following = lines[index + 1] if index + 1 < len(lines) else ""
            self._read_line(at, source, line, following, lines[index - 1] if index else "")
            if index % LINES_PER_STEP == LINES_PER_STEP - 1:
                yield
        yield

    def _read_line(self, at, source, line, following, before):
        if line[0] in "[0123456789":
            line = _STAMP.sub("", line, count=1)
        score = _SCORE.match(line) if "NCC value:" in line else None
        if score:
            name = re.split(r"[\\/]", score.group(1))[-1]
            threshold = _number(score.group(3))
            known = self.detections.get(name)
            if threshold is None and known is not None:
                threshold = known["threshold"]
            value = float(score.group(2))
            self.detections[name] = {"name": name, "score": value, "threshold": threshold, "wanted": True,
                                     "matched": threshold is not None and value >= threshold, "at": at}
            return
        sliced = "/" in line
        cells = _CELL.findall(line) if sliced else ()
        if cells:
            if before and not _CELL.search(before):
                # 見出しは文字だけの行。値の行を付けると、変わるたびに別の項目になる。
                self._headings[source] = "" if "::" in before or _DIGIT.search(before) else before[:28]
            for label, done, maximum in cells:
                self._set_ratio(at, source, (self._headings.get(source, "") + " " + label).strip(), done, maximum)
            return
        fact = _FACT.match(line) if "::" in line else _STATE.match(line) or _SCENE.match(line)
        if fact:
            self._read_fact(at, source, fact.group(1).strip(), fact.group(2).strip())
            return
        ratios = _NAMED_RATIO.findall(line) if sliced else ()
        if ratios:
            prefix = line[:line.index(ratios[0][0])].strip() if len(ratios) > 1 else ""
            for name, done, maximum in ratios:
                self._set_ratio(at, source, (prefix + " " + name).strip()[:40], done, maximum)
            return
        trailing = _TRAILING_RATIO.match(line) if sliced else None
        if trailing and _LETTER.search(trailing.group(1)):
            self._set_ratio(at, source, *trailing.groups())
            return
        digits = _DIGIT.search(line)
        numbers = [item for item in _NAMED_NUMBER.findall(line) if _LETTER.search(item[0])] if digits else ()
        if numbers:
            for name, value, unit in numbers:
                self._set(at, source, name, value + unit, value=float(value))
            if len(_LETTER.findall(_NAMED_NUMBER.sub("", line))) < 4:
                return   # 数値だけの行（文の中の数値なら、文の方は流れにも入れる）
        counted = _COUNTED.match(line) if digits and not numbers else None
        if counted:
            before_text, value, unit, after = counted.groups()
            name = (before_text + after).strip(" 　のをが、。:：-=[]【】") or "回数"
            self._set(at, source, name[:40], value + unit, value=float(value))
        if (line[0] in "#-=*[<" or len(_LETTER.findall(line)) < 2
                or ("/" in following and _CELL.search(following))):
            return   # 区切り線・見出し・図形の行
        self._step(at, "", line)
        if not counted:
            count, _seen = self.counts.pop(line, (0, at))
            self.counts[line] = (count + 1, at)
            while len(self.counts) > MAX_COUNTS:
                self.counts.popitem(last=False)

    def _read_fact(self, at, source, name, text):
        parts = [part.strip() for part in text.split("::") if part.strip()]
        text = parts[-1] if parts else ""
        ratio = _RATIO.match(text)
        ratios = _NAMED_RATIO.findall(text)
        if ratio:
            self._set_ratio(at, source, name, *ratio.groups())
        elif ratios:
            for label, done, maximum in ratios:
                self._set_ratio(at, source, (name + " " + label)[:40], done, maximum)
        elif _PLAIN_NUMBER.match(text):
            self._set(at, source, name, text, value=float(text))
        elif text and not text.startswith("["):
            group = " / ".join(parts[:-1])
            if self._set(at, source, name, text, group):
                self._step(at, name, text, group)

    def _set_ratio(self, at, source, name, done, maximum):
        self._set(at, source, name, "{}/{}".format(done, maximum), value=float(done), maximum=float(maximum))

    def _set(self, at, source, name, text, group="", value=None, maximum=None):
        fact = self.facts.get(name)
        if fact is None:
            if len(self.facts) >= MAX_FACTS:
                oldest = min(self.facts, key=lambda key: self.facts[key].seen)
                self._end_flow(oldest, at)
                del self.facts[oldest]
            fact = self.facts[name] = Fact(name, "", changed=at)
        changed = (fact.text, fact.group) != (text, group)
        if changed:
            fact.text, fact.group, fact.changed = text, group, at
            if value is not None:
                fact.history.append((at, value))
        fact.value, fact.maximum, fact.source, fact.seen = value, maximum, source, at
        fact.screen = self._screens[source]
        return changed

    def _step(self, at, name, text, group=""):
        if name not in self.flows and len(self.flows) >= MAX_FLOWS:
            del self.flows[min(self.flows, key=lambda key: self.flows[key][-1].started)]
        flow = self.flows.setdefault(name, collections.deque(maxlen=MAX_FLOW))
        if flow and flow[-1].ended is None and (flow[-1].text, flow[-1].group) == (text, group):
            flow[-1].times += 1
        else:
            self._end_flow(name, at)
            flow.append(Step(text, at, name=name, group=group))
        if not name:
            self._sentence = flow[-1]
        elif name == self.texts()[0].name:
            self._sentence = None       # 前の状態の時の文

    def _end_flow(self, name, at):
        flow = self.flows.get(name)
        if flow and flow[-1].ended is None:
            flow[-1].ended = at

    # ------------------------------------------------------------ 図の部品ごとの並び
    def texts(self):
        """文字の値を持つ項目。先頭が「今の状態」（STATE や STEP を名前に持つ最初の物）。"""
        rows = [fact for fact in self.facts.values() if fact.value is None and fact.text]
        main = next((fact for fact in rows if _STATE_NAME.search(fact.name)), None)
        if main is None:
            return rows
        return [main] + [fact for fact in rows if fact is not main]

    def current(self):
        """今の状態: 状態の項目があればそれ、無ければ最後に出した文。何も無ければ None。"""
        texts = self.texts()
        flow = self.flows.get(texts[0].name if texts else "")
        return flow[-1] if flow else None

    def sentence(self):
        """今の状態になってから最後に出した文。状態の項目が無い時は、今の状態そのものが文なので None。"""
        return self._sentence if self.texts() else None

    def flow(self, limit=6):
        """直近の流れ（新しい順）。今の状態が変わっていなければ、ほかの状態の変化も混ぜる。"""
        texts = self.texts()
        steps = self.flows.get(texts[0].name if texts else "", ())
        if texts and len(steps) < 2:
            steps = sorted((step for name, flow in self.flows.items() if name for step in flow),
                           key=lambda step: step.started)
        return list(steps)[::-1][:limit]

    def ratios(self):
        """進み具合。母数が 0 の物（まだ対象が無い）は出さない。"""
        return [fact for fact in self.facts.values() if fact.maximum]

    def numbers(self):
        return [fact for fact in self.facts.values() if fact.value is not None and fact.maximum is None]

    def repeats(self, limit=6):
        """同じ文が出た回数（多い順）。状態を出す Commands では使わない（途中経過の文が多いため）。"""
        if self.texts():
            return []
        rows = [(text, count) for text, (count, _seen) in self.counts.items() if count > 1]
        return sorted(rows, key=lambda row: -row[1])[:limit]

    def detection_rows(self, limit=10):
        """最近調べた画像の一致度。並びは最初に出た順のまま（値が動いても行が入れ替わらない）。"""
        now = self.now()     # 止まった Command は、止まった時の一致度を残す
        for name in [name for name, entry in self.detections.items() if now - entry["at"] > DETECTION_SECONDS]:
            del self.detections[name]
        chosen = sorted(self.detections.values(), key=lambda entry: (
            not entry["wanted"], not entry["matched"], -(entry["score"] / (entry["threshold"] or 1.0))))[:limit]
        names = {entry["name"] for entry in chosen}
        return [entry for name, entry in self.detections.items() if name in names]
