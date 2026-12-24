"""Commands の出力を、今までの行き先へ渡しながら図の材料にもする。

主画面は Command のクラスに、副画面はその画面の Command に、ここの関数を付ける。どのスレッドから呼んでもよい。
図のための処理で失敗しても、出力そのものは今までどおり届く。
"""


class CommandFeed:
    def __init__(self, model, output, text_output, detection=None):
        self.model = model
        self._output = output
        self._text_output = text_output
        self._detection = detection

    def output(self, panel, text=None, image=None, html_path=None):
        """show_output(): 文字は丸ごと置き換わる。画像はそのまま図にする。"""
        wanted = str(panel) != "Disabled"    # 出さない指定は、図にもしない
        if wanted and text is not None:
            self.model.feed(str(text) + "\n", source=str(panel), clear=True)
        if wanted and image is not None:
            try:
                self.model.show(str(panel), image, kind="image")
            except Exception:
                pass   # the panel itself reports an image it cannot show
        self._output(panel, text=text, image=image, html_path=html_path)

    def text_output(self, panel, mode, text):
        """print_t1 / print_t2（"a" は追加、"w" は消してから書く、"d" は消すだけ）。"""
        self.model.feed("" if mode == "d" else text, source=str(panel), clear=mode in ("w", "d"))
        self._text_output(panel, mode, text)

    def detection(self, detail):
        self.model.detect(detail)
        if self._detection is not None:
            self._detection(detail)
